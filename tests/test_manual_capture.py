import sys
import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from routes.manual_capture_routes import create_manual_capture_blueprint


class _DummyNav:
    def __init__(self, x=4050, y=0, z=120):
        self.pos = {"x": x, "y": y, "z": z}


def _make_test_frame(seed: int = 0) -> np.ndarray:
    frame = np.zeros((256, 256, 3), dtype=np.uint8)
    frame[:, :, 0] = (seed * 37) % 256
    frame[:, :, 1] = 128
    frame[:, :, 2] = 200
    return frame


class ManualCaptureTests(unittest.TestCase):
    def _create_app(self, tmp_dir: Path, frame_provider, nav=None):
        app = Flask(__name__)
        bp = create_manual_capture_blueprint(
            manual_dir=tmp_dir / "manual",
            frame_provider=frame_provider,
            navigator_provider=lambda: (nav or _DummyNav()),
        )
        app.register_blueprint(bp)
        app.config["TESTING"] = True
        return app

    def test_manual_capture_saves_image_and_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            tmp_path = Path(d)
            app = self._create_app(tmp_path, lambda: _make_test_frame(1), _DummyNav(100, -50, 25))
            client = app.test_client()

            resp = client.post("/manual_capture", json={"label": "  well   A1 focus  "})
            self.assertEqual(resp.status_code, 201)
            capture = resp.get_json()["capture"]

            self.assertTrue(capture["name"].startswith("manual_"))
            self.assertTrue(capture["name"].endswith(".jpg"))
            self.assertEqual(capture["label"], "well A1 focus")
            self.assertEqual(capture["position"], {"x": 100, "y": -50, "z": 25})
            self.assertGreater(capture["bytes"], 0)

            saved_path = tmp_path / "manual" / capture["name"]
            self.assertTrue(saved_path.is_file())
            decoded = cv2.imread(str(saved_path))
            self.assertIsNotNone(decoded)
            self.assertEqual(decoded.shape, (256, 256, 3))

    def test_manual_capture_returns_503_when_camera_unavailable(self):
        with tempfile.TemporaryDirectory() as d:
            app = self._create_app(Path(d), lambda: None)
            client = app.test_client()

            resp = client.post("/manual_capture", json={})
            self.assertEqual(resp.status_code, 503)
            self.assertIn("error", resp.get_json())

    def test_list_manual_captures_newest_first_and_limit(self):
        with tempfile.TemporaryDirectory() as d:
            counter = {"n": 0}

            def next_frame():
                counter["n"] += 1
                return _make_test_frame(counter["n"])

            app = self._create_app(Path(d), next_frame)
            client = app.test_client()

            names = []
            for i in range(3):
                r = client.post("/manual_capture", json={"label": f"shot {i + 1}"})
                self.assertEqual(r.status_code, 201)
                names.append(r.get_json()["capture"]["name"])
                time.sleep(0.01)

            res_all = client.get("/manual_captures")
            self.assertEqual(res_all.status_code, 200)
            listed = [c["name"] for c in res_all.get_json()["captures"]]
            self.assertEqual(listed, list(reversed(names)))

            res_limited = client.get("/manual_captures?limit=2")
            self.assertEqual(res_limited.status_code, 200)
            self.assertEqual(
                [c["name"] for c in res_limited.get_json()["captures"]],
                list(reversed(names))[:2],
            )

    def test_serve_full_thumbnail_download_and_reject_invalid_names(self):
        with tempfile.TemporaryDirectory() as d:
            tmp_path = Path(d)
            app = self._create_app(tmp_path, lambda: _make_test_frame(2))
            client = app.test_client()

            r = client.post("/manual_capture", json={"label": "thumb test"})
            name = r.get_json()["capture"]["name"]

            full = client.get(f"/manual_captures/image/{name}")
            self.assertEqual(full.status_code, 200)
            self.assertEqual(full.mimetype, "image/jpeg")
            self.assertGreater(len(full.data), 0)

            thumb = client.get(f"/manual_captures/image/{name}?thumb=1")
            self.assertEqual(thumb.status_code, 200)
            self.assertEqual(thumb.mimetype, "image/jpeg")
            self.assertTrue((tmp_path / "manual" / ".thumbnails" / name).is_file())

            dl = client.get(f"/manual_captures/image/{name}?download=1")
            self.assertEqual(dl.status_code, 200)
            self.assertIn("attachment", dl.headers.get("Content-Disposition", ""))
            self.assertIn(name, dl.headers.get("Content-Disposition", ""))

            self.assertEqual(client.get("/manual_captures/image/not_a_manual_file.jpg").status_code, 404)
            self.assertEqual(client.get("/manual_captures/image/..%2Fsecret.jpg").status_code, 404)
            self.assertEqual(client.get("/manual_captures/image/manual_20261201_120000_000.jpg").status_code, 404)


if __name__ == "__main__":
    unittest.main()
