import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
import cv2
import numpy as np
from flask import Flask

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from routes.manual_capture_routes import create_manual_capture_blueprint
from services import manual_archive as archive
from access_control import required_access, Access


class Calendar(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        app = Flask(__name__)
        app.secret_key = "testing"
        app.register_blueprint(create_manual_capture_blueprint(self.root))
        self.c = app.test_client()
        self.names = [f"manual_20261201_104500_{i:03}.jpg" for i in range(125)]
        for n in self.names + ["manual_20261202_235959_001.jpg"]:
            (self.root / n).write_bytes(b"test")

    def login(self):
        with self.c.session_transaction() as session:
            session.update(authed=True, sid="test")

    def test_outside_well_and_retry(self):
        import json
        from unittest.mock import Mock
        from services import drive_backup as drive
        nav = Mock()
        nav.get_public_state.return_value = dict(
            current_position=dict(x=1800,y=0,z=193), in_motion=False, position_uncertain=False,
            geometry=dict(well_radius_steps=1700), bookmarks=dict(bottom_left=[0,0],bottom_middle=[4000,0]))
        app = Flask(__name__)
        app.secret_key = "test"
        app.register_blueprint(create_manual_capture_blueprint(self.root,
            frame_provider=lambda: np.zeros((8,8,3),np.uint8), navigator_provider=lambda:nav))
        self.c = app.test_client()
        self.login()
        self.assertIs(required_access("manual_capture.retry_backup","POST"),Access.CONTROL)
        with patch("services.storage_manager.connect") as db, patch.object(drive,"DRIVE_FOLDER_ID","lab"):
            db.return_value.__enter__.return_value.execute.return_value.fetchone.side_effect = [
                ("drive",),(0,),("drive",),(0,),("both",),(0,),("aws",),(0,)]
            row=self.c.post("/manual_capture",json={}).json["capture"]
            self.assertIn("/manual",row["backup"])
            self.assertIsNone(row.get("well"))
            self.assertTrue(row["name"].endswith("_x1800_y0_z193.jpg"))
            nav.get_public_state.return_value["current_position"]["x"] = 0
            inside=self.c.post("/manual_capture",json={}).json["capture"]
            self.assertIsNone(inside.get("well"))
            self.assertTrue(inside["name"].endswith("_x0_y0_z193.jpg"))
            self.assertIn("/manual",inside["backup"])
            pending=self.root/".drive_pending"
            self.assertEqual(json.loads((pending/(row["name"]+".json")).read_text()),{"destination":"lab"})
            names=self.names[:4]
            api="/manual_captures/backup"
            self.assertEqual(self.c.post(api,json={"names":["../bad"]}).status_code,400)
            self.assertEqual(self.c.post(api,json={"names":names}).json["queued"],4)
            self.assertEqual(self.c.post(api,json={"names":names}).status_code,409)
            # A queued job from a previous deployment must also use the flat folder.
            (pending/(names[0]+".json")).write_text(json.dumps(dict(destination="lab",well="top_right")))
            with patch.object(drive,"validate_destination"), patch.object(drive,"ensure_folder",side_effect=lambda p,n:p+"/"+n), patch.object(drive,"upload_one",return_value="id") as upload:
                archive.drain(self.root)
                self.assertEqual(upload.call_count,6)
                for call in upload.call_args_list:
                    path,folder,_=call.args
                    self.assertEqual(folder,"lab/"+archive.day_of(path.name)+"/manual")
                    self.assertTrue(path.is_file())
                self.assertEqual(len(list(pending.iterdir())),0)
                self.assertEqual(len(list((self.root/".drive_verified").iterdir())),6)
                archive.drain(self.root)
                self.assertEqual(upload.call_count,6)

    def test_history(self):
        self.assertEqual(len(self.c.get("/manual_captures").json["captures"]),24)
        results = self.c.get("/manual_captures?date=2026-12-01").json["captures"]
        self.assertEqual([i["name"] for i in results],self.names[::-1])
        self.assertEqual(self.c.get("/manual_captures?date=latest").json["date"],"2026-12-02")
        self.assertEqual(self.c.get("/manual_captures?date=2026-12-03").json["captures"],[])
        self.assertEqual(self.c.get("/manual_captures?date=2026-02-30").status_code,400)

    def test_drive(self):
        url="/manual_captures?date=2026-12-01&drive=1"
        self.assertEqual(self.c.get(url).status_code,401)
        self.login()
        name="manual_20261201_225500_010.jpg"
        with patch.object(archive,"remote",return_value={name:{"size":"200"},self.names[0]:{"size":"4"}}):
            rows=self.c.get(url).json["captures"]
            self.assertEqual(len(rows),126)
            self.assertEqual(rows[0]["source"],"Drive")
            self.assertEqual(rows[-1]["source"],"Local")
            jpeg=cv2.imencode(".jpg",np.zeros((8,8,3),np.uint8))[1].tobytes()
            with patch.object(archive,"fetch",return_value=jpeg):
                with self.c.get(rows[0]["thumb_url"]) as r:
                    self.assertEqual(r.status_code,200)
                    self.assertEqual(cv2.imdecode(np.frombuffer(r.data,np.uint8),1).shape[1],320)
                with self.c.get(rows[0]["url"]+"&download=1") as r:
                    self.assertEqual(r.data,jpeg)
        with patch.object(archive,"remote",side_effect=RuntimeError("offline")):
            with self.assertLogs(level="ERROR"):
                data=self.c.get(url).json
            self.assertTrue(data["warning"])
            self.assertEqual(len(data["captures"]),125)

    def test_zip(self):
        self.assertIs(required_access("manual_capture.manual_zip","POST"),Access.LOGIN)
        url="/manual_captures/zip"
        self.assertEqual(self.c.post(url,json={"names":self.names}).status_code,401)
        self.login()
        self.assertEqual(self.c.post(url,json={"names":["../secret"]}).status_code,400)
        with self.c.post(url,json={"names":self.names}) as r:
            with zipfile.ZipFile(io.BytesIO(r.data)) as z:
                self.assertEqual(z.namelist(),self.names)
                self.assertIsNone(z.testzip())

    def test_urgent_drain_cache_and_backoff(self):
        import json
        from services import drive_backup as drive
        pending = self.root / ".drive_pending"
        pending.mkdir(exist_ok=True)
        (pending / (self.names[0] + ".json")).write_text(json.dumps(dict(destination="lab")))
        archive._retry_state.clear()
        self.addCleanup(archive._retry_state.clear)
        self.assertTrue(archive.has_pending(self.root))
        folder_cache, validated_cache = {}, {}
        with patch.object(drive, "DRIVE_FOLDER_ID", "lab"), \
             patch.object(drive, "validate_destination") as validate, \
             patch.object(drive, "ensure_folder", side_effect=lambda p, n: p + "/" + n) as ensure:
            with patch.object(drive, "upload_one", side_effect=RuntimeError("offline")):
                self.assertEqual(archive.drain(self.root, limit=1, folder_cache=folder_cache, validated_cache=validated_cache), 0)
            # Failed job enters backoff so has_pending is False immediately after failure
            self.assertFalse(archive.has_pending(self.root))
            archive._retry_state.clear()
            (pending / (self.names[1] + ".json")).write_text(json.dumps(dict(destination="lab")))
            self.assertTrue(archive.has_pending(self.root))
            with patch.object(drive, "upload_one", return_value="id"):
                self.assertEqual(archive.drain(self.root, limit=1, folder_cache=folder_cache, validated_cache=validated_cache), 1)
                self.assertTrue(archive.has_pending(self.root))
                self.assertEqual(archive.drain(self.root, limit=1, folder_cache=folder_cache, validated_cache=validated_cache), 1)
            self.assertEqual(validate.call_count, 2)  # once on failed attempt (cleared), once on first success (reused on 2nd)
            self.assertEqual(ensure.call_count, 4)    # 2 calls on failed attempt, 2 calls on first success, 0 on second
            self.assertFalse(archive.has_pending(self.root))

if __name__ == "__main__":
    unittest.main()
