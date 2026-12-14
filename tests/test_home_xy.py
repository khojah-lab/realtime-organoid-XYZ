import json
import os
import tempfile
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.home_axis import home_axis, home_xy


class HomeXYTests(unittest.TestCase):
    def setUp(self):
        self.nav = SimpleNamespace(pos={"x": -45, "y": 1199, "z": 9}, state={},
                                   save_state=Mock(), _lock=threading.RLock())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.nav.state_path = Path(tmp.name) / "stage_position.json"
        self.profile = self.nav.state_path.with_name("homing_travel.json")
        self.profile.write_text(json.dumps({
            "x": {"max_to_switch_steps": 800, "max_off_switch_steps": 95},
            "y": {"max_to_switch_steps": 900, "max_off_switch_steps": 85},
        }))
        env = patch.dict(os.environ, clear=True, XYZ_HOME_X_SEEK_STEPS="80", XYZ_HOME_Y_SEEK_STEPS="60",
                         XYZ_HOME_X_RELEASE_STEPS="60", XYZ_HOME_Y_RELEASE_STEPS="50")
        env.start()
        self.addCleanup(env.stop)
        self.cancel = threading.Event()

    def test_sequence(self):
        move = Mock(side_effect=[5, 7])
        home_xy(self.nav, self.cancel, move)
        self.assertEqual([call.args[1:4] for call in move.call_args_list],
                         [("x", 800, 95), ("y", 900, 85)])
        self.assertEqual(self.nav.pos, {"x": 0, "y": 0, "z": 9})
        self.assertFalse(self.nav.state["position_uncertain"])

    def test_cancel_after_x(self):
        move = Mock(side_effect=lambda *args, **kwargs: self.cancel.set() or 5)
        with self.assertRaises(RuntimeError):
            home_xy(self.nav, self.cancel, move)
        move.assert_called_once()
        # A requested stop keeps the counted position: no new warning, and the
        # axis that finished homing is already at 0.
        self.assertFalse(self.nav.state["position_uncertain"])
        self.assertEqual(self.nav.pos, {"x": 0, "y": 1199, "z": 9})
        self.assertNotIn("needs_home_xy", self.nav.state)

    def test_stop_keeps_an_earlier_warning(self):
        self.nav.state["position_uncertain"] = True
        self.cancel.set()
        move = Mock()
        with self.assertRaises(RuntimeError):
            home_xy(self.nav, self.cancel, move)
        move.assert_not_called()
        self.assertTrue(self.nav.state["position_uncertain"])
        self.assertEqual(self.nav.pos, {"x": -45, "y": 1199, "z": 9})

    def test_x_failure(self):
        move = Mock(side_effect=RuntimeError("switch missing"))
        with self.assertRaises(RuntimeError):
            home_xy(self.nav, self.cancel, move)
        move.assert_called_once()
        self.assertTrue(self.nav.state["position_uncertain"])
        self.assertEqual(self.nav.pos, {"x": -45, "y": 1199, "z": 9})

    def test_missing_calibration(self):
        self.profile.unlink()
        move = Mock()
        with self.assertRaises(ValueError):
            home_xy(self.nav, self.cancel, move)
        move.assert_not_called()

    def test_service_measurements_without_file(self):
        self.profile.unlink()
        with patch.dict(os.environ, XYZ_STAGE_X_MAX_TO_SWITCH_STEPS="700",
                        XYZ_STAGE_X_MAX_OFF_SWITCH_STEPS="38",
                        XYZ_STAGE_Y_MAX_TO_SWITCH_STEPS="600",
                        XYZ_STAGE_Y_MAX_OFF_SWITCH_STEPS="42"):
            move = Mock()
            home_xy(self.nav, self.cancel, move)
            self.assertEqual([call.args[1:4] for call in move.call_args_list],
                             [("x", 700, 38), ("y", 600, 42)])

    def test_release_edge_is_final_stop(self):
        for start in (0, 4, 10, 13):
            position = [start]
            steps = []
            def step(direction):
                position[0] += direction
                steps.append(direction)
            result = home_axis(lambda: position[0] <= 0, step, 15, 10, lambda _: None,
                      pin=17, release_origin=True)
            self.assertEqual(steps, [-1] * start + [1])
            self.assertEqual(result, (1 - start, 0))

    def test_distant_switches_ignore_old_environment(self):
        physical = {"x": 240, "y": 185}

        def move(nav, axis, approach, backoff, check_stop, *, release_origin):
            def step(sign):
                check_stop()
                physical[axis] += sign
            home_axis(lambda: physical[axis] <= 0, step, approach, backoff,
                      lambda _: None, pin=17 if axis == "x" else 27,
                      release_origin=release_origin)

        home_xy(self.nav, self.cancel, move)
        self.assertEqual(physical, {"x": 1, "y": 1})
        self.assertEqual(self.nav.pos, {"x": 0, "y": 0, "z": 9})

    def test_invalid_y_profile_blocks_x(self):
        data = json.loads(self.profile.read_text())
        data["y"]["max_off_switch_steps"] = False
        self.profile.write_text(json.dumps(data))
        move = Mock()
        with self.assertRaisesRegex(ValueError, "y.max_off_switch_steps"):
            home_xy(self.nav, self.cancel, move)
        move.assert_not_called()
