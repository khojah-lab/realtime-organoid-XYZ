import unittest
from types import SimpleNamespace

from scripts.home_axis import motor_direction
from scripts.home_y import home_y


class HomeYTests(unittest.TestCase):
    def test_measured_window(self):
        position = 653
        active = False

        def step(sign):
            nonlocal position, active
            position += sign
            if position <= 583:
                active = True
            elif position >= 673:
                active = False

        edge, released = home_y(lambda: active, step, 70, 90, lambda _: None)
        self.assertEqual((edge, released, position, active), (-70, 90, 673, False))

    def test_stuck_and_missing_switch(self):
        for active, expected in ((True, [1]*90), (False, [-1]*70)):
            steps = []
            with self.assertRaisesRegex(RuntimeError, "GPIO27"):
                home_y(lambda: active, steps.append, 70, 90, lambda _: None)
            self.assertEqual(steps, expected)

    def test_y_motor_direction(self):
        driver = SimpleNamespace(FORWARD=1, BACKWARD=2)
        self.assertEqual(motor_direction("y", -1, driver), driver.FORWARD)
        self.assertEqual(motor_direction("y", 1, driver), driver.BACKWARD)
