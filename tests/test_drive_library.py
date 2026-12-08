import io
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"dev/fakes"), str(ROOT)]
from flask import Flask
from flask_socketio import SocketIO
from PIL import Image
from access_control import register_access_control
from routes import register_routes, drive_library as lib


class DriveGallery(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder=str(ROOT/"templates"))
        self.app.config.update(SECRET_KEY="test", TESTING=True)
        register_access_control(self.app, SocketIO(self.app, async_mode="threading"),
                                password="test", start_reaper=False)
        register_routes(self.app)
        self.client = self.app.test_client()
        self.rows = []
        for day in ("2026-12-01","2026-12-03"):
            self.folder(day,day,lib.drive.DRIVE_FOLDER_ID)
            self.folder(day+"w","top_middle",day)
            self.folder(day+"m","manual",day+"w")
            self.file(day+"a","tm_12_10_20261203_113001.jpg",day+"w")
            self.file(day+"b","manual_20261203_123400_001.jpg",day+"m")
        self.folder("legacy","manual","2026-12-01")
        self.file("legacy-photo","other.jpg","legacy")
        self.file("private","private.jpg","somewhere-else")
        lib.dates.cache_clear()
        lib._day.cache_clear()
        lib._thumb.cache_clear()
        buf=io.BytesIO()
        Image.new("RGB",(500,500)).save(buf,"JPEG")
        for name,func in [("_list",self.listing),("_read",lambda key:buf.getvalue())]:
            mock=patch.object(lib,name,side_effect=func)
            mock.start()
            self.addCleanup(mock.stop)
        self.addCleanup(lib._day.cache_clear)
        self.addCleanup(lib.dates.cache_clear)
        self.addCleanup(lib._thumb.cache_clear)

    def folder(self,key,name,parent):
        self.rows.append(dict(id=key,name=name,parents=[parent],mimeType=lib.drive.FOLDER_MIME,
                              owners=[dict(emailAddress=lib.drive.DRIVE_EXPECTED_EMAIL)]))

    def file(self,key,name,parent):
        self.rows.append(dict(id=key,name=name,parents=[parent],mimeType="image/jpeg",
                              size=1200,createdTime="2026-12-01T19:00:00Z"))

    def listing(self,parents,condition):
        return [r for r in self.rows if r["parents"][0] in parents and r["mimeType"] in condition]

    def login(self):
        with self.client.session_transaction() as s:
            s.update(authed=True,sid="session")

    def test_scope(self):
        self.assertEqual(self.client.get("/drive-library/dates").status_code,401)
        self.assertEqual(self.client.get("/drive-library/image/2026-12-01/private").status_code,401)
        self.login()
        self.assertEqual(self.client.get("/drive-library/image/2026-12-01/private").status_code,404)
        self.assertIn(b'data-tab="library"',self.client.get("/").data)

    def test_days(self):
        self.login()
        self.assertEqual(self.client.get("/drive-library/dates").json["days"],["2026-12-03","2026-12-01"])
        rows=self.client.get("/drive-library/day/2026-12-01").json
        self.assertEqual(len(rows),3)
        self.assertEqual({p["kind"] for p in rows},{"auto","manual"})
        self.assertEqual(sum(p["well"]=="top_middle" for p in rows),2)
        self.assertEqual(self.client.get("/drive-library/day/2026-12-02").json,[])
        with self.client.get("/drive-library/image/2026-12-01/legacy-photo?thumb=1") as r:
            self.assertEqual(Image.open(io.BytesIO(r.data)).width,288)

    def test_zip(self):
        self.login()
        pairs=[["2026-12-01","2026-12-01a"],["2026-12-03","2026-12-03b"]]
        with self.client.post("/drive-library/zip",json=pairs,headers={"Origin":"http://localhost"}) as r:
            self.assertEqual(r.status_code,200)
            with zipfile.ZipFile(io.BytesIO(r.data)) as z:
                self.assertEqual(len(z.namelist()),2)
                self.assertIsNone(z.testzip())

    def test_selective_refresh_preserves_other_days_and_uses_local_shortcut(self):
        import tempfile
        self.login()
        self.client.get("/drive-library/day/2026-12-01")
        self.client.get("/drive-library/day/2026-12-03")
        with patch.object(lib, "_load_day_from_drive", wraps=lib._load_day_from_drive) as loader:
            self.client.get("/drive-library/dates?refresh=1&day=2026-12-03")
            self.client.get("/drive-library/day/2026-12-01")
            self.assertEqual(loader.call_count, 0)
            self.client.get("/drive-library/day/2026-12-03")
            self.assertEqual(loader.call_count, 1)
            self.client.get("/drive-library/dates?refresh=1&all=1")
            self.client.get("/drive-library/day/2026-12-01")
            self.assertEqual(loader.call_count, 2)

        with tempfile.TemporaryDirectory() as tmp:
            manual_dir = Path(tmp) / "manual"
            manual_dir.mkdir()
            buf = io.BytesIO()
            Image.new("RGB", (400, 400)).save(buf, "JPEG")
            raw = buf.getvalue()
            local_file = manual_dir / "manual_20261203_123400_001.jpg"
            local_file.write_bytes(raw)
            for row in self.rows:
                if row["id"] == "2026-12-03b":
                    row["size"] = len(raw)
            lib._day.cache_clear()
            with patch.object(lib, "IMAGE_DIR", Path(tmp)), \
                 patch.object(lib, "_read", side_effect=AssertionError("should not read Drive")):
                r = self.client.get("/drive-library/image/2026-12-03/2026-12-03b?thumb=1")
                self.assertEqual(r.status_code, 200)
                self.assertEqual(Image.open(io.BytesIO(r.data)).width, 288)
                full = self.client.get("/drive-library/image/2026-12-03/2026-12-03b")
                self.assertEqual(full.status_code, 200)
                self.assertEqual(full.data, raw)
