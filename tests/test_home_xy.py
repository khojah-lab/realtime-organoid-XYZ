import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.home_axis import home_axis, home_xy


class HomeXYTests(unittest.TestCase):
    def setUp(self):
        self.nav = SimpleNamespace(pos={"x": -45, "y": 1199, "z": 9}, state={},
                                   save_state=Mock(), _lock=threading.RLock())
        env = patch.dict(os.environ, XYZ_HOME_X_SEEK_STEPS="800", XYZ_HOME_Y_SEEK_STEPS="900",
                         XYZ_HOME_X_RELEASE_STEPS="60", XYZ_HOME_Y_RELEASE_STEPS="80")
        env.start()
        self.addCleanup(env.stop)
        self.cancel = threading.Event()

    def test_sequence(self):
        move = Mock(side_effect=[5, 7])
        home_xy(self.nav, self.cancel, move)
        self.assertEqual([call.args[1:4] for call in move.call_args_list],
                         [("x", 800, 60), ("y", 900, 80)])
        self.assertEqual(self.nav.pos, {"x": 5, "y": 7, "z": 9})
        self.assertFalse(self.nav.state["position_uncertain"])

    def test_cancel_after_x(self):
        move = Mock(side_effect=lambda *args, **kwargs: self.cancel.set() or 5)
        with self.assertRaises(RuntimeError):
            home_xy(self.nav, self.cancel, move)
        move.assert_called_once()
        self.assertTrue(self.nav.state["position_uncertain"])

    def test_x_failure(self):
        move = Mock(side_effect=RuntimeError("switch missing"))
        with self.assertRaises(RuntimeError):
            home_xy(self.nav, self.cancel, move)
        move.assert_called_once()
        self.assertTrue(self.nav.state["position_uncertain"])

    def test_missing_calibration(self):
        del os.environ["XYZ_HOME_Y_RELEASE_STEPS"]
        move = Mock()
        with self.assertRaises(ValueError):
            home_xy(self.nav, self.cancel, move)
        move.assert_not_called()

    def test_release_edge_is_final_stop(self):
        for start in (0, 4):
            position = [start]
            steps = []
            def step(direction):
                position[0] += direction
                steps.append(direction)
            result = home_axis(lambda: position[0] <= 0, step, 10, 10, lambda _: None,
                      pin=17, first_edge=True)
            self.assertEqual(steps, [1, -1, 1] if start == 0 else [-1] * start + [1])
            self.assertEqual(result, (-start, 1))
