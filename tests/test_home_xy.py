import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from scripts.home_axis import home_xy


class HomeXYTests(unittest.TestCase):
    def setUp(self):
        self.nav = SimpleNamespace(pos={"x": 2747, "y": 675}, _lock=threading.RLock())
        self.cancel = threading.Event()

    def test_sequence(self):
        move = Mock()
        home_xy(self.nav, self.cancel, move)
        self.assertEqual([call.args[1:4] for call in move.call_args_list],
                         [("x", 80, 60), ("y", 60, 50)])

    def test_cancel_after_x(self):
        move = Mock(side_effect=lambda *args: self.cancel.set())
        with self.assertRaises(RuntimeError):
            home_xy(self.nav, self.cancel, move)
        move.assert_called_once()

    def test_x_failure(self):
        move = Mock(side_effect=RuntimeError("switch missing"))
        with self.assertRaises(RuntimeError):
            home_xy(self.nav, self.cancel, move)
        move.assert_called_once()

    def test_unverified_start(self):
        self.nav.pos["y"] = 0
        move = Mock()
        with self.assertRaises(ValueError):
            home_xy(self.nav, self.cancel, move)
        move.assert_not_called()
