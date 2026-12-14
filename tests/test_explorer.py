"""
tests/test_explorer.py
────────────────────────────────────────────────────────────────
Tests for the Longitudinal Image Explorer indexing service,
circular scan geometry (493 captured / 113 clipped), Tier 1 & Tier 2
mosaic generation, activity scoring, and Flask API routes.
"""

from __future__ import annotations

import datetime
from functools import partial
from unittest.mock import patch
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
    def test_plate_geometry_matches_493_captured_and_113_clipped(self):
        geom = build_plate_geometry(legacy=True)
        self.assertEqual(geom["grid_rows"], 11)
        self.assertEqual(geom["grid_cols"], 11)
        self.assertEqual(geom["total_captured"], 493)
        self.assertEqual(geom["total_clipped"], 113)
        self.assertEqual(geom["wells"]["top_middle"]["captured_count"], 101)
        self.assertEqual(geom["wells"]["top_middle"]["clipped_count"], 0)
        self.assertEqual(geom["wells"]["bottom_left"]["captured_count"], 53)
        self.assertEqual(geom["wells"]["bottom_left"]["clipped_count"], 48)

    def test_historical_plate_and_new_br_use_their_capture_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            images = root / "images"
            images.mkdir()
            idx = reset_explorer_index(image_dir=images, cache_dir=root / "cache")
            old = build_plate_geometry(legacy=True)
            for well in old["wells"].values():
                x, y = well["center"]
                _write_tile(images / f"{well['short_id']}_{x}_{y}_20261202_233300.jpg", (55, 100, 175))
            _write_tile(images / "br_9000_2732_20261212_100000.jpg", (60, 150, 200))
            _write_tile(images / "br_9050_1118_20261212_120000.jpg", (60, 150, 200))
            _write_tile(images / "tl_850_5080_20261212_120001.jpg", (60, 150, 200))
            _write_tile(images / "tl_1175_6700_20261212_150000.jpg", (60, 150, 200))
            _write_tile(images / "tl_1435_6680_20261212_180000.jpg", (60, 150, 200))
            _write_tile(images / "tl_1501_6674_20261212_210000.jpg", (60, 150, 200))
            _write_tile(images / "tl_1425_6664_20261212_230000.jpg", (60, 150, 200))
            _write_tile(images / "tl_940_6554_20261213_230000.jpg", (60, 150, 200))
            _write_tile(images / "tl_940_6573_20261214_010000.jpg", (60, 150, 200))
            _write_tile(images / "tl_966_6537_20261214_020000.jpg", (60, 150, 200))
            _write_tile(images / "bm_5215_1159_20261214_030000.jpg", (60, 150, 200))
            _write_tile(images / "br_9258_1132_20261214_040000.jpg", (60, 150, 200))
            _write_tile(images / "br_9258_2780_20261214_050000.jpg", (60, 150, 200))
            _write_tile(images / "tr_9122_6680_20261214_060000.jpg", (60, 150, 200))
            _write_tile(images / "tr_9122_6658_20261214_070000.jpg", (60, 150, 200))
            _write_tile(images / "tm_5079_5061_20261214_080000.jpg", (60, 150, 200))
            _write_tile(images / "tm_5119_5051_20261214_090000.jpg", (60, 150, 200))
            _write_tile(images / "tm_5150_5049_20261214_100000.jpg", (60, 150, 200))
            _write_tile(images / "tm_4979_5049_20261214_110000.jpg", (60, 150, 200))
            _write_tile(images / "tl_1036_5089_20261214_120000.jpg", (60, 150, 200))
            _write_tile(images / "tl_980_5099_20261214_130000.jpg", (60, 150, 200))
            _write_tile(images / "tr_7439_5089_20261214_140000.jpg", (60, 150, 200))
            _write_tile(images / "tm_6789_5107_20261214_150000.jpg", (60, 150, 200))
            data = idx.build()
            self.assertEqual([s["layout"] for s in data["scans"]],
                             ["legacy", "previous_home", "lower_survey", "first_upper_survey",
                              "first_visible_survey", "edge_survey_3", "edge_survey_4", "edge_survey_5",
                              "edge_survey_6", "edge_survey_7", "edge_survey_8", "edge_survey_9", "edge_survey_10",
                              "edge_survey_11", "edge_survey_12", "edge_survey_13",
                              "edge_survey_14", "edge_survey_15", "edge_survey_16",
                              "edge_survey_17", "edge_survey_18", "edge_survey_19", "current"])
            for scan in data["scans"]:
                geometry = data["geometries"][scan["layout"]]
                for well, coords in scan["available"].items():
                    if not coords:
                        continue
                    atlas = cv2.imread(str(idx.mosaic(scan["scan_id"], well)))
                    cell = next(c for c in geometry["wells"][well]["cells"] if c["coord_key"] == coords[0])
                    pixel = atlas[cell["gr"] * ATLAS_TILE_PX + 64, cell["gc"] * ATLAS_TILE_PX + 64]
                    expected = (55, 100, 175) if scan["layout"] == "legacy" else (60, 150, 200)
                    self.assertLess(np.max(np.abs(pixel.astype(int) - expected)), 6)

    def test_drive_only_br_visible_with_custom_local_directory(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            token = root / "mock-token"
            token.touch()
            name = "br_9000_2732_20261212_102000.jpg"
            listing = {"br1": dict(id="br1", name=name, size=500, version="1", kind="auto")}
            with (patch.dict(os.environ, XYZ_EXPLORER_DIR=str(root / "empty")),
                  patch("services.explorer_index.DRIVE_TOKEN_FILE", token),
                  patch("routes.drive_library.dates", return_value=["2026-12-12"]),
                  patch("routes.drive_library.images", return_value=listing)):
                idx = reset_explorer_index()
                data = idx.build()
            self.assertEqual(data["scans"][0]["well_counts"]["bottom_right"], 1)
            self.assertTrue(data["scans"][0]["archived"])

    def test_archive_only_and_mixed_scans(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            images = root / "images"
            images.mkdir()
            idx = reset_explorer_index(image_dir=images, cache_dir=root / "cache")
            idx.include_archive = True
            name = "bl_0_-1200_20261203_010000.jpg"
            tile = root / name
            _write_tile(tile, (45, 120, 210))
            payload = tile.read_bytes()
            listing = {"id1": dict(id="id1", name=name, size=len(payload), version="1", kind="auto")}
            app = Flask(__name__)
            app.register_blueprint(explorer_bp)
            get = partial(app.test_client().get, buffered=True)
            with patch("routes.drive_library.dates", return_value=["2026-12-03"]), \
                 patch("routes.drive_library.images", return_value=listing), \
                 patch("routes.drive_library._read", return_value=payload) as read:
                data = get("/api/explorer/manifest").get_json()
                self.assertEqual(data["total_images"], 1)
                scan = data["scans"][0]
                sid = scan["scan_id"]
                self.assertTrue(scan["archived"])
                read.assert_not_called()
                url = f"/api/explorer/well/{sid}/bottom_left"
                atlas = cv2.imdecode(np.frombuffer(get(url).data, np.uint8), cv2.IMREAD_COLOR)
                cells = data["geometry"]["wells"]["bottom_left"]["cells"]
                cell = next(c for c in cells if c["coord_key"] == "0,-1200")
                pixel = atlas[cell["gr"] * ATLAS_TILE_PX + 64, cell["gc"] * ATLAS_TILE_PX + 64]
                self.assertLess(np.max(np.abs(pixel.astype(int) - (45, 120, 210))), 5)
                self.assertEqual(get(url).status_code, 200)
                read.assert_called_once_with("id1")
                self.assertEqual(get(f"/api/explorer/plate/{sid}").status_code, 200)
                self.assertEqual(get(f"/api/explorer/tile/{sid}/bottom_left/0/-1200").data, payload)
                self.assertEqual(get("/api/explorer/download?scope=plate").data, payload)
                _write_tile(images / "tm_4000_4000_20261203_010030.jpg", (130, 130, 130))
                self.assertEqual(get("/api/explorer/manifest").get_json()["total_images"], 2)
                (images / name).write_bytes(payload)
                data = get("/api/explorer/manifest").get_json()
                self.assertEqual(data["total_images"], 2)
                self.assertFalse(data["scans"][0]["archived"])

    def test_manifest_discovers_captures_after_empty_and_partial_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            images = root / "images"
            images.mkdir()
            idx = reset_explorer_index(image_dir=images, cache_dir=root / "cache")
            app = Flask(__name__)
            app.register_blueprint(explorer_bp)
            client = app.test_client()
            def manifest():
                return client.get("/api/explorer/manifest").get_json()

            self.assertEqual(manifest()["scan_count"], 0)
            _write_tile(images / "bl_0_-1200_20261201_100000.jpg", (100, 100, 100))
            first = manifest()["scans"][0]
            mosaic = idx.well_mosaic_path(first["scan_id"], "top_middle")
            before = mosaic.read_bytes()
            _write_tile(images / "tm_4000_4000_20261201_100030.jpg", (210, 210, 210))
            second = manifest()["scans"][0]
            self.assertEqual(second["tile_count"], 2)
            self.assertNotEqual(first["revision"], second["revision"])
            self.assertNotEqual(before, mosaic.read_bytes())

    def test_explorer_index_and_routes_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            img_dir = tmp_path / "images"
            cache_dir = tmp_path / "cache"
            img_dir.mkdir()

            # Create 2 longitudinal timepoints 1 hour apart, including negative coordinates
            t0 = datetime.datetime(2026, 12, 1, 10, 0, 0)
            t1 = datetime.datetime(2026, 12, 1, 11, 0, 0)

            # Static tile in bottom_left at negative coordinate (0, -1200)
            _write_tile(img_dir / f"bl_0_-1200_{t0:%Y%m%d_%H%M%S}.jpg", (200, 200, 200), circle_r=0)
            _write_tile(img_dir / f"bl_0_-1200_{t1:%Y%m%d_%H%M%S}.jpg", (200, 200, 200), circle_r=0)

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
            bl_score = manifest["activity_scores"]["bottom_left|0,-1200"]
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
            get = partial(client.get, buffered=True)

            r_page = get("/explorer")
            self.assertEqual(r_page.status_code, 200)
            self.assertIn(b"Longitudinal Explorer", r_page.data)

            r_man = get("/api/explorer/manifest")
            self.assertEqual(r_man.status_code, 200)
            self.assertEqual(r_man.get_json()["scan_count"], 2)

            r_plate = get(f"/api/explorer/plate/{scan0}")
            self.assertEqual(r_plate.status_code, 200)
            self.assertIn("immutable", r_plate.headers.get("Cache-Control", ""))

            r_well = get(f"/api/explorer/well/{scan0}/top_middle")
            self.assertEqual(r_well.status_code, 200)
            self.assertIn("immutable", r_well.headers.get("Cache-Control", ""))

            # Negative coordinate tile route must succeed
            r_neg_tile = get(f"/api/explorer/tile/{scan0}/bottom_left/0/-1200")
            self.assertEqual(r_neg_tile.status_code, 200)
            self.assertIn("immutable", r_neg_tile.headers.get("Cache-Control", ""))

            # Invalid well / missing tile return clean 400 / 404
            self.assertEqual(get(f"/api/explorer/well/{scan0}/not_a_well").status_code, 400)
            self.assertEqual(get(f"/api/explorer/tile/{scan0}/top_middle/99999/99999").status_code, 404)

            # Rebuild endpoint
            r_reb = client.post("/api/explorer/rebuild", json={"force": False})
            self.assertEqual(r_reb.status_code, 200)
            self.assertEqual(r_reb.get_json()["status"], "ok")

            # Download raw tiles across all 6 wells (4 tiles -> ZIP)
            import io, zipfile
            r_dl_plate = get("/api/explorer/download?scope=plate&format=tiles")
            self.assertEqual(r_dl_plate.status_code, 200)
            self.assertEqual(r_dl_plate.mimetype, "application/zip")
            with zipfile.ZipFile(io.BytesIO(r_dl_plate.data)) as zf:
                self.assertEqual(len(zf.namelist()), 4)

            # Download 1-well raw tiles filtered to hour 10:00 only (1 tile -> direct JPEG)
            r_dl_well_1h = get(
                "/api/explorer/download?scope=well&well=top_middle&format=tiles"
                "&from=2026-12-01T10:00&to=2026-12-01T10:30"
            )
            self.assertEqual(r_dl_well_1h.status_code, 200)
            self.assertEqual(r_dl_well_1h.mimetype, "image/jpeg")

            # Download 1-coord raw tiles across both hours (2 tiles -> ZIP)
            r_dl_coord = get(
                "/api/explorer/download?scope=coord&well=bottom_left&x=-300&y=-1200&format=tiles"
            )
            self.assertEqual(r_dl_coord.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(r_dl_coord.data)) as zf:
                self.assertEqual(len(zf.namelist()), 2)

            # Export stitched mosaics for plate (2 scans -> ZIP) and well filtered to 1 scan (JPEG)
            r_stitch_plate = get("/api/explorer/download?scope=plate&format=stitched")
            self.assertEqual(r_stitch_plate.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(r_stitch_plate.data)) as zf:
                self.assertEqual(len(zf.namelist()), 2)

            r_stitch_well = get(
                "/api/explorer/download?scope=well&well=top_middle&format=stitched"
                "&from=2026-12-01T11:00&to=2026-12-01T11:30"
            )
            self.assertEqual(r_stitch_well.status_code, 200)
            self.assertEqual(r_stitch_well.mimetype, "image/jpeg")

            # Shifted-center fallback: requesting (4050, 4250) finds (4000, 4000) within 1 tile step
            r_dl_shifted = get(
                "/api/explorer/download?scope=coord&well=top_middle&x=4050&y=4250&format=tiles"
            )
            self.assertEqual(r_dl_shifted.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(r_dl_shifted.data)) as zf:
                self.assertEqual(len(zf.namelist()), 2)

            # Empty range -> 404, stitched+coord -> 400
            self.assertEqual(
                get("/api/explorer/download?scope=plate&from=2099-01-01T00:00").status_code,
                404,
            )
            self.assertEqual(
                get("/api/explorer/download?scope=coord&well=top_middle&x=4000&y=4000&format=stitched").status_code,
                400,
            )


if __name__ == "__main__":
    unittest.main()
