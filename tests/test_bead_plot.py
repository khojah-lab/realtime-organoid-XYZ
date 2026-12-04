import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from flask import Flask

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO_DIR / "dev" / "fakes"), str(REPO_DIR)]

from config import LA_TZ
from routes.bead_plot_routes import bead_plot_bp
from services import bead_plot, storage_manager as storage


class BeadPlotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.orig_db = storage.DB
        self.orig_roots = dict(storage.ROOTS)
        self.orig_base = bead_plot.BASE_DIR

        storage.DB = self.root / "storage_state.sqlite3"
        storage.ROOTS = {
            "original": self.root / "images",
            "aws": self.root / "aws_spool",
            "drive": self.root / "drive_spool_v2",
        }
        bead_plot.BASE_DIR = self.root

        # Create a small synthetic tile JPEG
        img = np.full((256, 256, 3), 200, dtype=np.uint8)
        cv2.circle(img, (128, 128), 30, (20, 40, 220), -1)
        ok, buf = cv2.imencode(".jpg", img)
        assert ok
        self.jpeg = buf.tobytes()

        # Seed a completed scan with 2 tiles in bottom_left (bl)
        taken = LA_TZ.localize(datetime.datetime(2026, 12, 2, 14, 0, 0))
        with storage.connect() as db:
            db.execute("UPDATE settings SET mode='aws' WHERE id=1")
            db.execute(
                "INSERT INTO scans VALUES(?,?,?,?)",
                ("scan1", "aws", taken.timestamp(), taken.timestamp() + 10),
            )
        storage.capture("scan1", "bl_0_0_20261202_140000.jpg", taken, self.jpeg)
        storage.capture("scan1", "bl_300_0_20261202_140005.jpg", taken, self.jpeg)

    def tearDown(self):
        storage.DB = self.orig_db
        storage.ROOTS = self.orig_roots
        bead_plot.BASE_DIR = self.orig_base
        self.tmp.cleanup()

    def test_list_scan_dates_and_well_files(self):
        self.assertEqual(bead_plot.list_scan_dates(), ["2026-12-02"])
        files = bead_plot.well_files(datetime.date(2026, 12, 2), "scan1", "bl")
        self.assertIsNotNone(files)
        self.assertEqual(len(files), 2)
        self.assertIsNone(bead_plot.well_files(datetime.date(2026, 12, 2), "scan1", "tr"))

    def test_measure_well_batches_cache_and_routes_work(self):
        app = Flask(__name__)
        app.register_blueprint(bead_plot_bp)
        client = app.test_client()

        with patch.object(bead_plot, "_TILE_YIELD_SEC", 0.0):
            r_dates = client.get("/api/bead-plot/dates")
            self.assertEqual(r_dates.status_code, 200)
            self.assertEqual(r_dates.get_json(), ["2026-12-02"])

            r_day = client.get("/api/bead-plot/day/2026-12-02")
            self.assertEqual(r_day.status_code, 200)
            self.assertEqual(len(r_day.get_json()), 1)

            r_well = client.get("/api/bead-plot/day/2026-12-02?scan=scan1&well=bl")
            self.assertEqual(r_well.status_code, 200)
            body = r_well.get_json()
            self.assertEqual(body["analyzed"], 2)
            self.assertEqual(body["total"], 2)

            # Second call hits SQLite cache without invoking bead_diameters again
            with patch.object(bead_plot, "bead_diameters", side_effect=AssertionError("Should hit cache")):
                r_cached = client.get("/api/bead-plot/day/2026-12-02?scan=scan1&well=bl")
                self.assertEqual(r_cached.status_code, 200)
                self.assertEqual(r_cached.get_json()["analyzed"], 2)


if __name__ == "__main__":
    unittest.main()
