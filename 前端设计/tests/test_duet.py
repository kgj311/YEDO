"""Regression tests for real BLE sample decoding, timing and dual-board isolation."""
import math
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "duet"))
from gallery_stream import GalleryStream, SampleClock
from gesture import MASK
from view_pose import DUET_ADDRESSES, LivePose, motion_notification


class DuetTests(unittest.TestCase):
    def test_board_clocks_with_jitter_and_wrap(self):
        a, b = SampleClock(), SampleClock()
        self.assertEqual(a.map(MASK - 10, 5000), 5000)
        self.assertEqual(b.map(80200, 5003), 5003)
        self.assertEqual(a.map(9, 5032), 5020)
        self.assertEqual(b.map(80220, 5028), 5023)
        self.assertEqual(a.map(29, 5040), 5040)

    def test_ble_frames_all_directions_and_reconnect(self):
        stream = GalleryStream()
        boards = [LivePose(d, stream) for d in DUET_ADDRESSES]
        for i, direction in enumerate(("R","UR","U","UL","L","DL","D","DR")):
            state = boards[i % 2]
            state.status("offline",False)
            old_reference = state.filter.reference
            state.status("test",True)
            self.assertNotEqual(old_reference,state.filter.reference)
            self.assertFalse(state.gesture.basis)
            # Real 20-byte wire records, including uint32 sample/time wrap.
            seq, ms = MASK-30, MASK-2200
            def sample(gy=0, gz=0):
                nonlocal seq, ms
                seq, ms = (seq+1) & MASK, (ms+20) & MASK
                payload = struct.pack("<II",seq,ms)+struct.pack(">6h",0,0,4096,0,round(gy*32.8),round(gz*32.8))
                motion_notification(state,state.device,payload)
                return payload
            for _ in range(90): sample()
            self.assertIsNotNone(state.filter.q)
            self.assertFalse(state.set_control(old_reference,"+X",True))
            self.assertTrue(state.set_control(state.filter.reference,"+X",True))
            for _ in range(22): sample()
            self.assertEqual(state.gesture.state,"CENTER")
            current = stream.serial
            a = math.radians(i*45)
            for _ in range(4):
                payload = sample(-390*math.sin(a),-390*math.cos(a))
            frames = list(stream.frames)[-(stream.serial-current):]
            hits = [f for f in frames if f["swing"]]
            self.assertEqual([(h["device"],h["swing"]["dir"]) for h in hits],[(state.device,direction)])
            self.assertLessEqual(hits[0]["swing"]["lag"],20)
            count = stream.serial
            motion_notification(state,state.device,payload)
            self.assertEqual(stream.serial,count)
            preview = list(state.gesture.events)
            self.assertEqual([h["dir"] for h in preview],[] if i%2 else [direction])
            state.status("offline",False)
            self.assertIsNone(state.gesture.angles)


if __name__ == "__main__":
    unittest.main()
