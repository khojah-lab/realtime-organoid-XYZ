"""
tests/test_explorer.py
────────────────────────────────────────────────────────────────
Tests for the Longitudinal Image Explorer indexing service,
circular scan geometry (535 captured / 71 clipped), Tier 1 & Tier 2
mosaic generation, activity scoring, and Flask API routes.
"""

from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from flask import Flask

from routes.explorer_routes import explorer_bp
from services.explorer_index import (
    ATLAS_TILE_PX,
    build_plate_geometry,
    reset_explorer_index,
)


def _write_tile(path: Path, color_bgr: tuple[int, int, int], circle_r: int = 0) -> None:
    img = np.full((128, 128, 3), color_bgr, dtype=np.uint8)
    if circle_r > 0:
        cv2.circle(img, (64, 64), circle_r, (30, 30, 30), -1)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 85])


class ExplorerTests(unittest.TestCase):
    def test_plate_geometry_matches_535_captured_and_71_clipped(self):
        geom = build_plate_geometry()
        self.assertEqual(geom["grid_rows"], 11)
        self.assertEqual(geom["grid_cols"], 11)
        self.assertEqual(geom["total_captured"], 535)
        self.assertEqual(geom["total_clipped"], 71)
        self.assertEqual(geom["wells"]["top_middle"]["captured_count"], 101)
        self.assertEqual(geom["wells"]["top_middle"]["clipped_count"], 0)
        self.assertEqual(geom["wells"]["bottom_left"]["captured_count"], 73)
        self.assertEqual(geom["wells"]["bottom_left"]["clipped_count"], 28)

    def test_explorer_index_and_routes_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            img_dir = tmp_path / "images"
            cache_dir = tmp_path / "cache"
            img_dir.mkdir()

            # Create 2 longitudinal timepoints 1 hour apart, including negative coordinates
            t0 = datetime.datetime(2026, 12, 1, 10, 0, 0)
            t1 = datetime.datetime(2026, 12, 1, 11, 0, 0)

            # Static tile in bottom_left at negative coordinate (-600, -1200)
            _write_tile(img_dir / f"bl_-600_-1200_{t0:%Y%m%d_%H%M%S}.jpg", (200, 200, 200), circle_r=0)
            _write_tile(img_dir / f"bl_-600_-1200_{t1:%Y%m%d_%H%M%S}.jpg", (200, 200, 200), circle_r=0)

            # Growing organoid tile in top_middle at (4000, 4000)
            _write_tile(img_dir / f"tm_4000_4000_{t0:%Y%m%d_%H%M%S}.jpg", (210, 210, 210), circle_r=8)
            _write_tile(img_dir / f"tm_4000_4000_{t1:%Y%m%d_%H%M%S}.jpg", (210, 210, 210), circle_r=44)

            idx = reset_explorer_index(image_dir=img_dir, cache_dir=cache_dir)
            manifest = idx.build(force=True)

            self.assertEqual(manifest["scan_count"], 2)
            self.assertEqual(manifest["total_images"], 4)
            self.assertEqual(manifest["scans"][0]["elapsed_hours"], 0.0)
            self.assertEqual(manifest["scans"][1]["elapsed_hours"], 1.0)

            # Growing organoid coordinate must outrank the static coordinate
            tm_score = manifest["activity_scores"]["top_middle|4000,4000"]
            bl_score = manifest["activity_scores"]["bottom_left|-600,-1200"]
            self.assertGreater(tm_score, bl_score)
            self.assertEqual(manifest["top_active"][0]["well"], "top_middle")

            # Verify Tier 1 & Tier 2 mosaic files exist and have expected atlas dimensions
            scan0 = manifest["scans"][0]["scan_id"]
            plate_img = cv2.imread(str(idx.plate_mosaic_path(scan0)))
            well_img = cv2.imread(str(idx.well_mosaic_path(scan0, "top_middle")))
            self.assertIsNotNone(plate_img)
            self.assertIsNotNone(well_img)
            self.assertEqual(well_img.shape[:2], (11 * ATLAS_TILE_PX, 11 * ATLAS_TILE_PX))

            # Exercise Flask routes
            app = Flask(
                __name__,
                template_folder=str(Path(__file__).resolve().parent.parent / "templates"),
                static_folder=str(Path(__file__).resolve().parent.parent / "static"),
            )
            app.register_blueprint(explorer_bp)
            client = app.test_client()

            r_page = client.get("/explorer")
            self.assertEqual(r_page.status_code, 200)
            self.assertIn(b"Longitudinal Explorer", r_page.data)

            r_man = client.get("/api/explorer/manifest")
            self.assertEqual(r_man.status_code, 200)
            self.assertEqual(r_man.get_json()["scan_count"], 2)

            r_plate = client.get(f"/api/explorer/plate/{scan0}")
            self.assertEqual(r_plate.status_code, 200)
            self.assertIn("immutable", r_plate.headers.get("Cache-Control", ""))

            r_well = client.get(f"/api/explorer/well/{scan0}/top_middle")
            self.assertEqual(r_well.status_code, 200)
            self.assertIn("immutable", r_well.headers.get("Cache-Control", ""))

            # Negative coordinate tile route must succeed
            r_neg_tile = client.get(f"/api/explorer/tile/{scan0}/bottom_left/-600/-1200")
            self.assertEqual(r_neg_tile.status_code, 200)
            self.assertIn("immutable", r_neg_tile.headers.get("Cache-Control", ""))

            # Invalid well / missing tile return clean 400 / 404
            self.assertEqual(client.get(f"/api/explorer/well/{scan0}/not_a_well").status_code, 400)
            self.assertEqual(client.get(f"/api/explorer/tile/{scan0}/top_middle/99999/99999").status_code, 404)

            # Rebuild endpoint
            r_reb = client.post("/api/explorer/rebuild", json={"force": False})
            self.assertEqual(r_reb.status_code, 200)
            self.assertEqual(r_reb.get_json()["status"], "ok")


if __name__ == "__main__":
    unittest.main()
