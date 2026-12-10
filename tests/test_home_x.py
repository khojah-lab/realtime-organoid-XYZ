import unittest
from scripts.home_x import home_x


class HomeXTests(unittest.TestCase):
    def test_initially_pressed_and_released(self):
        for start in (0, 4):
            positions = [start]
            def step(sign):
                positions.append(positions[-1] + sign)
            result = home_x(lambda: positions[-1] <= 0, step, 8, 3, lambda _: None)
            self.assertEqual(result, (-start, 1))
            self.assertEqual(positions[-4:], [0, 1, 0, 1])

    def test_missing_and_stuck_switches(self):
        for active, expected in ((False, [-1]*4), (True, [1]*2)):
            steps = []
            with self.assertRaises(RuntimeError):
                home_x(lambda: active, steps.append, 4, 2, lambda _: None)
            self.assertEqual(steps, expected)
