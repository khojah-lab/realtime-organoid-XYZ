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

if __name__ == "__main__":
    unittest.main()
