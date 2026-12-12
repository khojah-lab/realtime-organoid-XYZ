"""Read-only Drive library scoped to the configured root. Never accept arbitrary Drive IDs."""
from collections import OrderedDict
from datetime import date, datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
from tempfile import SpooledTemporaryFile
from threading import RLock
from time import monotonic
from zipfile import ZipFile

from flask import Blueprint, abort, current_app, jsonify, request, send_file
from PIL import Image, ImageOps
from werkzeug.exceptions import HTTPException

from config import IMAGE_DIR, LA_TZ
from services import drive_backup as drive
from services.manual_archive import WELLS, day_of

bp = Blueprint("drive_library", __name__, url_prefix="/drive-library")
_meta_lock = RLock()
_dates_lock = RLock()
_day_locks: dict[str, RLock] = {}
_day_cache: OrderedDict[tuple[str, int], dict] = OrderedDict()
_DAY_CACHE_MAX = 72
_thumb_locks: dict[tuple[str, str], RLock] = {}
_thumb_cache: OrderedDict[tuple[str, str], bytes] = OrderedDict()
_THUMB_CACHE_MAX = 320
_stamp = re.compile(r"(?<!\d)(\d{8})_(\d{6})(?:_\d+)?(?:_x-?\d+_y-?\d+_z-?\d+)?(?:_n\d{4,})?(?=\.jpe?g$)", re.I)
_alias = {"top_center": "top_middle", "bottom_center": "bottom_middle"}


def _per_key_lock(mapping, key):
    with _meta_lock:
        lock = mapping.get(key)
        if lock is None:
            lock = RLock()
            mapping[key] = lock
        return lock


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
def _dates_cached(epoch):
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


def dates(epoch):
    with _dates_lock:
        return _dates_cached(epoch)


dates.cache_clear = _dates_cached.cache_clear


def _time(item):
    match = _stamp.search(item["name"])
    if match:
        try:
            return datetime.strptime(match[2], "%H%M%S").strftime("%H:%M:%S"), False
        except ValueError:
            pass
    created = datetime.fromisoformat(item["createdTime"].replace("Z", "+00:00"))
    return created.astimezone(LA_TZ).strftime("%H:%M:%S"), True


def _load_day_from_drive(day, epoch):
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


def _day(day, epoch):
    cache_key = (day, epoch)
    with _meta_lock:
        cached = _day_cache.get(cache_key)
        if cached is not None:
            _day_cache.move_to_end(cache_key)
            return cached
    with _per_key_lock(_day_locks, day):
        with _meta_lock:
            cached = _day_cache.get(cache_key)
            if cached is not None:
                _day_cache.move_to_end(cache_key)
                return cached
        photos = _load_day_from_drive(day, epoch)
        with _meta_lock:
            _day_cache[cache_key] = photos
            _day_cache.move_to_end(cache_key)
            while len(_day_cache) > _DAY_CACHE_MAX:
                _day_cache.popitem(last=False)
        return photos


def _clear_day_cache():
    with _meta_lock:
        _day_cache.clear()


_day.cache_clear = _clear_day_cache


def _invalidate_day(day):
    with _meta_lock:
        for key in [k for k in _day_cache if k[0] == day]:
            _day_cache.pop(key, None)


def refresh_scan_listing():
    with _dates_lock:
        dates.cache_clear()
    _day.cache_clear()


def images(day):
    return _day(day, int(monotonic() // 300))


@bp.errorhandler(Exception)
def unavailable(exc):
    if isinstance(exc, HTTPException):
        return jsonify(error=exc.description), exc.code
    current_app.logger.exception("Drive library error")
    return jsonify(error="Drive unavailable. Check the lab connection and authorization, then refresh."), 502


@bp.get("/dates")
def calendar():
    today = datetime.now(LA_TZ).date().isoformat()
    if request.args.get("refresh") == "1":
        with _dates_lock:
            dates.cache_clear()
        if request.args.get("all") == "1":
            _day.cache_clear()
        else:
            _invalidate_day(today)
            target_day = request.args.get("day", "")
            if target_day and target_day != today:
                _invalidate_day(target_day)
    days = sorted(dates(int(monotonic() // 300)), reverse=True)
    return jsonify(days=days, today=today)


@bp.get("/day/<day>")
def listing(day):
    if request.args.get("refresh") == "1":
        _invalidate_day(day)
        epoch = int(monotonic() // 300)
        if day not in dates(epoch):
            with _dates_lock:
                dates.cache_clear()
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


def _local_photo_path(item):
    name = item.get("name") or ""
    if not name or Path(name).name != name:
        return None
    if day_of(name):
        candidate = Path(IMAGE_DIR) / "manual" / name
    elif drive.parse_name(name):
        candidate = Path(IMAGE_DIR) / name
    else:
        return None
    if candidate.is_file() and not candidate.is_symlink():
        try:
            if item.get("size") and candidate.stat().st_size == item["size"]:
                return candidate
        except OSError:
            return None
    return None


def _local_thumb_path(item):
    name = item.get("name") or ""
    if not day_of(name):
        return None
    thumb = Path(IMAGE_DIR) / "manual" / ".thumbnails" / name
    if thumb.is_file() and not thumb.is_symlink():
        return thumb
    return None


def _thumb_from_bytes(raw_bytes):
    with Image.open(BytesIO(raw_bytes)) as source:
        if source.width * source.height > 40000000:
            abort(413)
        source.thumbnail((384, 288))
        out = BytesIO()
        ImageOps.exif_transpose(source).convert("RGB").save(out, "JPEG", quality=80)
        return out.getvalue()


def _thumb(key, version):
    cache_key = (key, version)
    with _meta_lock:
        cached = _thumb_cache.get(cache_key)
        if cached is not None:
            _thumb_cache.move_to_end(cache_key)
            return cached
    with _per_key_lock(_thumb_locks, cache_key):
        with _meta_lock:
            cached = _thumb_cache.get(cache_key)
            if cached is not None:
                _thumb_cache.move_to_end(cache_key)
                return cached
        data = _thumb_from_bytes(_read(key))
        with _meta_lock:
            _thumb_cache[cache_key] = data
            _thumb_cache.move_to_end(cache_key)
            while len(_thumb_cache) > _THUMB_CACHE_MAX:
                _thumb_cache.popitem(last=False)
        return data


def _clear_thumb_cache():
    with _meta_lock:
        _thumb_cache.clear()


_thumb.cache_clear = _clear_thumb_cache


@bp.get("/image/<day>/<key>")
def photo(day, key):
    item = _get(day, key)
    thumb = request.args.get("thumb") == "1"
    local_path = _local_photo_path(item)
    if thumb:
        local_thumb = _local_thumb_path(item) if local_path is not None else None
        if local_thumb is not None:
            data = local_thumb.read_bytes()
        elif local_path is not None:
            data = _thumb_from_bytes(local_path.read_bytes())
        else:
            data = _thumb(key, item["version"])
    elif local_path is not None:
        data = local_path.read_bytes()
    else:
        data = _read(key)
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
                local_path = _local_photo_path(row)
                payload = local_path.read_bytes() if local_path is not None else _read(key)
                archive.writestr(f"{day}/{row['well'] or 'unassigned'}/{row['kind']}/{i:03}_{name}", payload)
        output.seek(0)
        return send_file(output, mimetype="application/zip", as_attachment=True, download_name="Drive-photos.zip")
    except Exception:
        output.close()
        raise
