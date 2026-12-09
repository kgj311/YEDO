import math
import unittest

from orientation import Orientation
from view_pose import LivePose


class OrientationTests(unittest.TestCase):
    def setUp(self):
        self.pose = Orientation()
        self.seq = 0

    def feed(self, count, z_rate, accel=(0, 0, 1)):
        for _ in range(count):
            self.seq += 1
            self.pose.update(self.seq, self.seq * 20, accel, (0, 0, z_rate))

    def yaw(self):
        w, x, y, z = self.pose.q
        return math.degrees(math.atan2(2*(w*z+x*y), 1-2*(y*y+z*z)))

    def test_rest_bias_step_does_not_accumulate_for_entire_minute(self):
        self.feed(80, 1)
        self.feed(3000, 1.5)
        self.assertTrue(self.pose.stationary)
        self.assertAlmostEqual(self.pose.bias[2], 1.5, places=3)
        self.assertLess(abs(self.yaw()), 4)

    def test_slow_turn_and_swing_are_retained(self):
        self.feed(80, 1)
        self.feed(500, 3)
        self.assertAlmostEqual(self.yaw(), 20)
        self.assertFalse(self.pose.stationary)
        self.feed(10, 151, accel=(.6, 0, .8))
        self.assertAlmostEqual(self.yaw(), 50)
        self.assertAlmostEqual(self.pose.bias[2], 1)
        self.assertAlmostEqual(self.pose.q[2], 0)

    def test_accelerometer_motion_blocks_bias_updates(self):
        self.feed(80, 1)
        for i in range(200):
            self.feed(1, 1.5, accel=((.08 if i % 2 else -.08), 0, 1))
        self.assertFalse(self.pose.stationary)
        self.assertEqual(self.pose.bias[2], 1)

    def test_duplicate_and_gap(self):
        self.feed(80, 1)
        old = self.pose.reference
        self.assertFalse(self.pose.update(self.seq, self.seq*20, (0, 0, 1), (0, 0, 1)))
        self.seq += 15
        self.feed(1, 1)
        self.assertIsNone(self.pose.q)
        self.assertNotEqual(self.pose.reference, old)
        self.feed(80, 1)
        self.assertIsNotNone(self.pose.q)

    def test_explicit_calibration_is_scoped_to_current_reference(self):
        state = LivePose("baton01")
        for i in range(80):
            state.update("baton01", i, i*20, (0, 0, 1), (0, 0, 3))
        packet = state.snapshot()
        self.assertEqual(packet["calibration"], 1)
        self.assertTrue(state.recalibrate(packet["reference"]))
        self.assertFalse(state.recalibrate(packet["reference"]))
        self.assertIsNone(state.snapshot()["q"])


if __name__ == "__main__":
    unittest.main()
