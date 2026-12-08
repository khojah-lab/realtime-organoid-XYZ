"""Read-only Drive library scoped to the configured root. Never accept arbitrary Drive IDs."""
from datetime import date, datetime
from functools import lru_cache
from io import BytesIO
import re
from tempfile import SpooledTemporaryFile
from threading import RLock
from time import monotonic
from zipfile import ZipFile

from flask import Blueprint, abort, current_app, jsonify, request, send_file
from PIL import Image, ImageOps
from werkzeug.exceptions import HTTPException

from config import LA_TZ
from services import drive_backup as drive
from services.manual_archive import WELLS

bp = Blueprint("drive_library", __name__, url_prefix="/drive-library")
_lock = RLock()
_stamp = re.compile(r"(?<!\d)(\d{8})_(\d{6})(?:_\d+)?(?=\.jpe?g$)", re.I)
_alias = {"top_center": "top_middle", "bottom_center": "bottom_middle"}


def _list(parents, condition):
    if not parents:
        return
    clause = " or ".join(f"'{drive.quote(pid)}' in parents" for pid in parents)
    token = None
    while True:
        page = drive.get_client().files().list(
            q=f"trashed = false and ({clause}) and ({condition})",
            fields="nextPageToken,incompleteSearch,files(id,name,parents,mimeType,size,modifiedTime,createdTime,owners(emailAddress))",
            pageSize=1000, pageToken=token, supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute(num_retries=2)
        if page.get("incompleteSearch"):
            raise RuntimeError("Drive search incomplete")
        for row in page.get("files", []):
            if any(p in parents for p in row.get("parents", [])):
                yield row
        token = page.get("nextPageToken")
        if not token:
            return


FOLDERS = f"mimeType = '{drive.FOLDER_MIME}'"


@lru_cache(maxsize=2)
def dates(epoch):
    if not drive.DRIVE_FOLDER_ID:
        raise RuntimeError("Drive not configured")
    result = {}
    for item in _list([drive.DRIVE_FOLDER_ID], FOLDERS):
        day = item["name"]
        try:
            if date.fromisoformat(day).isoformat() != day:
                continue
        except ValueError:
            continue
        drive.require_lab_owner(item)
        result.setdefault(day, []).append(item["id"])
    return result


def _time(item):
    match = _stamp.search(item["name"])
    if match:
        try:
            return datetime.strptime(match[2], "%H%M%S").strftime("%H:%M:%S"), False
        except ValueError:
            pass
    created = datetime.fromisoformat(item["createdTime"].replace("Z", "+00:00"))
    return created.astimezone(LA_TZ).strftime("%H:%M:%S"), True


@lru_cache(maxsize=72)
def _day(day, epoch):
    roots = dates(epoch).get(day, [])
    folders = {}
    for row in _list(roots, FOLDERS):
        well = _alias.get(row["name"], row["name"])
        if well in WELLS or well == "manual":
            drive.require_lab_owner(row)
            folders[row["id"]] = ("manual", "") if well == "manual" else ("auto", well)
    wells = [key for key, (kind, _) in folders.items() if kind == "auto"]
    for row in _list(wells, FOLDERS + " and name = 'manual'"):
        drive.require_lab_owner(row)
        parent = next(p for p in row["parents"] if p in wells)
        folders[row["id"]] = ("manual", folders[parent][1])
    photos = {}
    for item in _list(folders, "mimeType = 'image/jpeg' or mimeType = 'image/png'"):
        parent = next(p for p in item["parents"] if p in folders)
        kind, well = folders[parent]
        clock, estimated = _time(item)
        photos[item["id"]] = dict(id=item["id"], name=item["name"], kind=kind,
            well=well, time=clock, estimated=estimated, size=int(item.get("size", 0)),
            version=item.get("modifiedTime", ""))
    return photos


def images(day):
    with _lock:
        return _day(day, int(monotonic() // 300))


@bp.errorhandler(Exception)
def unavailable(exc):
    if isinstance(exc, HTTPException):
        return jsonify(error=exc.description), exc.code
    current_app.logger.exception("Drive library error")
    return jsonify(error="Drive unavailable. Check the lab connection and authorization, then refresh."), 502


@bp.get("/dates")
def calendar():
    with _lock:
        if request.args.get("refresh") == "1":
            dates.cache_clear()
            _day.cache_clear()
        days = sorted(dates(int(monotonic() // 300)), reverse=True)
    return jsonify(days=days, today=datetime.now(LA_TZ).date().isoformat())


@bp.get("/day/<day>")
def listing(day):
    return jsonify(list(images(day).values()))


def _get(day, key):
    item = images(day).get(key)
    if not item:
        abort(404, "Image unavailable. Refresh the library.")
    if not 0 < item["size"] <= 32000000:
        abort(413, "Invalid or oversized image.")
    return item


def _read(key):
    return drive.get_client().files().get_media(fileId=key, supportsAllDrives=True).execute(num_retries=2)


@lru_cache(maxsize=160)
def _thumb(key, version):
    with Image.open(BytesIO(_read(key))) as source:
        if source.width * source.height > 40000000:
            abort(413)
        source.thumbnail((384, 288))
        out = BytesIO()
        ImageOps.exif_transpose(source).convert("RGB").save(out, "JPEG", quality=80)
        return out.getvalue()


@bp.get("/image/<day>/<key>")
def photo(day, key):
    item = _get(day, key)
    thumb = request.args.get("thumb") == "1"
    data = _thumb(key, item["version"]) if thumb else _read(key)
    response = send_file(BytesIO(data), mimetype="image/jpeg" if thumb or not data.startswith(b"\x89PNG") else "image/png",
                         download_name=item["name"], as_attachment="download" in request.args)
    response.headers["Cache-Control"] = "private, max-age=300" if thumb else "private, no-store"
    return response


@bp.post("/zip")
def bundle():
    selection = request.get_json(silent=True)
    if not isinstance(selection, list) or not 1 <= len(selection) <= 500:
        abort(400, "Select 1–500 images per download.")
    files = {}
    for pair in selection:
        if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(x, str) for x in pair):
            abort(400)
        files[tuple(pair)] = _get(*pair)
    if sum(row["size"] for row in files.values()) > 256*1024**2:
        abort(413, "Choose fewer images. Maximum ZIP size is 256 MB.")
    output = SpooledTemporaryFile(max_size=4*1024**2)
    try:
        with ZipFile(output, "w") as archive:
            for i, ((day, key), row) in enumerate(files.items(), 1):
                name = re.sub(r"[^\w.-]", "_", row["name"])
                archive.writestr(f"{day}/{row['well'] or 'unassigned'}/{row['kind']}/{i:03}_{name}", _read(key))
        output.seek(0)
        return send_file(output, mimetype="application/zip", as_attachment=True, download_name="Drive-photos.zip")
    except Exception:
        output.close()
        raise
