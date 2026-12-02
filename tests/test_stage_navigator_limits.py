import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from services import stage_navigator
from services.stage_navigator import StageNavigator


class _NoopSteppers:
    stepper = None
    x_motor = None
    y_motor = None
    kit1 = None


class TestStageNavigatorLimits(unittest.TestCase):
    def setUp(self):
        self._stepper_patch = mock.patch.object(stage_navigator, "stepper_motors", _NoopSteppers())
        self._stepper_patch.start()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmpdir.name) / "stage_position.json"
        self.nav = StageNavigator(state_path=self.state_path, step_delay=0.0)
        self.nav.set_soft_limits(min_x=-1900, max_x=9400, min_y=-1200, max_y=6500)
        self.cancel = threading.Event()

    def tearDown(self):
        self.tmpdir.cleanup()
        self._stepper_patch.stop()

    def test_in_bounds_jog_xy_and_z(self):
        pos = self.nav.jog_axis("x", -500, self.cancel)
        self.assertEqual(pos["x"], -500)
        pos = self.nav.jog_axis("y", 300, self.cancel)
        self.assertEqual(pos["y"], 300)
        pos = self.nav.jog_axis("z", -5000, self.cancel)
        self.assertEqual(pos["z"], -5000)

    def test_jog_clamps_at_min_and_max_limits(self):
        self.nav.move_to(-1850, 6450)
        pos = self.nav.jog_axis("x", -100, self.cancel)
        self.assertEqual(pos["x"], -1900)

        # Further outward movement at the limit is blocked
        pos = self.nav.jog_axis("x", -100, self.cancel)
        self.assertEqual(pos["x"], -1900)

        pos = self.nav.jog_axis("y", 100, self.cancel)
        self.assertEqual(pos["y"], 6500)

        pos = self.nav.jog_axis("y", 100, self.cancel)
        self.assertEqual(pos["y"], 6500)

    def test_out_of_bounds_state_blocks_outward_and_allows_inward_recovery(self):
        # Simulate starting already out of bounds (e.g. X = -2100 when min_x = -1900)
        self.nav.pos["x"] = -2100
        self.nav.save_state()

        # Moving further negative (-X) must be blocked (0 steps)
        pos = self.nav.jog_axis("x", -50, self.cancel)
        self.assertEqual(pos["x"], -2100)

        # Moving positive (+X) back toward the valid range must step normally without jumping
        pos = self.nav.jog_axis("x", 50, self.cancel)
        self.assertEqual(pos["x"], -2050)

    def test_default_soft_limits_clamp_x_at_minus_600_and_9300(self):
        with tempfile.TemporaryDirectory() as d:
            nav = StageNavigator(state_path=Path(d) / "fresh_state.json", step_delay=0.0)
            self.assertEqual(
                nav.soft_limits,
                {"min_x": -600, "max_x": 9300, "min_y": -1200, "max_y": 6500},
            )
            pos = nav.move_to(-1000, 0)
            self.assertEqual(pos["x"], -600)
            pos = nav.move_to(9600, 0)
            self.assertEqual(pos["x"], 9300)

    def test_step_axis_emits_live_intermediate_positions(self):
        class _FakeMotor:
            def onestep(self, direction=None, style=None):
                pass

            def release(self):
                pass

        class _FakeStepperEnum:
            SINGLE = 1

        class _FakeSteppers:
            stepper = _FakeStepperEnum()
            x_motor = _FakeMotor()
            y_motor = _FakeMotor()
            kit1 = None

            @staticmethod
            def resolve_stepper_direction(direction_str):
                return direction_str

        emitted_xs: list[int] = []

        def record_emit(event, payload):
            if event == "nav_state":
                emitted_xs.append(payload["current_position"]["x"])

        with (
            mock.patch.object(stage_navigator, "stepper_motors", _FakeSteppers()),
            mock.patch.object(stage_navigator, "LIVE_POSITION_EMIT_INTERVAL_SEC", 0.0),
            mock.patch.object(stage_navigator, "emit_socket_event", side_effect=record_emit),
        ):
            self.nav.move_to(5, 0)

        # Start (0), intermediate steps (1..5), and final save (5)
        self.assertGreaterEqual(len(emitted_xs), 7)
        self.assertIn(1, emitted_xs)
        self.assertIn(3, emitted_xs)
        self.assertEqual(emitted_xs[-1], 5)


if __name__ == "__main__":
    unittest.main()
