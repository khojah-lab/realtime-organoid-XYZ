"""
dev/migrate_storage_layout.py
────────────────────────────────────────────────────────────────
Safely migrate existing tiled 6-well scan images on Google Drive
and/or AWS S3 from the legacy 3-level layout:
    <well_full>/<coord>/<YYYY-MM-DD>/<filename>
to the 2-level layout:
    <YYYY-MM-DD>/<well_full>/<filename>

Dry-run by default. Pass --apply to execute remote changes.
Pause/stop xyz-drive-upload.service and xyz-aws-upload.service
before running with --apply so in-flight uploads do not race.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import cloud_storage, drive_backup, storage_manager

log = logging.getLogger("migrate_storage_layout")

LEGACY_WELL_NAMES = tuple(sorted(set(drive_backup.SHORT_TO_FULL_WELL.values())))


class _MemFolderCache:
    """In-memory folder-ID cache keyed by (parent_id, name)."""

    def __init__(self) -> None:
        self._data: dict[tuple[str, str], str] = {}

    def get(self, parent_id: str, name: str) -> str | None:
        return self._data.get((parent_id, name))

    def put(self, parent_id: str, name: str, folder_id: str) -> None:
        self._data[(parent_id, name)] = folder_id


def _find_folder(parent_id: str, name: str, cache: _MemFolderCache) -> str | None:
    cached = cache.get(parent_id, name)
    if cached:
        return cached
    matches = list(
        drive_backup.list_files(
            f"'{drive_backup.quote(parent_id)}' in parents "
            f"and mimeType = '{drive_backup.FOLDER_MIME}' "
            f"and name = '{drive_backup.quote(name)}'"
        )
    )
    if len(matches) > 1:
        raise RuntimeError(f"Duplicate Drive folder '{name}' under {parent_id}")
    if not matches:
        return None
    drive_backup.require_lab_owner(matches[0])
    folder_id = matches[0]["id"]
    cache.put(parent_id, name, folder_id)
    return folder_id


def _walk_drive_tree(folder_id: str, path_parts: tuple[str, ...]) -> tuple[list[tuple[str, dict]], list[tuple[int, str, str]]]:
    """
    Walk a Drive folder recursively.
    Returns:
      files:   list of (parent_folder_id, file_dict)
      folders: list of (depth, folder_id, display_path) including `folder_id` itself
    """
    files: list[tuple[str, dict]] = []
    folders: list[tuple[int, str, str]] = [(len(path_parts), folder_id, "/".join(path_parts))]
    children = list(drive_backup.list_files(f"'{drive_backup.quote(folder_id)}' in parents"))
    for child in children:
        if child.get("mimeType") == drive_backup.FOLDER_MIME:
            drive_backup.require_lab_owner(child)
            sub_files, sub_folders = _walk_drive_tree(child["id"], path_parts + (child["name"],))
            files.extend(sub_files)
            folders.extend(sub_folders)
        else:
            files.append((folder_id, child))
    return files, folders


def migrate_drive(*, apply: bool = False, prune_empty: bool = False) -> dict[str, int]:
    """
    Move legacy Drive tile files under `<root>/<well_full>/<coord>/<YYYY-MM-DD>/`
    to `<root>/<YYYY-MM-DD>/<well_full>/`.
    """
    stats = {
        "scanned": 0,
        "moved": 0,
        "skipped_duplicate": 0,
        "conflicts": 0,
        "folders_trashed": 0,
    }
    drive_backup.validate_destination()
    root_id = drive_backup.DRIVE_FOLDER_ID
    cache = _MemFolderCache()
    client = drive_backup.get_client()

    top_children = list(
        drive_backup.list_files(
            f"'{drive_backup.quote(root_id)}' in parents and mimeType = '{drive_backup.FOLDER_MIME}'"
        )
    )
    legacy_well_folders = [
        item for item in top_children if item.get("name") in LEGACY_WELL_NAMES
    ]

    all_legacy_folders: list[tuple[int, str, str]] = []
    for well_item in sorted(legacy_well_folders, key=lambda x: x["name"]):
        drive_backup.require_lab_owner(well_item)
        files, folders = _walk_drive_tree(well_item["id"], (well_item["name"],))
        all_legacy_folders.extend(folders)

        for parent_id, item in files:
            name = item.get("name", "")
            parsed = drive_backup.parse_tile_name(name)
            if not parsed:
                continue
            stats["scanned"] += 1
            well_full, _coord, day = parsed

            if apply:
                dest_id = drive_backup.date_well_folder(day, well_full, cache=cache)
            else:
                day_id = _find_folder(root_id, day, cache)
                dest_id = _find_folder(day_id, well_full, cache) if day_id else None

            if dest_id == parent_id:
                stats["skipped_duplicate"] += 1
                continue

            if dest_id is not None:
                existing = list(
                    drive_backup.list_files(
                        f"'{drive_backup.quote(dest_id)}' in parents "
                        f"and name = '{drive_backup.quote(name)}'"
                    )
                )
                if existing:
                    src_md5 = item.get("md5Checksum")
                    if len(existing) == 1 and src_md5 and existing[0].get("md5Checksum") == src_md5:
                        log.info("[DRIVE] Already exists with matching MD5, skipping: %s -> %s/%s/", name, day, well_full)
                        stats["skipped_duplicate"] += 1
                    else:
                        log.warning("[DRIVE] Conflict at %s/%s/%s; skipping for manual review", day, well_full, name)
                        stats["conflicts"] += 1
                    continue

            if not apply:
                log.info("[DRIVE][DRY-RUN] Would move %s -> %s/%s/%s", name, day, well_full, name)
                stats["moved"] += 1
                continue

            client.files().update(
                fileId=item["id"],
                addParents=dest_id,
                removeParents=parent_id,
                fields="id,parents",
                supportsAllDrives=True,
            ).execute(num_retries=3)
            log.info("[DRIVE] Moved %s -> %s/%s/%s", name, day, well_full, name)
            stats["moved"] += 1

    if prune_empty:
        # Process deepest folders first (<date>, then <coord>, then <well>).
        for _depth, folder_id, display in sorted(all_legacy_folders, key=lambda x: x[0], reverse=True):
            remaining = list(drive_backup.list_files(f"'{drive_backup.quote(folder_id)}' in parents"))
            if remaining:
                continue
            if not apply:
                log.info("[DRIVE][DRY-RUN] Would trash empty legacy folder: %s", display)
                continue
            client.files().update(
                fileId=folder_id,
                body={"trashed": True},
                fields="id,trashed",
                supportsAllDrives=True,
            ).execute(num_retries=3)
            log.info("[DRIVE] Trashed empty legacy folder: %s", display)
            stats["folders_trashed"] += 1

    return stats


def _head_s3_object(client, bucket: str, key: str) -> dict | None:
    try:
        return client.head_object(Bucket=bucket, Key=key)
    except Exception as exc:
        code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound"):
            return None
        raise


def _update_local_aws_receipt(db_path: Path, old_key: str, new_key: str) -> None:
    if not db_path.is_file():
        return
    with sqlite3.connect(str(db_path), timeout=15) as db:
        db.execute(
            "UPDATE jobs SET remote=? WHERE provider='aws' AND remote=?",
            (new_key, old_key),
        )
        db.commit()


def migrate_s3(
    *,
    apply: bool = False,
    keep_old: bool = False,
    update_db: bool = True,
    db_path: Path | None = None,
) -> dict[str, int]:
    """
    Copy, verify, and (unless `keep_old`) delete legacy S3 tile objects from
    `<well_full>/<coord>/<YYYY-MM-DD>/<filename>` to `<YYYY-MM-DD>/<well_full>/<filename>`.
    """
    stats = {
        "scanned": 0,
        "moved": 0,
        "skipped_duplicate": 0,
        "conflicts": 0,
        "deleted_old": 0,
    }
    client = cloud_storage.get_client()
    bucket = cloud_storage.BUCKET
    effective_db = Path(db_path) if db_path is not None else Path(storage_manager.DB)

    paginator = client.get_paginator("list_objects_v2")
    for well_prefix in LEGACY_WELL_NAMES:
        for page in paginator.paginate(Bucket=bucket, Prefix=f"{well_prefix}/"):
            for item in page.get("Contents", []):
                old_key = item["Key"]
                filename = old_key.rsplit("/", 1)[-1]
                parsed = cloud_storage.parse_tile_filename(filename)
                if not parsed:
                    continue
                well_full, coord, day = parsed
                expected_old = f"{well_full}/{coord}/{day}/{filename}"
                if old_key != expected_old:
                    continue

                new_key = cloud_storage.object_key(filename)
                if not new_key or new_key == old_key:
                    continue

                stats["scanned"] += 1
                src_etag = item.get("ETag")
                src_size = item.get("Size")

                dest_head = _head_s3_object(client, bucket, new_key)
                dest_exists = False
                if dest_head is not None:
                    dest_etag = dest_head.get("ETag")
                    dest_size = dest_head.get("ContentLength")
                    if dest_etag == src_etag and dest_size == src_size:
                        dest_exists = True
                    else:
                        log.warning(
                            "[S3] Conflict at %s (src=%s/%s vs dest=%s/%s); skipping",
                            new_key, src_etag, src_size, dest_etag, dest_size,
                        )
                        stats["conflicts"] += 1
                        continue

                if not apply:
                    if dest_exists and keep_old:
                        log.info("[S3][DRY-RUN] Already exists at %s, skipping", new_key)
                        stats["skipped_duplicate"] += 1
                    else:
                        action = "delete old (already copied)" if dest_exists else "copy -> verify -> delete old"
                        if keep_old:
                            action = "copy -> verify (keep old)"
                        log.info("[S3][DRY-RUN] Would %s: %s -> %s", action, old_key, new_key)
                        stats["moved"] += 1
                    continue

                if not dest_exists:
                    client.copy_object(
                        Bucket=bucket,
                        CopySource={"Bucket": bucket, "Key": old_key},
                        Key=new_key,
                    )
                    verified = _head_s3_object(client, bucket, new_key)
                    if (
                        verified is None
                        or verified.get("ETag") != src_etag
                        or verified.get("ContentLength") != src_size
                    ):
                        log.error("[S3] Verification failed after copy for %s -> %s; keeping old key", old_key, new_key)
                        stats["conflicts"] += 1
                        continue

                if not keep_old:
                    client.delete_object(Bucket=bucket, Key=old_key)
                    stats["deleted_old"] += 1

                if update_db:
                    _update_local_aws_receipt(effective_db, old_key, new_key)

                if dest_exists and keep_old:
                    stats["skipped_duplicate"] += 1
                else:
                    stats["moved"] += 1
                    log.info("[S3] Migrated %s -> %s", old_key, new_key)

    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate existing Drive/S3 tile images from <well>/<coord>/<date>/ to <date>/<well>/."
    )
    parser.add_argument("--drive", action="store_true", help="Migrate Google Drive files.")
    parser.add_argument("--s3", action="store_true", help="Migrate AWS S3 objects.")
    parser.add_argument("--all", action="store_true", help="Migrate both Google Drive and AWS S3.")
    parser.add_argument("--apply", action="store_true", help="Execute changes (default is dry-run).")
    parser.add_argument(
        "--prune-empty",
        action="store_true",
        help="Drive only: move emptied legacy folders to Trash after migrating.",
    )
    parser.add_argument(
        "--keep-old",
        action="store_true",
        help="S3 only: keep old S3 keys after verifying the copied keys.",
    )
    parser.add_argument(
        "--no-update-db",
        action="store_true",
        help="S3 only: do not update matching jobs.remote keys in storage_state.sqlite3.",
    )
    parser.add_argument("--db", type=Path, default=None, help="Path to storage_state.sqlite3.")
    args = parser.parse_args(argv)

    run_drive = args.drive or args.all
    run_s3 = args.s3 or args.all
    if not (run_drive or run_s3):
        parser.error("Specify at least one of --drive, --s3, or --all.")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    mode = "APPLY" if args.apply else "DRY-RUN"
    log.info("Starting storage layout migration (%s)", mode)

    if run_drive:
        drive_stats = migrate_drive(apply=args.apply, prune_empty=args.prune_empty)
        log.info("Drive summary (%s): %s", mode, drive_stats)

    if run_s3:
        s3_stats = migrate_s3(
            apply=args.apply,
            keep_old=args.keep_old,
            update_db=not args.no_update_db,
            db_path=args.db,
        )
        log.info("S3 summary (%s): %s", mode, s3_stats)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
