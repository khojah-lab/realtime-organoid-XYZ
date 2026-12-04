"""Unit tests for dev/migrate_storage_layout.py (Drive & S3 layout migration)."""

from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from dev import migrate_storage_layout as mig
from services import cloud_storage, drive_backup, storage_manager


class _FakeDriveStore:
    """In-memory Drive tree supporting list_files, create, and update."""

    def __init__(self, owner: str = "khojahlab@gmail.com") -> None:
        self.owner = owner
        self.nodes: dict[str, dict] = {
            "root": {
                "id": "root",
                "name": "root",
                "mimeType": drive_backup.FOLDER_MIME,
                "parents": [],
                "trashed": False,
                "owners": [{"emailAddress": owner}],
            }
        }
        self._seq = 0

    def add_folder(self, parent_id: str, name: str, fid: str | None = None) -> str:
        self._seq += 1
        fid = fid or f"dir_{self._seq}"
        self.nodes[fid] = {
            "id": fid,
            "name": name,
            "mimeType": drive_backup.FOLDER_MIME,
            "parents": [parent_id],
            "trashed": False,
            "owners": [{"emailAddress": self.owner}],
        }
        return fid

    def add_file(self, parent_id: str, name: str, md5: str, fid: str | None = None) -> str:
        self._seq += 1
        fid = fid or f"file_{self._seq}"
        self.nodes[fid] = {
            "id": fid,
            "name": name,
            "mimeType": "image/jpeg",
            "parents": [parent_id],
            "md5Checksum": md5,
            "size": "123",
            "trashed": False,
            "owners": [{"emailAddress": self.owner}],
        }
        return fid

    def list_files(self, query: str):
        import re

        parent_m = re.search(r"'([^']+)' in parents", query)
        parent_id = parent_m.group(1) if parent_m else None
        name_m = re.search(r"name = '([^']+)'", query)
        name_val = name_m.group(1) if name_m else None
        mime_m = re.search(r"mimeType = '([^']+)'", query)
        mime_val = mime_m.group(1) if mime_m else None

        for node in list(self.nodes.values()):
            if node.get("trashed"):
                continue
            if parent_id and parent_id not in node.get("parents", []):
                continue
            if name_val and node.get("name") != name_val:
                continue
            if mime_val and node.get("mimeType") != mime_val:
                continue
            yield dict(node)

    def make_client(self):
        store = self

        class _Files:
            def get(self, fileId=None, fields=None, supportsAllDrives=True):
                return mock.Mock(execute=lambda num_retries=3: dict(store.nodes[fileId]))

            def create(self, body=None, fields=None, supportsAllDrives=True):
                fid = store.add_folder(body["parents"][0], body["name"])
                return mock.Mock(execute=lambda num_retries=3: {"id": fid})

            def update(self, fileId=None, addParents=None, removeParents=None, body=None, fields=None, supportsAllDrives=True):
                def _exec(num_retries=3):
                    node = store.nodes[fileId]
                    if body and "trashed" in body:
                        node["trashed"] = bool(body["trashed"])
                    if removeParents:
                        for p in removeParents.split(","):
                            if p in node["parents"]:
                                node["parents"].remove(p)
                    if addParents:
                        for p in addParents.split(","):
                            if p not in node["parents"]:
                                node["parents"].append(p)
                    return {"id": fileId, "parents": list(node["parents"]), "trashed": node["trashed"]}

                return mock.Mock(execute=_exec)

        return mock.Mock(files=lambda: _Files())


