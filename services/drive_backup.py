"""Independent backup of local originals. No AWS imports, reads or credentials."""
import datetime
import hashlib
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading

from config import (
    CHAMBER_NAMES, IMAGE_DIR, DRIVE_BACKUP_ENABLED, DRIVE_FOLDER_ID,
    DRIVE_TOKEN_FILE, DRIVE_STATE_FILE, DRIVE_BACKUP_INTERVAL,
    LA_TZ,
)

# Kept here so deployment does not replace the Pi's hardware config.py.
DRIVE_EXPECTED_EMAIL = os.getenv("XYZ_DRIVE_EXPECTED_EMAIL", "khojahlab@gmail.com")
DRIVE_START_AT = os.getenv("XYZ_DRIVE_START_AT", "")

log = logging.getLogger(__name__)
SCOPES = ["https://www.googleapis.com/auth/drive"]
SHORT_TO_FULL_WELL = {
    "bl": "bottom_left",
    "bm": "bottom_middle",
    "br": "bottom_right",
    "tl": "top_left",
    "tm": "top_middle",
    "tr": "top_right",
}
TILE_NAME = re.compile(
    r"^(?P<short>bl|bm|br|tl|tm|tr)_(?P<x>-?\d+)_(?P<y>-?\d+)_(?P<stamp>\d{8}_\d{6})\.jpg$"
)
NAME = re.compile(r"^(?P<well>" + "|".join(map(re.escape, CHAMBER_NAMES)) + r")_(?P<stamp>\d{8}_\d{6})\.jpg$")
FOLDER_MIME = "application/vnd.google-apps.folder"
_client_local = threading.local()
_run_lock = threading.Lock()
_start_lock = threading.Lock()
_started = False


def parse_tile_name(name):
    """Parse `<short>_<x>_<y>_<YYYYMMDD_HHMMSS>.jpg` into `(well_full, coord, day)` or None."""
    match = TILE_NAME.fullmatch(name)
    if match:
        try:
            dt = datetime.datetime.strptime(match["stamp"], "%Y%m%d_%H%M%S")
            return SHORT_TO_FULL_WELL[match["short"]], f"{match['x']}_{match['y']}", dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def parse_name(name):
    tile = parse_tile_name(name)
    if tile:
        return tile[0]
    match = NAME.fullmatch(name)
    if match:
        try:
            datetime.datetime.strptime(match["stamp"], "%Y%m%d_%H%M%S")
            return match["well"]
        except ValueError:
            pass
    return None


def get_client():
    client = getattr(_client_local, "client", None)
    if client is None:
        if not DRIVE_TOKEN_FILE.is_file():
            raise RuntimeError("Drive token missing; run scripts/authorize_drive.py.")
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        from google_auth_httplib2 import AuthorizedHttp
        import httplib2
        credentials = Credentials.from_authorized_user_file(str(DRIVE_TOKEN_FILE), SCOPES)
        # Bound network stalls, and never share an httplib2 client across threads.
        http = AuthorizedHttp(credentials, http=httplib2.Http(timeout=60))
        client = build("drive", "v3", http=http, cache_discovery=False)
        _client_local.client = client
    return client


def quote(value):
    return value.replace("\\", "\\\\").replace("'", "\\'")


