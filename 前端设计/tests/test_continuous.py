import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "duet"))
from gesture import ContinuousGesture, MASK
from orientation import HandheldOrientation, Orientation


class ContinuousTests(unittest.TestCase):
    def setUp(self):
        self.g = ContinuousGesture()
        self.ms = MASK-360
        self.hits = []
        for _ in range(15):
            self.pose(0)

    def pose(self, yaw, pitch=0, stationary=True, **flags):
        self.ms = (self.ms + 20) & MASK
        a, b = math.radians(-yaw)/2, math.radians(-pitch)/2
        q = (math.cos(a)*math.cos(b), -math.sin(a)*math.sin(b),
             math.cos(a)*math.sin(b), math.sin(a)*math.cos(b))
        self.g.update(self.ms, q, stationary, **flags)
        if self.g.gallery_swing:
            self.hits.append(self.g.gallery_swing)

    def test_continuous_away_from_center(self):
        self.assertEqual(self.g.state, "READY")
        for y in list(range(4, 61, 4))+list(range(56, 31, -4))+list(range(36, 61, 4))+list(range(56,31,-4)):
            self.pose(y)
        self.assertEqual([h["dir"] for h in self.hits], ["R","L","R","L"])
        self.assertAlmostEqual(self.hits[1]["origin"][0], 60)
        self.assertTrue(all(0 <= h["lag"] <= 20 for h in self.hits))

    def test_pause_small_jitter_and_same_direction(self):
        for y in list(range(3,31,3))+[30,30.1,29.9,30]*6+list(range(33,52,3)):
            self.pose(y)
        self.assertEqual([h["dir"] for h in self.hits], ["R","R"])

    def test_wide_arc_gap_and_manual_recenter(self):
        for y in range(5,206,5): self.pose(y)
        for y in range(200,169,-5): self.pose(y)
        self.assertEqual([h["dir"] for h in self.hits], ["R","L"])
        self.pose(10, consecutive=False)
        self.g.request_center()
        for _ in range(14): self.pose(10)
        self.assertEqual(self.g.state, "READY")
        self.assertEqual(len(self.hits), 2)
        self.assertEqual(len(self.g.events), 0)

    def test_handheld_heading_is_relative_to_the_screen(self):
        # Hold +X toward a screen at an arbitrary heading, keeping +Z up.
        self.g.request_center()
        for _ in range(16): self.pose(73)
        self.assertTrue(self.g.basis)
        self.assertAlmostEqual(self.g.angles[0], 0)
        for yaw in range(76, 99, 3): self.pose(yaw)
        for pitch in range(3, 28, 3): self.pose(97, pitch)
        self.assertEqual([h["dir"] for h in self.hits], ["R", "U"])

    def test_hand_wobble_centers_on_mean_without_stationary_flag(self):
        self.g.request_center()
        self.ms = MASK-110
        for yaw in [67,71,75,79,75,71]*2+[67]:
            self.pose(yaw, stationary=False)
        self.assertEqual(self.g.state, "READY")
        forward = self.g.basis[0]
        self.assertAlmostEqual(-math.degrees(math.atan2(forward[1],forward[0])), 73, delta=1)
        self.assertFalse(self.hits)

    def test_moving_stroke_and_gap_require_a_fresh_direction_window(self):
        self.g.request_center()
        for yaw in range(0,100,4):
            self.pose(yaw, stationary=False)
        self.assertTrue(self.g.pending)
        for _ in range(8): self.pose(100,stationary=False)
        self.pose(100,stationary=False,consecutive=False)
        for _ in range(8): self.pose(100,stationary=False)
        self.assertTrue(self.g.pending)
        for _ in range(5): self.pose(100,stationary=False)
        self.assertEqual(self.g.state, "READY")
        self.assertFalse(self.hits)

    def test_handheld_cold_start_keeps_motion_out_of_gyro_bias(self):
        hand, dual = HandheldOrientation(), Orientation()
        for i in range(42):
            accel = (.04*math.sin(i), .07*math.cos(i), 1)
            gyro = (12*math.sin(i), 14*math.cos(i), 7)
            for f in (hand,dual): f.update(i,i*20,accel,gyro)
        self.assertIsNotNone(hand.q)
        self.assertFalse(hand.bias_ready)
        self.assertIsNone(dual.q)
        for i in range(42,145): hand.update(i,i*20,(0,0,1),(1,2,-1))
        self.assertTrue(hand.bias_ready)
        self.assertEqual(hand.bias,(1,2,-1))

    def test_eight_screen_directions(self):
        for i, expected in enumerate(("R","UR","U","UL","L","DL","D","DR")):
            with self.subTest(expected):
                self.setUp()
                angle = math.radians(i*45)
                for r in range(3,25,3): self.pose(r*math.cos(angle),r*math.sin(angle))
                self.assertEqual([h["dir"] for h in self.hits], [expected])


if __name__ == "__main__":
    unittest.main()
