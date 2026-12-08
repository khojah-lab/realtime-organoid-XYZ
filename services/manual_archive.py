"""Write to YYYY-MM-DD/manual and also read legacy well/manual folders."""
import datetime as dt
import re
from functools import lru_cache
from time import monotonic

PATTERN = re.compile(r"manual_(\d{8}_\d{6})_\d{3}\.jpg")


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


def drain(root, day_filter=None, limit=10):
    import json
    import logging
    from services import drive_backup as d
    folders = {}
    count = 0
    for job in sorted((root / ".drive_pending").glob("manual_*.jpg.json"),
                      key=lambda f: f.stat().st_mtime):
        name = job.stem
        day = day_of(name)
        if not day or (day_filter and day != day_filter):
            continue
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
            if day not in folders:
                d.validate_destination()
                date_id = d.ensure_folder(d.DRIVE_FOLDER_ID, day)
                folders[day] = d.ensure_folder(date_id, "manual")
            file_id = d.upload_one(path, folders[day], d.checksum(path))
            receipts = root / ".drive_verified"
            receipts.mkdir(exist_ok=True)
            receipt = receipts / job.name
            tmp = receipt.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(data, file_id=file_id)))
            tmp.replace(receipt)
            job.unlink()
        except Exception:
            logging.exception("Retaining manual upload job %s", name)
            if job.exists():
                job.touch()