def list_files(query):
    page_token = None
    while True:
        page = get_client().files().list(
            q="trashed = false and (" + query + ")",
            fields="nextPageToken,files(id,name,mimeType,md5Checksum,size,owners(emailAddress))",
            pageSize=1000, pageToken=page_token,
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute(num_retries=3)
        yield from page.get("files", [])
        page_token = page.get("nextPageToken")
        if not page_token:
            break


def _reject_archive_folder(api, root):
    """Fail closed if the configured Drive root is named 'archive' or nested inside one."""
    if (root.get("name") or "").strip().lower() == "archive":
        raise RuntimeError("Drive destination points to an 'archive' folder; update XYZ_DRIVE_FOLDER_ID.")
    seen = {root.get("id")}
    parents = list(root.get("parents") or [])
    for _ in range(5):
        if not parents:
            return
        next_parents = []
        for pid in parents:
            if not pid or pid in seen:
                continue
            seen.add(pid)
            parent = api.files().get(
                fileId=pid,
                fields="id,name,parents",
                supportsAllDrives=True,
            ).execute(num_retries=3)
            if (parent.get("name") or "").strip().lower() == "archive":
                raise RuntimeError(
                    "Drive destination is inside an 'archive' folder; move it out or update XYZ_DRIVE_FOLDER_ID."
                )
            next_parents.extend(parent.get("parents") or [])
        parents = next_parents


def validate_destination():
    """Fail closed if the OAuth account or root is not the lab's My Drive."""
    if not DRIVE_FOLDER_ID or not DRIVE_EXPECTED_EMAIL:
        raise RuntimeError("Drive target and expected lab email are required.")
    api = get_client()
    user = api.about().get(fields="user(emailAddress)").execute(num_retries=3)
    if user.get("user", {}).get("emailAddress", "").lower() != DRIVE_EXPECTED_EMAIL.lower():
        raise RuntimeError("Drive OAuth account does not match the expected lab account.")
    root = api.files().get(
        fileId=DRIVE_FOLDER_ID,
        fields="id,name,mimeType,trashed,parents,owners(emailAddress),capabilities(canAddChildren)",
        supportsAllDrives=True,
    ).execute(num_retries=3)
    if (root.get("mimeType") != FOLDER_MIME or root.get("trashed")
            or not root.get("capabilities", {}).get("canAddChildren")):
        raise RuntimeError("Drive destination is not an available writable folder.")
    require_lab_owner(root)
    _reject_archive_folder(api, root)


def require_lab_owner(item):
    if DRIVE_EXPECTED_EMAIL.lower() not in {
        owner.get("emailAddress", "").lower() for owner in item.get("owners", [])
    }:
        raise RuntimeError("Drive folder is not owned by the expected lab account.")


def cutoff_time():
    try:
        value = datetime.datetime.fromisoformat(DRIVE_START_AT)
        if value.utcoffset() is None:
            raise ValueError("missing offset")
        return value.astimezone(datetime.timezone.utc)
    except ValueError as exc:
        raise RuntimeError("Set a fixed XYZ_DRIVE_START_AT with timezone offset before uploading.") from exc


def capture_time(name):
    match = NAME.fullmatch(name)
    taken = datetime.datetime.strptime(match["stamp"], "%Y%m%d_%H%M%S")
    # Reject ambiguous/nonexistent DST wall times rather than guessing a date.
    return LA_TZ.localize(taken, is_dst=None)


def _is_valid_cached_folder(folder_id, parent_id, name):
    """Verify a cached Drive folder still resides under `parent_id` with `name` and is not trashed."""
    try:
        item = get_client().files().get(
            fileId=folder_id,
            fields="id,name,mimeType,trashed,parents,owners(emailAddress)",
            supportsAllDrives=True,
        ).execute(num_retries=3)
    except Exception as exc:
        if "404" in str(exc) or "notFound" in str(exc):
            return False
        raise
    if (
        item.get("mimeType") != FOLDER_MIME
        or item.get("trashed")
        or item.get("name") != name
        or parent_id not in (item.get("parents") or [])
    ):
        return False
    try:
        require_lab_owner(item)
    except RuntimeError:
        return False
    return True


def ensure_folder(parent_id, name, cache=None):
    """
    Find or create a single child folder `name` under `parent_id`, using optional
    `cache` (object with `.get(parent_id, name)` and `.put(parent_id, name, folder_id)`).
    Cached folder IDs are verified against Drive so folders moved (e.g. into archive),
    renamed, or trashed are never silently reused.
    """
    if cache is not None:
        cached = cache.get(parent_id, name)
        if cached:
            if _is_valid_cached_folder(cached, parent_id, name):
                return cached
            log.warning(
                "Cached Drive folder %s for '%s' under %s is stale (moved, renamed, or trashed); re-resolving.",
                cached, name, parent_id,
            )
            if hasattr(cache, "delete"):
                cache.delete(parent_id, name)
            elif hasattr(cache, "clear"):
                cache.clear()
    matches = list(list_files(
        f"'{quote(parent_id)}' in parents and mimeType = '{FOLDER_MIME}' and name = '{quote(name)}'"
    ))
    if len(matches) > 1:
        raise RuntimeError(f"Duplicate Drive folder '{name}' under {parent_id}")
    if matches:
        require_lab_owner(matches[0])
        folder_id = matches[0]["id"]
    else:
        folder_id = get_client().files().create(
            body={"name": name, "parents": [parent_id], "mimeType": FOLDER_MIME},
            fields="id", supportsAllDrives=True,
        ).execute()["id"]
    if cache is not None:
        cache.put(parent_id, name, folder_id)
    return folder_id


def date_well_folder(day, well_full, cache=None):
    """Resolve `<DRIVE_FOLDER_ID>/<YYYY-MM-DD>/<well_full>` folder ID."""
    if not DRIVE_FOLDER_ID:
        raise RuntimeError("XYZ_DRIVE_FOLDER_ID is empty.")
    day_id = ensure_folder(DRIVE_FOLDER_ID, day, cache=cache)
    return ensure_folder(day_id, well_full, cache=cache)


def tile_folder(well_full, coord, day, cache=None):
    """Resolve `<DRIVE_FOLDER_ID>/<YYYY-MM-DD>/<well_full>` folder ID for a tile."""
    return date_well_folder(day, well_full, cache=cache)


def day_folders(day):
    matches = list(list_files(
        f"'{quote(DRIVE_FOLDER_ID)}' in parents and mimeType = '{FOLDER_MIME}' and name = '{quote(day)}'"
    ))
    if len(matches) > 1:
        raise RuntimeError("Duplicate Drive date folder: " + day)
    if matches:
        require_lab_owner(matches[0])
        parent = matches[0]["id"]
    else:
        parent = get_client().files().create(
            body={"name": day, "parents": [DRIVE_FOLDER_ID], "mimeType": FOLDER_MIME},
            fields="id", supportsAllDrives=True,
        ).execute()["id"]
    return well_folders(parent)


def well_folders(parent):
    if not parent:
        raise RuntimeError("XYZ_DRIVE_FOLDER_ID is empty.")
    folders = {}
    for item in list_files(f"'{quote(parent)}' in parents and mimeType = '{FOLDER_MIME}'"):
        if item["name"] in CHAMBER_NAMES:
            require_lab_owner(item)
            if item["name"] in folders:
                raise RuntimeError("Duplicate Drive well folder: " + item["name"])
            folders[item["name"]] = item["id"]
    for well in CHAMBER_NAMES:
        if well not in folders:
            item = get_client().files().create(
                body={"name": well, "parents": [parent], "mimeType": FOLDER_MIME},
                fields="id", supportsAllDrives=True,
            ).execute()
            folders[well] = item["id"]
    return folders


def checksum(path):
    digest = hashlib.md5()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def upload_one(path, folder, digest):
    """Recover an interrupted upload without silently duplicating or overwriting."""
    matches = list(list_files(f"'{quote(folder)}' in parents and name = '{quote(path.name)}'"))
    if matches:
        if len(matches) != 1 or matches[0].get("md5Checksum") != digest:
            raise RuntimeError("Drive name conflict; preserve both files for manual review.")
        return matches[0]["id"]
    from googleapiclient.http import MediaFileUpload
    media = MediaFileUpload(str(path), mimetype="image/jpeg", resumable=True)
    try:
        request = get_client().files().create(
            body={"name": path.name, "parents": [folder]},
            media_body=media, fields="id,md5Checksum", supportsAllDrives=True,
        )
        result = None
        while result is None:
            _, result = request.next_chunk(num_retries=3)
    finally:
        media.stream().close()
    if result.get("md5Checksum") != digest:
        raise RuntimeError("Drive checksum mismatch; backup remains pending.")
    return result["id"]


def backup_once(image_dir=IMAGE_DIR, state_file=DRIVE_STATE_FILE):
    """Scan local originals, record verified uploads, never delete local/AWS files."""
    stats = {"uploaded": 0, "skipped": 0, "historical": 0, "failed": 0}
    if not _run_lock.acquire(blocking=False):
        return stats
    connection = None
    try:
        start = cutoff_time()
        validate_destination()
        state_file = Path(state_file)
        state_file.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(state_file), timeout=30)
        connection.execute(
            "CREATE TABLE IF NOT EXISTS uploaded (target TEXT, path TEXT, size INTEGER, "
            "mtime_ns INTEGER, md5 TEXT, file_id TEXT, PRIMARY KEY(target,path))"
        )
        connection.execute("CREATE TABLE IF NOT EXISTS policy (target TEXT PRIMARY KEY, start_at TEXT)")
        saved = connection.execute("SELECT start_at FROM policy WHERE target=?", (DRIVE_FOLDER_ID,)).fetchone()
        if saved and saved[0] != start.isoformat():
            raise RuntimeError("Drive start time differs from the saved policy; restore the original start time.")
        connection.execute("INSERT OR IGNORE INTO policy VALUES (?,?)", (DRIVE_FOLDER_ID, start.isoformat()))
        connection.commit()
        folders = {}
        receipt_target = DRIVE_FOLDER_ID + "|daily-v1"
        for path in sorted(Path(image_dir).rglob("*.jpg")):
            well = parse_name(path.name)
            if not well or path.is_symlink():
                continue
            try:
                taken = capture_time(path.name)
                if taken < start:
                    stats["historical"] += 1
                    continue
                day = taken.strftime("%Y-%m-%d")
                before = path.stat()
                identity = str(path.resolve())
                row = connection.execute(
                    "SELECT size,mtime_ns FROM uploaded WHERE target=? AND path=?",
                    (receipt_target, identity),
                ).fetchone()
                if row == (before.st_size, before.st_mtime_ns):
                    stats["skipped"] += 1
                    continue
                digest = checksum(path)
                if day not in folders:
                    folders[day] = day_folders(day)
                file_id = upload_one(path, folders[day][well], digest)
                after = path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise RuntimeError("Local capture changed during upload; will retry.")
                connection.execute(
                    "INSERT OR REPLACE INTO uploaded VALUES (?,?,?,?,?,?)",
                    (receipt_target, identity, before.st_size, before.st_mtime_ns, digest, file_id),
                )
                connection.commit()
                stats["uploaded"] += 1
                log.info("Drive verified: %s", path.name)
            except Exception:
                stats["failed"] += 1
                log.exception("Drive backup pending: %s", path.name)
                # An authorization/folder outage affects every file; retry next cycle.
                if not folders:
                    break
    finally:
        if connection is not None:
            connection.close()
        _run_lock.release()
    return stats


def start_drive_backup():
    """Optional worker; missing SDK/auth never prevents the main server starting."""
    global _started
    if not DRIVE_BACKUP_ENABLED:
        return
    with _start_lock:
        if _started:
            return
        _started = True

    def work():
        import time
        while True:
            try:
                stats = backup_once()
                log.info("Drive backup: %s", stats)
            except Exception:
                log.exception("Drive backup unavailable; local originals retained")
            time.sleep(DRIVE_BACKUP_INTERVAL)

    threading.Thread(target=work, daemon=True, name="IndependentDriveBackup").start()
