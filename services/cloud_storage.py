"""
services/cloud_storage.py
────────────────────────────────────────────────────────────────
AWS S3 cloud storage client and background uploader for captured
microscopy scan images.
────────────────────────────────────────────────────────────────
"""

import os
import re
import threading

from config import S3_BUCKET, S3_REGION

try:
    import boto3
    _BOTO3_AVAILABLE = True
except ImportError:
    boto3 = None
    _BOTO3_AVAILABLE = False

BUCKET = S3_BUCKET
REGION = S3_REGION

SHORT_TO_FULL_WELL = {
    "bl": "bottom_left",
    "bm": "bottom_middle",
    "br": "bottom_right",
    "tl": "top_left",
    "tm": "top_middle",
    "tr": "top_right",
}
TILE_FILENAME_PATTERN = re.compile(
    r"^(?P<short>bl|bm|br|tl|tm|tr)_(?P<x>-?\d+)_(?P<y>-?\d+)_(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})_(?P<hms>\d{6})\.jpg$"
)

_upload_lock = threading.Lock()
_client = None


def parse_tile_filename(filename: str) -> tuple[str, str, str] | None:
    """
    Parse `<well_short>_<x>_<y>_<YYYYMMDD_HHMMSS>.jpg` into:
      `(well_full, "<x>_<y>", "YYYY-MM-DD")`
    Returns None if `filename` does not match the canonical tile pattern.
    """
    match = TILE_FILENAME_PATTERN.fullmatch(filename)
    if not match:
        return None
    well_full = SHORT_TO_FULL_WELL[match["short"]]
    coord = f"{match['x']}_{match['y']}"
    day = f"{match['year']}-{match['month']}-{match['day']}"
    return well_full, coord, day


def get_client():
    """Return a cached boto3 S3 client for `REGION`."""
    global _client
    if not _BOTO3_AVAILABLE:
        raise RuntimeError("boto3 is not installed in this environment.")
    if _client is None:
        _client = boto3.client("s3", region_name=REGION)
    return _client


def object_key(filename: str) -> str | None:
    """Key is `<well_full>/<x>_<y>/<YYYY-MM-DD>/<filename>`, parsed from the tile filename."""
    parsed = parse_tile_filename(filename)
    if not parsed:
        return None
    well_full, coord, day = parsed
    return f"{well_full}/{coord}/{day}/{filename}"


def upload_pending_images(staging_dir: str) -> None:
    """
    Upload every .jpg under `staging_dir`, deleting each local file only after
    its upload succeeds. Files that fail stay in place and are retried on the next call.
    """
    if not _upload_lock.acquire(blocking=False):
        print("[UPLOAD] Upload already in progress, skipping.")
        return

    try:
        uploaded = failed = 0
        for directory, _, filenames in os.walk(staging_dir):
            for filename in sorted(filenames):
                key = object_key(filename)
                if key is None:
                    continue
                path = os.path.join(directory, filename)
                try:
                    get_client().upload_file(path, BUCKET, key)
                    os.remove(path)
                    uploaded += 1
                except Exception as e:
                    failed += 1
                    print(f"[UPLOAD] Failed to upload {path}: {e}")

        # Remove emptied hour/day/month folders, never the staging root itself.
        for directory, _, _ in os.walk(staging_dir, topdown=False):
            if directory != staging_dir and not os.listdir(directory):
                os.rmdir(directory)

        print(f"[UPLOAD] Uploaded {uploaded} to s3://{BUCKET}, {failed} failed")
    finally:
        _upload_lock.release()
