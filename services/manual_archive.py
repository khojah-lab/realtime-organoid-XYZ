"""Write to YYYY-MM-DD/manual and also read legacy well/manual folders."""
import datetime as dt
import re
from functools import lru_cache
from time import monotonic

PATTERN = re.compile(r"manual_(\d{8}_\d{6})(?:_\d{3})?(?:_x-?\d+_y-?\d+_z-?\d+)?(?:_n\d{4,})?\.jpg")


def day_of(name):
    match = PATTERN.fullmatch(name)
    if match:
        try:
            return dt.datetime.strptime(match[1], "%Y%m%d_%H%M%S").date().isoformat()
        except ValueError:
            pass


def children(parent, condition):
    from services import drive_backup as d
    return d.list_files(f"'{d.quote(parent)}' in parents and {condition}")


@lru_cache(maxsize=32)
def index(day, minute):
    from services import drive_backup as d
    parent = d.DRIVE_FOLDER_ID
    if not parent:
        raise RuntimeError("Drive root missing")
    def folder_id(pid, name):
        rows = list(children(pid, f"mimeType = '{d.FOLDER_MIME}' and name = '{d.quote(name)}'"))
        if not rows:
            return None
        if len(rows) != 1:
            raise RuntimeError("Duplicate folders")
        d.require_lab_owner(rows[0])
        return rows[0]["id"]

    date_id = folder_id(parent, day)
    if not date_id:
        return {}
    folders = []
    for child in children(date_id, f"mimeType = '{d.FOLDER_MIME}'"):
        if child["name"] in WELLS or child["name"] == "manual":
            d.require_lab_owner(child)
            fid = child["id"] if child["name"] == "manual" else folder_id(child["id"], "manual")
            if fid:
                folders.append(fid)
    if not folders:
        return {}
    parents = " or ".join(f"'{d.quote(fid)}' in parents" for fid in folders)
    result = {}
    for item in d.list_files(f"({parents}) and mimeType = 'image/jpeg'"):
        if day_of(item["name"]) == day:
            d.require_lab_owner(item)
            if item["name"] in result:
                raise RuntimeError("Duplicate photo")
            result[item["name"]] = item
    return result


def remote(day):
    return index(day, int(monotonic() // 60))


def fetch(name):
    from services import drive_backup as d
    item = remote(day_of(name)).get(name)
    if not item:
        raise FileNotFoundError(name)
    if not 0 < int(item["size"]) <= 16000000:
        raise ValueError("Unexpected image size")
    return d.get_client().files().get_media(fileId=item["id"], supportsAllDrives=True).execute(num_retries=1)

WELLS = tuple(row + "_" + col for row in ("top", "bottom")
              for col in ("left", "middle", "right"))


def resolve(before, after):
    if not before or not after or before["current_position"] != after["current_position"]:
        return None
    if any(s["in_motion"] or s["position_uncertain"] for s in (before, after)):
        return None
    pos = after["current_position"]
    radius = after["geometry"]["well_radius_steps"]
    matches = [key for key, (x, y) in after["bookmarks"].items()
               if key in WELLS and (pos["x"]-x)**2 + (pos["y"]-y)**2 <= radius**2]
    return matches[0] if len(matches) == 1 else None


_retry_state: dict[str, tuple[int, float]] = {}


def _ready_jobs(root, day_filter=None, respect_backoff=False):
    import time
    pending_dir = root / ".drive_pending"
    if not pending_dir.is_dir():
        return []
    now = time.monotonic()
    jobs = []
    for job in sorted(pending_dir.glob("manual_*.jpg.json"), key=lambda f: f.stat().st_mtime):
        name = job.stem
        day = day_of(name)
        if not day or (day_filter and day != day_filter):
            continue
        if respect_backoff:
            _, next_try = _retry_state.get(name, (0, 0.0))
            if next_try > now:
                continue
        jobs.append((job, name, day))
    return jobs


def has_pending(root, day_filter=None):
    return bool(_ready_jobs(root, day_filter=day_filter, respect_backoff=True))


def drain(root, day_filter=None, limit=10, folder_cache=None, validated_cache=None):
    import json
    import logging
    import time
    from services import drive_backup as d
    folders = folder_cache if folder_cache is not None else {}
    count = 0
    uploaded = 0
    for job, name, day in _ready_jobs(root, day_filter=day_filter, respect_backoff=folder_cache is not None):
        if count >= limit:
            break
        count += 1
        try:
            data = json.loads(job.read_text())
            data.pop("well", None)  # Older queued jobs included a well.
            path = root / name
            if (data["destination"] != d.DRIVE_FOLDER_ID
                    or path.is_symlink() or not path.is_file()):
                raise ValueError("Verify manual queue destination and file")
            cache_key = (d.DRIVE_FOLDER_ID, day)
            if cache_key not in folders:
                now = time.monotonic()
                if (validated_cache is None
                        or validated_cache.get("target") != d.DRIVE_FOLDER_ID
                        or now - validated_cache.get("at", 0.0) >= 60):
                    d.validate_destination()
                    if validated_cache is not None:
                        validated_cache["target"] = d.DRIVE_FOLDER_ID
                        validated_cache["at"] = now
                date_id = d.ensure_folder(d.DRIVE_FOLDER_ID, day)
                folders[cache_key] = d.ensure_folder(date_id, "manual")
            file_id = d.upload_one(path, folders[cache_key], d.checksum(path))
            receipts = root / ".drive_verified"
            receipts.mkdir(exist_ok=True)
            receipt = receipts / job.name
            tmp = receipt.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(data, file_id=file_id)))
            tmp.replace(receipt)
            job.unlink()
            _retry_state.pop(name, None)
            uploaded += 1
        except Exception:
            logging.exception("Retaining manual upload job %s", name)
            folders.pop((d.DRIVE_FOLDER_ID, day), None)
            if validated_cache is not None:
                validated_cache.clear()
            attempts = _retry_state.get(name, (0, 0.0))[0] + 1
            delay = min(300, 15 * (2 ** min(attempts - 1, 4)))
            _retry_state[name] = (attempts, time.monotonic() + delay)
            if job.exists():
                job.touch()
    return uploaded
