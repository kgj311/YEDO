import math
import struct
import unittest

from gesture import Gesture, MASK
from view_pose import LivePose, motion_notification


def pointing(x, y):
    # Body +X at neutral, player-right is world -Y, player-up is world +Z.
    side, up = -math.tan(math.radians(x)), math.tan(math.radians(y))
    length = math.hypot(1, side, up)
    w = math.sqrt((1 + 1/length) / 2)
    return w, 0, -up/(length*2*w), side/(length*2*w)


class GestureTests(unittest.TestCase):
    def setUp(self):
        self.g = Gesture()
        self.ms = 0
        self.g.request_center()
        self.hold(16)

    def pose(self, x=0, y=0, **kwargs):
        self.ms = (self.ms + 20) & MASK
        self.g.update(self.ms, pointing(x, y), **{"stationary": False, **kwargs})

    def hold(self, n=8):
        for _ in range(n):
            self.pose(stationary=True)

    def test_four_directions_interpolation_and_no_return_hits(self):
        for count, (x, y, direction) in enumerate(((1,0,"R"),(0,1,"U"),(-1,0,"L"),(0,-1,"D")), 1):
            self.pose(18*x, 18*y)
            before = self.ms
            self.pose(26*x, 26*y)
            self.assertEqual(self.g.events[-1], dict(type="swing", seq=count,
                             devMs=before+10, dir=direction, speedDps=400))
            self.pose(35*x, 35*y)
            self.pose(17*x, 17*y)
            self.hold()
            self.assertEqual(len(self.g.events), count)

    def test_slow_drift_diagonal_twist_and_waiting_outside(self):
        for i in range(140):
            self.pose(i*.2, 0)
        self.assertEqual(self.g.state, "LOCKED")
        self.pose(19, 0)
        self.pose(30, 0)
        self.hold()
        self.pose(18, 18)
        self.assertEqual(self.g.state, "LOCKED")
        self.assertFalse(self.g.events)
        self.hold()
        for i in range(60):
            self.ms += 20
            self.g.update(self.ms, (math.cos(i/10), math.sin(i/10), 0, 0), False)
        self.assertEqual(self.g.state, "CENTER")
        self.assertFalse(self.g.events)

    def test_button_stability_tilt_and_axis(self):
        self.g.request_center()
        self.hold(5)
        self.pose(25, 0)
        self.assertTrue(self.g.pending)
        for _ in range(16):
            self.pose(25, 0, stationary=True, held=True)
        self.assertTrue(self.g.pending)
        for _ in range(16):
            self.pose(25, 0, stationary=True)
        self.assertAlmostEqual(self.g.angles[0], 0)
        self.assertFalse(self.g.events)
        self.g = Gesture("+Z")
        self.g.request_center()
        self.hold(25)
        self.assertTrue(self.g.pending)

    def test_gaps_and_time_wrap(self):
        self.pose(18)
        self.pose(27, consecutive=False)
        self.assertFalse(self.g.events)
        self.ms = MASK-99
        self.hold(4)
        self.pose(18)
        self.pose(26)
        self.assertEqual(self.g.events[-1]["devMs"], 10)

    def test_wire_button_retries_and_reconnection(self):
        board = LivePose("01")
        def button(pressed, releases, ms):
            motion_notification(board, "01", struct.pack("<BBBBI", 66, 1, pressed, releases, ms))
        def sample(seq):
            motion_notification(board, "01", struct.pack("<II", seq, 20*seq) +
                                struct.pack(">6h", 0, 0, 4096, 0, 0, 0))
        button(0, 4, 0)
        for i in range(101):
            sample(i)
        self.assertFalse(board.gesture.pending)
        button(1, 4, 2001)
        button(0, 5, 2040)
        for i in range(103, 121):
            sample(i)
            button(0, 5, i*20)
        self.assertTrue(board.snapshot()["gesture"]["centered"])
        button(1, 4, 2001)
        self.assertFalse(board.held)
        sample(136)
        self.assertFalse(board.snapshot()["gesture"]["centered"])
        board.status("reconnect", True)
        button(0, 8, 5)
        self.assertFalse(board.gesture.pending)
        self.assertFalse(board.gesture.events)

    def test_sixty_seconds_with_changing_gyro_bias(self):
        board = LivePose("01")
        for i in range(100):
            board.update("01", i, i*20, (0,0,1), (0,0,1))
        self.assertTrue(board.set_control(board.filter.reference, "+X", True))
        for i in range(100, 3115):
            bias = 1 if i<115 else 1.5
            board.update("01", i, i*20, (0,0,1), (0,0,bias))
        self.assertFalse(board.gesture.events)
        self.assertEqual(board.gesture.state, "CENTER")
        self.assertLess(abs(board.gesture.angles[0]), 4)