class _FakeS3Error(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _FakeS3Client:
    def __init__(self, objects: dict[str, tuple[str, int]]) -> None:
        # key -> (etag, size)
        self.objects = dict(objects)

    def get_paginator(self, name: str):
        assert name == "list_objects_v2"
        client = self

        class _Paginator:
            def paginate(self, Bucket=None, Prefix=""):
                contents = [
                    {"Key": k, "ETag": etag, "Size": size}
                    for k, (etag, size) in sorted(client.objects.items())
                    if k.startswith(Prefix)
                ]
                return [{"Contents": contents}]

        return _Paginator()

    def head_object(self, Bucket=None, Key=None):
        if Key not in self.objects:
            raise _FakeS3Error("404")
        etag, size = self.objects[Key]
        return {"ETag": etag, "ContentLength": size}

    def copy_object(self, Bucket=None, CopySource=None, Key=None):
        src_key = CopySource["Key"]
        self.objects[Key] = self.objects[src_key]
        return {"CopyObjectResult": {"ETag": self.objects[Key][0]}}

    def delete_object(self, Bucket=None, Key=None):
        self.objects.pop(Key, None)
        return {}


class MigrateStorageLayoutTests(unittest.TestCase):
    def test_drive_dry_run_makes_no_changes_and_apply_moves_and_prunes(self):
        store = _FakeDriveStore()
        bl_dir = store.add_folder("root", "bottom_left", "legacy_bl")
        coord_dir = store.add_folder(bl_dir, "0_0", "legacy_coord")
        day_dir = store.add_folder(coord_dir, "2026-12-01", "legacy_day")
        f1 = store.add_file(day_dir, "bl_0_0_20261201_010000.jpg", "md5_a", "file_a")

        # Also add a pre-existing destination conflict for a second file.
        f_conflict = store.add_file(day_dir, "bl_0_0_20261201_020000.jpg", "md5_old", "file_conflict")
        dest_day = store.add_folder("root", "2026-12-01", "dest_day")
        dest_bl = store.add_folder(dest_day, "bottom_left", "dest_bl")
        store.add_file(dest_bl, "bl_0_0_20261201_020000.jpg", "md5_different", "file_existing")

        client = store.make_client()
        with (
            mock.patch.object(drive_backup, "DRIVE_FOLDER_ID", "root"),
            mock.patch.object(drive_backup, "DRIVE_EXPECTED_EMAIL", "khojahlab@gmail.com"),
            mock.patch.object(drive_backup, "validate_destination"),
            mock.patch.object(drive_backup, "list_files", side_effect=store.list_files),
            mock.patch.object(drive_backup, "get_client", return_value=client),
        ):
            dry = mig.migrate_drive(apply=False, prune_empty=True)
            self.assertEqual(dry["scanned"], 2)
            self.assertEqual(dry["moved"], 1)
            self.assertEqual(dry["conflicts"], 1)
            self.assertEqual(dry["folders_trashed"], 0)
            # Dry-run must leave parent untouched
            self.assertEqual(store.nodes[f1]["parents"], [day_dir])

            applied = mig.migrate_drive(apply=True, prune_empty=True)
            self.assertEqual(applied["moved"], 1)
            self.assertEqual(applied["conflicts"], 1)
            self.assertEqual(store.nodes[f1]["parents"], [dest_bl])
            # Legacy folder still holds the conflicted file, so it must NOT be trashed
            self.assertEqual(store.nodes[f_conflict]["parents"], [day_dir])
            self.assertFalse(store.nodes[day_dir]["trashed"])
            self.assertEqual(applied["folders_trashed"], 0)

            # Remove the conflicted file manually and re-run prune -> all 3 legacy folders trashed
            store.nodes[f_conflict]["trashed"] = True
            pruned = mig.migrate_drive(apply=True, prune_empty=True)
            self.assertEqual(pruned["folders_trashed"], 3)
            self.assertTrue(store.nodes[day_dir]["trashed"])
            self.assertTrue(store.nodes[coord_dir]["trashed"])
            self.assertTrue(store.nodes[bl_dir]["trashed"])

    def test_s3_dry_run_apply_conflict_and_db_update(self):
        old_ok = "bottom_left/0_0/2026-12-01/bl_0_0_20261201_010000.jpg"
        new_ok = "2026-12-01/bottom_left/bl_0_0_20261201_010000.jpg"
        old_conflict = "top_middle/4000_4000/2026-12-01/tm_4000_4000_20261201_020000.jpg"
        new_conflict = "2026-12-01/top_middle/tm_4000_4000_20261201_020000.jpg"

        fake_s3 = _FakeS3Client(
            {
                old_ok: ('"etag1"', 100),
                old_conflict: ('"etag_src"', 200),
                new_conflict: ('"etag_other"', 200),
            }
        )

        with tempfile.TemporaryDirectory() as d:
            db_path = Path(d) / "storage_state.sqlite3"
            with mock.patch.object(storage_manager, "DB", db_path):
                with storage_manager.connect() as db:
                    db.execute(
                        "INSERT INTO jobs(name,provider,destination,verified,remote) VALUES(?,?,?,?,?)",
                        ("bl_0_0_20261201_010000.jpg", "aws", "test-bucket", 1.0, old_ok),
                    )

            with (
                mock.patch.object(cloud_storage, "BUCKET", "test-bucket"),
                mock.patch.object(cloud_storage, "get_client", return_value=fake_s3),
            ):
                dry = mig.migrate_s3(apply=False, db_path=db_path)
                self.assertEqual(dry["scanned"], 2)
                self.assertEqual(dry["moved"], 1)
                self.assertEqual(dry["conflicts"], 1)
                self.assertIn(old_ok, fake_s3.objects)
                self.assertNotIn(new_ok, fake_s3.objects)

                applied = mig.migrate_s3(apply=True, db_path=db_path)
                self.assertEqual(applied["moved"], 1)
                self.assertEqual(applied["deleted_old"], 1)
                self.assertEqual(applied["conflicts"], 1)
                self.assertNotIn(old_ok, fake_s3.objects)
                self.assertEqual(fake_s3.objects[new_ok], ('"etag1"', 100))
                # Conflict must keep both untouched
                self.assertEqual(fake_s3.objects[old_conflict], ('"etag_src"', 200))
                self.assertEqual(fake_s3.objects[new_conflict], ('"etag_other"', 200))

            with sqlite3.connect(str(db_path)) as db:
                remote = db.execute(
                    "SELECT remote FROM jobs WHERE name=? AND provider='aws'",
                    ("bl_0_0_20261201_010000.jpg",),
                ).fetchone()[0]
                self.assertEqual(remote, new_ok)


if __name__ == "__main__":
    unittest.main()
