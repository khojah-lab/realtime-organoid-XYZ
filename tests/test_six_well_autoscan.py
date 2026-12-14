import json
import math
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import cloud_storage, drive_backup, scanner, stage_navigator, storage_manager
from services.stage_navigator import StageNavigator

FILENAME_RE = re.compile(r"^(bl|bm|br|tl|tm|tr)_-?\d+_-?\d+_\d{8}_\d{6}\.jpg$")


class _NoopSteppers:
    stepper = None
    x_motor = None
    y_motor = None
    kit1 = None


def _fake_frame():
    frame = np.zeros((64, 64, 3), dtype=np.uint8)
    frame[:, :, 1] = 180
    return frame


class SixWellAutoscanTests(unittest.TestCase):
    def setUp(self):
        self._stepper_patch = mock.patch.object(stage_navigator, "stepper_motors", _NoopSteppers())
        self._stepper_patch.start()

    def tearDown(self):
        self._stepper_patch.stop()

    def _make_nav(self, tmp_dir: Path) -> StageNavigator:
        nav = StageNavigator(state_path=tmp_dir / "stage_position.json", step_delay=0.0)
        nav.state.update(needs_home_xy=False, saved_height=0)
        return nav

    def test_legacy_state_cannot_restore_old_origin_or_height(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "stage_position.json"
            path.write_text(json.dumps({
                "bookmarks": {"bottom_left": [0, 0]},
                "soft_limits": {"max_x": 9300, "min_y": -1200},
                "geometry": {"step_x": 300}, "saved_height": 240,
                "current_position": {"x": 300, "y": -200, "z": 240},
            }))
            for _ in range(2):
                nav = StageNavigator(path)
                self.assertEqual(nav.bookmarks["bottom_left"], [1172, 1187])
                self.assertEqual(nav.soft_limits, dict(min_x=0, max_x=10450, min_y=0, max_y=6700))
                self.assertEqual(nav.geometry["step_x"], 187)
                self.assertIsNone(nav.state["saved_height"])
                self.assertTrue(nav.state["needs_home_xy"])

    def test_surveyed_rims_and_scanner_agree_with_explorer(self):
        from services import explorer_index
        with tempfile.TemporaryDirectory() as tmp:
            nav = self._make_nav(Path(tmp))
            with mock.patch.object(explorer_index, "get_navigator", return_value=nav):
                geometry = explorer_index.build_plate_geometry()
            scan = nav.plan_multi_well_circular_scan()
            for plan in scan["wells"]:
                cells = geometry["wells"][plan["well"]]["cells"]
                self.assertEqual({(t["x"], t["y"]) for t in plan["tiles"]},
                                 {(c["x"], c["y"]) for c in cells if c["status"] == "captured"})

    def test_single_br_starts_in_place_and_returns_home_once(self):
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            nav.pos.update(x=9000, y=2732)
            nav.set_geometry(600, 600, 600, move_settle_sec=0)
            plan = nav.plan_multi_well_circular_scan(wells=["bottom_right"])
            targets = [(t["x"], t["y"]) for t in plan["wells"][0]["tiles"]]
            with (mock.patch.object(scanner, "get_navigator", return_value=nav),
                  mock.patch.object(nav, "move_to", wraps=nav.move_to) as move,
                  mock.patch.object(scanner, "_capture_tile_photo", return_value="sim.jpg"),
                  mock.patch.object(scanner, "set_led"), mock.patch.object(scanner, "emit_socket_event")):
                scanner._run_scan("sim", threading.Event(), well="bottom_right", timing_dir=Path(d))
            self.assertEqual([call.args for call in move.call_args_list], targets + [(0, 0)])
            report = json.loads(next(Path(d).glob("scan_timing_*.json")).read_text())
            self.assertEqual(report["start_position"], {"x": 9000, "y": 2732})

    def test_scan_aborts_before_capture_on_endstop(self):
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            nav.pos["x"] = 10
            fault = scanner.StageLimitError("X- limit active (GPIO17)")
            with (mock.patch.object(scanner, "get_navigator", return_value=nav),
                  mock.patch.object(nav, "move_to", side_effect=fault) as move,
                  mock.patch.object(scanner, "_capture_tile_photo") as capture,
                  mock.patch.object(scanner, "set_led"),
                  mock.patch.object(scanner, "emit_socket_event")):
                with self.assertRaisesRegex(scanner.StageLimitError, "GPIO17"):
                    scanner._run_scan("test", threading.Event(), timing_dir=Path(d))
                self.assertEqual(move.call_count, 1)
                capture.assert_not_called()

    def test_limit_switch_on_one_tile_skips_it_and_scan_continues(self):
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            nav.set_geometry(600, 600, 600, move_settle_sec=0)
            plan = nav.plan_multi_well_circular_scan()
            blocked = (plan["wells"][1]["tiles"][0]["x"], plan["wells"][1]["tiles"][0]["y"])
            real_move = nav.move_to

            def move(x, y, *args, **kwargs):
                if (x, y) == blocked:
                    raise scanner.StageLimitError("Y- limit active (GPIO27)")
                return real_move(x, y, *args, **kwargs)

            with (mock.patch.object(scanner, "get_navigator", return_value=nav),
                  mock.patch.object(nav, "move_to", side_effect=move),
                  mock.patch.object(scanner, "_capture_tile_photo", return_value="sim.jpg") as capture,
                  mock.patch.object(scanner, "set_led"), mock.patch.object(scanner, "emit_socket_event")):
                result = scanner._run_scan("sim", threading.Event(), timing_dir=Path(d))
            report = json.loads(next(Path(d).glob("scan_timing_*.json")).read_text())
            self.assertEqual(report["status"], "completed")
            self.assertEqual(len(report["per_well"]), 6)
            self.assertEqual(report["tiles_skipped_at_limit"], 1)
            self.assertEqual(capture.call_count, plan["total_tiles"] - 1)
            self.assertTrue(result.startswith(f"{plan['total_tiles'] - 1}/"))

    def test_scan_tiles_keep_clear_of_the_limit_switches(self):
        from services.stage_navigator import LIMIT_SWITCH_MARGIN
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            plan = nav.plan_multi_well_circular_scan()
            tiles = [t for w in plan["wells"] for t in w["tiles"]]
            self.assertGreaterEqual(min(t["x"] for t in tiles), LIMIT_SWITCH_MARGIN)
            self.assertGreaterEqual(min(t["y"] for t in tiles), LIMIT_SWITCH_MARGIN)

    def test_scan_once_runs_home_xy_before_any_scan_move(self):
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            nav.state.update(needs_home_xy=True, position_uncertain=True)
            nav.pos.update(x=5000, y=3000)
            nav.set_geometry(600, 600, 600, move_settle_sec=0)
            events = []

            def fake_home(n, cancel):
                events.append("home")
                n.pos.update(x=0, y=0)
                n.state.update(needs_home_xy=False, position_uncertain=False)

            def move(x, y, *args, **kwargs):
                events.append((x, y))
                return real_move(x, y, *args, **kwargs)

            real_move = nav.move_to
            import scripts.home_axis as home_axis
            with (mock.patch.object(scanner, "get_navigator", return_value=nav),
                  mock.patch.object(home_axis, "home_xy", side_effect=fake_home),
                  mock.patch.object(nav, "move_to", side_effect=move),
                  mock.patch.object(scanner, "_capture_tile_photo", return_value="sim.jpg"),
                  mock.patch.object(scanner.storage_manager, "begin_scan", return_value="sim"),
                  mock.patch.object(scanner.storage_manager, "finish_scan"),
                  mock.patch.object(scanner, "finish_scan_status"),
                  mock.patch.object(scanner, "TIMING_DATA_DIR", Path(d)),
                  mock.patch.object(scanner, "set_led"), mock.patch.object(scanner, "emit_socket_event")):
                scanner._run_reserved_scan(threading.Event(), None, home_first=True)
            self.assertEqual(events[0], "home")
            self.assertGreater(len(events), 2)
            self.assertEqual(events[-1], (0, 0))

    def test_plan_outside_travel_is_refused_before_any_move(self):
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            nav.bookmarks["bottom_middle"] = [5604, 1105]
            nav.state["soft_limits"]["min_y"] = -500
            with (mock.patch.object(scanner, "get_navigator", return_value=nav),
                  mock.patch.object(nav, "move_to") as move,
                  mock.patch.object(scanner, "set_led"), mock.patch.object(scanner, "emit_socket_event")):
                with self.assertRaisesRegex(ValueError, "Scan not started"):
                    scanner._run_scan("test", threading.Event(), timing_dir=Path(d))
                move.assert_not_called()

    def test_unreached_tile_stops_before_capture(self):
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            with (mock.patch.object(scanner, "get_navigator", return_value=nav),
                  mock.patch.object(nav, "move_to", return_value=dict(nav.pos)),
                  mock.patch.object(scanner, "_capture_tile_photo") as capture,
                  mock.patch.object(scanner, "set_led"),
                  mock.patch.object(scanner, "emit_socket_event")):
                with self.assertRaisesRegex(scanner.StageLimitError, "could not be reached"):
                    scanner._run_scan("test", threading.Event(), timing_dir=Path(d))
                capture.assert_not_called()

    def test_plate_fit_matches_the_edge_survey(self):
        from services.plate_calibration import PLATE, rim_coordinate
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            state = nav.get_public_state()
            self.assertEqual(state["well_left_width_ratio"], {})
            # Wells with their own vertex readings carry their own tile columns;
            # the cell width is the larger of the steps left and right of the named column.
            self.assertEqual({w: s for w, s in state["well_col_steps"].items() if s != 187},
                             {"bottom_middle": 190, "bottom_right": 177, "top_right": 184,
                              "top_middle": 184, "top_left": 192})
            # Top-middle's rows fall 1.5 steps per column to the right.
            tm = nav.plan_multi_well_circular_scan(wells=["top_middle"])["wells"][0]["tiles"]
            self.assertTrue({(3323, 5136), (4979, 5122), (6789, 5107)} <= {(t["x"], t["y"]) for t in tm})
            # A left column inside the limit-switch margin is taken at the margin.
            tl = nav.plan_multi_well_circular_scan(wells=["top_left"])["wells"][0]["tiles"]
            self.assertEqual(sorted({t["x"] for t in tl})[:2], [40, 224])
            # Rows above and below the side-vertex row may have different steps.
            rows = sorted({t["y"] for t in nav.plan_multi_well_circular_scan(wells=["top_right"])["wells"][0]["tiles"]})
            self.assertEqual((rows[0], rows[1], rows[-2], rows[-1]), (3415, 3601, 6465, 6637))
            self.assertIn(5089, rows)
            columns = {t["x"] for t in nav.plan_multi_well_circular_scan(wells=["top_middle"])["wells"][0]["tiles"]}
            self.assertTrue({3323, 4979} <= columns)
            self.assertEqual(min(columns), 3323)
            # The whole plate slid onto the re-checked bottom-left rims.
            shift = PLATE.fit["shift"]
            self.assertAlmostEqual(shift[0], -388.5, places=1)
            self.assertAlmostEqual(shift[1], 53.9, places=1)
            # The latest vertex readings set the rims; a tile column sits at the right one.
            recheck, fraction = PLATE.survey.resize
            self.assertEqual(PLATE.survey.column_at, ("bottom_left", 2855, 187))
            row = [t["x"] for t in nav.plan_multi_well_circular_scan(wells=["bottom_left"])["wells"][0]["tiles"]
                   if t["y"] == nav.bookmarks["bottom_left"][1]]
            self.assertEqual(max(row), 2855)
            # Revision 6 removed a counter that read 524 too high in Y.
            from services.plate_calibration import PLATE_MODELS
            self.assertEqual(PLATE_MODELS[6].survey.recheck[2], (0, 524))
            self.assertAlmostEqual(PLATE_MODELS[6].fit["shift"][1], 89.9, places=1)
            cx, cy = nav.bookmarks["bottom_left"]
            left, right, bottom, top = state["well_radii"]["bottom_left"]
            self.assertLess(abs(cx + right - rim_coordinate("right", recheck["bottom_left"]["right"], fraction)), 2)
            self.assertLess(abs(cy + top - rim_coordinate("top", recheck["bottom_left"]["top"], fraction)), 2)
            # The home origin is inside the bottom-left well, close to its rim.
            (ux, _), (vx, vy) = PLATE.ellipses["bottom_left"].horizontal, PLATE.ellipses["bottom_left"].vertical

            def inside(x, y):
                t = (y - cy) / vy
                return ((x - cx - t * vx) / ux) ** 2 + t * t <= 1

            self.assertTrue(inside(0, 0))
            self.assertFalse(inside(-110, -105))
            self.assertTrue(inside(110, 105))
            self.assertEqual(PLATE.survey.suspect, frozenset())
            # Every vertex reading of the fine-tune has a tile on it. Allowed
            # distance (X, Y) per reading; the larger ones cannot be met together
            # with the other vertices of the same well on one grid of columns.
            own, own_fraction = PLATE.survey.well_rims
            vertices = {
                "bottom_left": {"top": ((1162, 2794), (10, 4)), "right": ((2855, 1187), (0, 0))},
                "bottom_middle": {"left": ((3557, 1164), (2, 0)), "right": ((6873, 1164), (2, 0)),
                                  "top": ((5075, 2813), (0, 2))},
                "bottom_right": {"top": ((9168, 2753), (0, 2)), "left": ((7575, 1104), (0, 0))},
                "top_left": {"right": ((2720, 5179), (0, 0)), "bottom": ((1185, 3505), (1, 0))},
                "top_middle": {"left": ((3323, 5135), (0, 1)), "right": ((6785, 5108), (4, 1)),
                               "top": ((4979, 6698), (0, 1)), "bottom": ((5150, 3472), (10, 1))},
                "top_right": {"left": ((7379, 5089), (3, 0)), "top": ((9032, 6638), (0, 1)),
                              "bottom": ((9209, 3412), (0, 3))},
            }
            for well, sides in vertices.items():
                tiles = nav.plan_multi_well_circular_scan(wells=[well])["wells"][0]["tiles"]
                self.assertTrue(all(40 <= t["x"] <= 10450 and 40 <= t["y"] <= 6700 for t in tiles))
                for side, ((x, y), (dx, dy)) in sides.items():
                    with self.subTest(well=well, side=side):
                        self.assertTrue(any(abs(t["x"] - x) <= dx and abs(t["y"] - y) <= dy for t in tiles))
                # The outline passes through the well's own rim readings, except
                # where a column slide moved the rim that was not held.
                cx, cy = nav.bookmarks[well]
                left, right, bottom, top = state["well_radii"][well]
                rim = {"top": cy + top, "bottom": cy - bottom, "right": cx + right, "left": cx - left}
                for side, reading in own.get(well, {}).items():
                    with self.subTest(well=well, rim=side):
                        self.assertLess(abs(rim[side] - rim_coordinate(side, reading, own_fraction)), 1)
            # One fifth of the photo is rim, so the rim lies 0.3 of a frame beyond each reading.
            self.assertEqual(rim_coordinate("top", (0, 0), 0.2), 63)
            self.assertEqual(rim_coordinate("left", (0, 0), 0.2), -66)
            # Motor drift: Y falls along a row, X falls going up a column.
            self.assertAlmostEqual(PLATE.fit["col_step"][1], -27.8, places=1)
            self.assertAlmostEqual(PLATE.fit["row_step"][0], -135.8, places=1)

    def test_revision_4_origin_photo_is_mostly_inside_the_bottom_left_well(self):
        from services.plate_calibration import PLATE_MODELS, SURVEY_FOV, well_radii
        ellipses = PLATE_MODELS[4].ellipses
        model = ellipses["bottom_left"]
        (cx, cy), (vx, vy), width = model.center, model.vertical, model.left_width
        self.assertEqual((cx, cy), (1561, 1133))
        left, right, bottom, top = well_radii("bottom_left", 1665, models=ellipses)
        self.assertGreater(left, right + 500)

        def inside(x, y):
            t = (y - cy) / vy
            return ((x - cx - t * vx) / width) ** 2 + t * t <= 1

        w, h = SURVEY_FOV
        samples = [(-w / 2 + w * (i + 0.5) / 20, -h / 2 + h * (j + 0.5) / 20)
                   for i in range(20) for j in range(20)]
        outside = sum(not inside(x, y) for x, y in samples) / len(samples)
        self.assertTrue(inside(0, 0))
        self.assertFalse(inside(-w / 2, -h / 2))
        self.assertLess(outside, 0.12)
        self.assertGreater(outside, 0.03)

    def test_earlier_edge_survey_keeps_its_fit(self):
        from services.plate_calibration import PLATE_MODELS
        earlier = PLATE_MODELS[3]
        self.assertEqual(earlier.survey.suspect, {("top_middle", "left")})
        self.assertEqual({w: e.center for w, e in earlier.ellipses.items()}, {
            "bottom_left": (1530, 1145), "bottom_middle": (5539, 1120), "bottom_right": (9549, 1096),
            "top_left": (1501, 5063), "top_middle": (5510, 5039), "top_right": (9520, 5014)})
        self.assertAlmostEqual(earlier.top_row_distance, 1614.0, places=1)

    def test_new_edge_survey_migrates_all_well_centers(self):
        from services.plate_calibration import EDGE_SURVEY_REVISION
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "stage_position.json"
            nav = self._make_nav(Path(d))
            nav.save_state()
            data = json.loads(path.read_text())
            data["upper_rim_survey"] = 3
            data["bookmarks"].update(top_left=[1501, 5063], top_middle=[5510, 5039],
                                     top_right=[9520, 5014], bottom_right=[9549, 1096])
            data.update(saved_height=321, current_position={"x": 211, "y": 89, "z": 321})
            path.write_text(json.dumps(data))
            upgraded = StageNavigator(path)
            self.assertEqual(json.loads(path.read_text())["upper_rim_survey"], EDGE_SURVEY_REVISION)
            self.assertEqual(upgraded.bookmarks["top_left"], [1037, 5154])
            self.assertEqual(upgraded.bookmarks["top_middle"], [5054, 5085])
            self.assertEqual(upgraded.bookmarks["top_right"], [9062, 5025])
            self.assertEqual(upgraded.bookmarks["bottom_right"], [9258, 1104])
            self.assertEqual(upgraded.state["saved_height"], 321)
            self.assertFalse(upgraded.state["needs_home_xy"])
            self.assertEqual(upgraded.pos, data["current_position"])
            upgraded.set_bookmark("top_left", 1180, 5090)
            self.assertEqual(StageNavigator(path).bookmarks["top_left"], [1180, 5090])

    def test_default_plan_produces_expected_per_well_counts(self):
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            plan = nav.plan_multi_well_circular_scan()

            self.assertEqual(plan["total_tiles"], 1670)
            # BR's bottom row would be at Y=8, inside the limit-switch margin; it is taken at Y=40.
            br = next(w for w in plan["wells"] if w["short_id"] == "br")["tiles"]
            self.assertEqual(sorted({t["y"] for t in br})[:2], [40, 189])
            counts = {w["short_id"]: len(w["tiles"]) for w in plan["wells"]}
            self.assertEqual(
                counts,
                {
                    "bl": 242,
                    "bm": 277,
                    "br": 255,
                    "tl": 262,
                    "tm": 328,
                    "tr": 306,
                },
            )

    def test_fixed_traversal_order_is_identical_across_runs(self):
        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            plan_a = nav.plan_multi_well_circular_scan()
            nav.pos["x"], nav.pos["y"] = 8000, 4000
            plan_b = nav.plan_multi_well_circular_scan()

            self.assertEqual(
                [w["short_id"] for w in plan_a["wells"]],
                ["bl", "bm", "br", "tr", "tm", "tl"],
            )
            self.assertEqual(plan_a, plan_b)

            pts = [(t["x"], t["y"]) for w in plan_a["wells"] for t in w["tiles"]]
            total_steps = abs(pts[0][0]) + abs(pts[0][1]) + abs(pts[-1][0]) + abs(pts[-1][1])
            for i in range(len(pts) - 1):
                total_steps += abs(pts[i + 1][0] - pts[i][0]) + abs(pts[i + 1][1] - pts[i][1])
            self.assertEqual(total_steps, 319882)

    def test_s3_and_drive_tile_path_parsing(self):
        self.assertEqual(
            cloud_storage.object_key("bl_0_-1200_20261201_180000.jpg"),
            "2026-12-01/bottom_left/bl_0_-1200_20261201_180000.jpg",
        )
        self.assertEqual(
            cloud_storage.object_key("tm_4000_4000_20261201_230000.jpg"),
            "2026-12-01/top_middle/tm_4000_4000_20261201_230000.jpg",
        )
        self.assertIsNone(cloud_storage.object_key("invalid_name.jpg"))
        self.assertEqual(
            drive_backup.parse_tile_name("br_8000_0_20261201_090000.jpg"),
            ("bottom_right", "8000_0", "2026-12-01"),
        )
        self.assertEqual(storage_manager.RETENTION_HOURS, 24)
        self.assertEqual(storage_manager.RETENTION, 24 * 3600)

    def test_drive_upload_resolves_and_caches_date_well_folders(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d).resolve()
            db_path = tmp / "storage_state.sqlite3"
            sample1 = tmp / "bl_0_0_20261201_010000.jpg"
            sample2 = tmp / "bl_400_-200_20261201_020000.jpg"
            sample3 = tmp / "tm_4000_4000_20261201_030000.jpg"
            sample1.write_bytes(b"img-1")
            sample2.write_bytes(b"img-2")
            sample3.write_bytes(b"img-3")

            created_folders: list[tuple[str, str]] = []
            uploaded: list[tuple[str, str]] = []
            folder_meta: dict[str, dict] = {}

            class _FakeFiles:
                def create(self, body=None, fields=None, supportsAllDrives=True):
                    parent = body["parents"][0]
                    name = body["name"]
                    created_folders.append((parent, name))
                    fid = f"fid_{len(created_folders)}"
                    folder_meta[fid] = {
                        "id": fid,
                        "name": name,
                        "mimeType": drive_backup.FOLDER_MIME,
                        "trashed": False,
                        "parents": [parent],
                        "owners": [{"emailAddress": drive_backup.DRIVE_EXPECTED_EMAIL}],
                    }
                    return mock.Mock(execute=lambda num_retries=3: {"id": fid})

                def get(self, fileId=None, fields=None, supportsAllDrives=True):
                    return mock.Mock(execute=lambda num_retries=3: dict(folder_meta[fileId]))

            fake_client = mock.Mock(files=lambda: _FakeFiles())

            with (
                mock.patch.object(storage_manager, "DB", db_path),
                mock.patch.object(drive_backup, "DRIVE_FOLDER_ID", "root_drive_id"),
                mock.patch.object(drive_backup, "validate_destination"),
                mock.patch.object(drive_backup, "list_files", return_value=[]),
                mock.patch.object(drive_backup, "get_client", return_value=fake_client),
                mock.patch.object(
                    drive_backup,
                    "upload_one",
                    side_effect=lambda path, folder_id, digest: uploaded.append((path.name, folder_id)) or f"file_{len(uploaded)}",
                ),
            ):
                r1 = storage_manager.drive_upload(
                    sample1,
                    {"name": sample1.name, "destination": "root_drive_id", "taken": time.time()},
                )
                self.assertEqual(r1, "file_1")
                self.assertEqual(
                    created_folders,
                    [
                        ("root_drive_id", "2026-12-01"),
                        ("fid_1", "bottom_left"),
                    ],
                )

                # Different coordinate in the same well & date must reuse cached folder IDs (0 new folder calls)
                r2 = storage_manager.drive_upload(
                    sample2,
                    {"name": sample2.name, "destination": "root_drive_id", "taken": time.time()},
                )
                self.assertEqual(r2, "file_2")
                self.assertEqual(len(created_folders), 2)

                # Different well on the same date must reuse cached date folder and only create the new well folder
                r3 = storage_manager.drive_upload(
                    sample3,
                    {"name": sample3.name, "destination": "root_drive_id", "taken": time.time()},
                )
                self.assertEqual(r3, "file_3")
                self.assertEqual(
                    created_folders,
                    [
                        ("root_drive_id", "2026-12-01"),
                        ("fid_1", "bottom_left"),
                        ("fid_1", "top_middle"),
                    ],
                )
                self.assertEqual(
                    uploaded,
                    [
                        (sample1.name, "fid_2"),
                        (sample2.name, "fid_2"),
                        (sample3.name, "fid_3"),
                    ],
                )

    def test_drive_upload_evicts_cached_folder_moved_into_archive(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d).resolve()
            db_path = tmp / "storage_state.sqlite3"
            sample1 = tmp / "bl_0_0_20261201_010000.jpg"
            sample2 = tmp / "bl_400_-200_20261201_020000.jpg"
            sample3 = tmp / "bl_800_-200_20261201_030000.jpg"
            sample1.write_bytes(b"img-1")
            sample2.write_bytes(b"img-2")
            sample3.write_bytes(b"img-3")

            created_folders: list[tuple[str, str]] = []
            uploaded: list[tuple[str, str]] = []
            folder_meta: dict[str, dict] = {}

            class _FakeFiles:
                def create(self, body=None, fields=None, supportsAllDrives=True):
                    parent = body["parents"][0]
                    name = body["name"]
                    created_folders.append((parent, name))
                    fid = f"fid_{len(created_folders)}"
                    folder_meta[fid] = {
                        "id": fid,
                        "name": name,
                        "mimeType": drive_backup.FOLDER_MIME,
                        "trashed": False,
                        "parents": [parent],
                        "owners": [{"emailAddress": drive_backup.DRIVE_EXPECTED_EMAIL}],
                    }
                    return mock.Mock(execute=lambda num_retries=3: {"id": fid})

                def get(self, fileId=None, fields=None, supportsAllDrives=True):
                    return mock.Mock(execute=lambda num_retries=3: dict(folder_meta[fileId]))

            fake_client = mock.Mock(files=lambda: _FakeFiles())

            with (
                mock.patch.object(storage_manager, "DB", db_path),
                mock.patch.object(drive_backup, "DRIVE_FOLDER_ID", "root_drive_id"),
                mock.patch.object(drive_backup, "validate_destination"),
                mock.patch.object(drive_backup, "list_files", return_value=[]),
                mock.patch.object(drive_backup, "get_client", return_value=fake_client),
                mock.patch.object(
                    drive_backup,
                    "upload_one",
                    side_effect=lambda path, folder_id, digest: uploaded.append((path.name, folder_id)) or f"file_{len(uploaded)}",
                ),
            ):
                # First upload creates root/2026-12-01 (fid_1) and fid_1/bottom_left (fid_2).
                storage_manager.drive_upload(
                    sample1,
                    {"name": sample1.name, "destination": "root_drive_id", "taken": time.time()},
                )
                self.assertEqual(uploaded[-1], (sample1.name, "fid_2"))

                # Simulate user moving 2026-12-01 into an archive folder on Drive.
                folder_meta["fid_1"]["parents"] = ["archive_folder_id"]

                # Next upload must NOT reuse fid_1/fid_2 inside archive; it must create fresh folders under root.
                storage_manager.drive_upload(
                    sample2,
                    {"name": sample2.name, "destination": "root_drive_id", "taken": time.time()},
                )
                self.assertEqual(
                    created_folders,
                    [
                        ("root_drive_id", "2026-12-01"),
                        ("fid_1", "bottom_left"),
                        ("root_drive_id", "2026-12-01"),
                        ("fid_3", "bottom_left"),
                    ],
                )
                self.assertEqual(uploaded[-1], (sample2.name, "fid_4"))

                # Simulate user trashing the well folder fid_4 -> must re-create under fid_3.
                folder_meta["fid_4"]["trashed"] = True
                storage_manager.drive_upload(
                    sample3,
                    {"name": sample3.name, "destination": "root_drive_id", "taken": time.time()},
                )
                self.assertEqual(created_folders[-1], ("fid_3", "bottom_left"))
                self.assertEqual(uploaded[-1], (sample3.name, "fid_5"))

    def test_end_to_end_six_well_scan_registers_captures_in_storage_manager(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d).resolve()
            nav = self._make_nav(tmp)
            nav.set_geometry(well_radius_steps=600, step_x=600, step_y=600, move_settle_sec=0.0)
            nav.pos["x"], nav.pos["y"] = 8000, 4000

            timing_dir = tmp / "timing_data"
            captured_names: list[str] = []
            emitted: list[tuple[str, dict]] = []
            cancel = threading.Event()

            def fake_capture(sid, name, taken, jpeg_bytes):
                self.assertEqual(sid, "scan_sid_1")
                self.assertIsNotNone(taken.tzinfo)
                self.assertGreater(len(jpeg_bytes), 0)
                captured_names.append(name)
                return str(tmp / name)

            with (
                mock.patch.object(scanner, "get_navigator", return_value=nav),
                mock.patch.object(scanner, "capture_fresh_bgr_frame", side_effect=_fake_frame),
                mock.patch.object(scanner, "set_led"),
                mock.patch.object(scanner.storage_manager, "capture", side_effect=fake_capture),
                mock.patch.object(scanner, "emit_socket_event", side_effect=lambda ev, data: emitted.append((ev, data))),
            ):
                result = scanner._run_scan("scan_sid_1", cancel, timing_dir=timing_dir)

            self.assertIsNotNone(result)
            self.assertIn("photos in", result)
            self.assertEqual((nav.pos["x"], nav.pos["y"]), (0, 0))

            verify_events = [data for ev, data in emitted if ev == "scan_verify_prompt"]
            self.assertEqual(len(verify_events), 1)
            self.assertEqual(verify_events[0]["well"], "all_6_wells")

            self.assertEqual(len(captured_names), 54)
            for name in captured_names:
                self.assertRegex(name, FILENAME_RE)

            reports = list(timing_dir.glob("scan_timing_*.json"))
            self.assertEqual(len(reports), 1)
            report = json.loads(reports[0].read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "completed")
            self.assertEqual(report["storage_scan_id"], "scan_sid_1")
            self.assertEqual(report["initial_position"], {"x": 8000, "y": 4000})
            self.assertEqual(report["start_position"], {"x": 0, "y": 0})
            self.assertEqual(report["well_order"], ["bl", "bm", "br", "tr", "tm", "tl"])
            self.assertEqual(report["tiles_captured"], 54)
            self.assertEqual(report["tiles_failed"], 0)
            self.assertEqual(len(report["per_well"]), 6)

    def test_cancellation_stops_cleanly_and_writes_partial_timing_report(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d).resolve()
            nav = self._make_nav(tmp)
            nav.set_geometry(well_radius_steps=600, step_x=600, step_y=600, move_settle_sec=0.0)

            timing_dir = tmp / "timing_data"
            cancel = threading.Event()
            frames_taken = {"n": 0}

            def capture_and_cancel():
                frames_taken["n"] += 1
                if frames_taken["n"] >= 3:
                    cancel.set()
                return _fake_frame()

            with (
                mock.patch.object(scanner, "get_navigator", return_value=nav),
                mock.patch.object(scanner, "capture_fresh_bgr_frame", side_effect=capture_and_cancel),
                mock.patch.object(scanner, "set_led"),
                mock.patch.object(scanner.storage_manager, "capture", side_effect=lambda sid, name, taken, data: name),
                mock.patch.object(scanner, "emit_socket_event"),
            ):
                result = scanner._run_scan("scan_sid_2", cancel, timing_dir=timing_dir)

            self.assertIsNone(result)
            reports = list(timing_dir.glob("scan_timing_*.json"))
            self.assertEqual(len(reports), 1)
            report = json.loads(reports[0].read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "stopped")
            self.assertEqual(report["tiles_captured"], 3)

    def test_nav_scan_plan_endpoint_returns_plan_geometry_and_limits(self):
        from flask import Flask
        from routes import motion_routes

        app = Flask(__name__)
        app.register_blueprint(motion_routes.motion_bp)

        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            with mock.patch.object(motion_routes, "get_navigator", return_value=nav):
                resp = app.test_client().get("/nav/scan_plan")

        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertEqual(payload["total_tiles"], 1670)
        self.assertEqual([w["short_id"] for w in payload["wells"]], ["bl", "bm", "br", "tr", "tm", "tl"])
        self.assertEqual(payload["soft_limits"], nav.soft_limits)
        self.assertEqual(payload["geometry"], nav.geometry)

    def test_nav_set_position_overrides_coordinates_and_clears_uncertainty(self):
        from flask import Flask
        from routes import motion_routes

        app = Flask(__name__)
        app.register_blueprint(motion_routes.motion_bp)

        with tempfile.TemporaryDirectory() as d:
            nav = self._make_nav(Path(d))
            nav.state["position_uncertain"] = True
            with (
                mock.patch.object(motion_routes, "get_navigator", return_value=nav),
                mock.patch.object(motion_routes, "get_scan_status", return_value={"running": False}),
            ):
                resp = app.test_client().post("/nav/set_position", json={"x": 4000, "y": 4000})

            self.assertEqual(resp.status_code, 200)
            payload = resp.get_json()
            self.assertEqual(payload["current_position"]["x"], 4000)
            self.assertEqual(payload["current_position"]["y"], 4000)
            self.assertFalse(payload["position_uncertain"])

            with (
                mock.patch.object(motion_routes, "get_navigator", return_value=nav),
                mock.patch.object(motion_routes, "get_scan_status", return_value={"running": True}),
            ):
                blocked = app.test_client().post("/nav/set_position", json={"x": 0, "y": 0})
            self.assertEqual(blocked.status_code, 409)

    def test_scan_progress_tracks_completed_failed_and_resets_on_finish(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d).resolve()
            nav = self._make_nav(tmp)
            nav.set_geometry(well_radius_steps=600, step_x=600, step_y=600, move_settle_sec=0.0)

            timing_dir = tmp / "timing_data"
            emitted_status: list[dict] = []
            cancel = scanner.reserve_scan("six_chamber", source="manual")
            self.assertIsNotNone(cancel)
            capture_calls = {"n": 0}

            def capture_with_one_failure(sid, short_id, x, y, *, max_retries=2):
                idx = capture_calls["n"]
                capture_calls["n"] += 1
                if idx == 1:
                    return None
                return str(tmp / f"{short_id}_{x}_{y}.jpg")

            with (
                mock.patch.object(scanner, "get_navigator", return_value=nav),
                mock.patch.object(scanner, "set_led"),
                mock.patch.object(scanner, "_capture_tile_photo", side_effect=capture_with_one_failure),
                mock.patch.object(
                    scanner,
                    "emit_socket_event",
                    side_effect=lambda ev, data: emitted_status.append(data) if ev == "scan_status" else None,
                ),
            ):
                try:
                    scanner._run_scan("scan_sid_progress", cancel, timing_dir=timing_dir)
                finally:
                    scanner.finish_scan_status(cancel, "stopped", "ok")

            progress_events = [s["scan_progress"] for s in emitted_status if s.get("scan_progress")]
            self.assertTrue(progress_events)
            tile_events = [
                p for p in progress_events
                if p["phase"] == "scanning" and p["current_tile_index"] is not None
            ]
            self.assertEqual(tile_events[0]["current_tile_index"], 0)
            self.assertEqual(tile_events[-1]["current_tile_index"], 53)
            self.assertEqual(tile_events[0]["total_tiles"], 54)

            returning_events = [p for p in progress_events if p["phase"] == "returning_to_zero"]
            self.assertEqual(len(returning_events), 1)
            self.assertIsNone(returning_events[0]["current_tile_index"])
            self.assertEqual(returning_events[0]["failed_indices"], [1])
            self.assertEqual(len(returning_events[0]["completed_indices"]), 53)
            self.assertNotIn(1, returning_events[0]["completed_indices"])

            # Final emitted status after finish_scan_status resets scan_progress to None
            self.assertIsNone(emitted_status[-1]["scan_progress"])
            self.assertIsNone(scanner.get_scan_status()["scan_progress"])


if __name__ == "__main__":
    unittest.main()
