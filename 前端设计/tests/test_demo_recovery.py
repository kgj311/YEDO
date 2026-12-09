"""Single-baton demo regressions: one physical write lane and warm motion recovery."""
import asyncio
from pathlib import Path
import sys
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "duet"))
from gallery_stream import GalleryStream, SampleClock
from view_pose import LightLink, LivePose, listen_ble, receive_ble_session, select_mac_baton


def advertisement(address, name):
    return SimpleNamespace(address=address, name=name), SimpleNamespace(local_name=name)


class MacReconnectTests(unittest.IsolatedAsyncioTestCase):
    def test_only_select_unambiguous_new_baton_after_grace(self):
        old = advertisement("OLD", None)
        new = advertisement("NEW", "Baton-IMU")
        other = advertisement("OTHER", "Baton-IMU")
        unrelated = advertisement("SPEAKER", "Speaker")
        adverts = dict(new=new, unrelated=unrelated)
        self.assertIsNone(select_mac_baton(adverts, "OLD", False))
        self.assertIs(select_mac_baton(adverts, "OLD", True), new[0])
        adverts["other"] = other
        self.assertIsNone(select_mac_baton(adverts, "OLD", True))
        self.assertIsNone(select_mac_baton(adverts, None, True))
        adverts["old"] = old
        self.assertIs(select_mac_baton(adverts, "OLD", True), old[0])

    async def test_reacquire_changed_identifier_with_fresh_calibration(self):
        state = LivePose("Baton-IMU", continuous=True)
        old, new = advertisement("OLD", "Baton-IMU"), advertisement("NEW", "Baton-IMU")
        clock = SimpleNamespace(now=100.0)
        scans = iter([(0, old), (1, new), (16, new)])
        async def discover(**kwargs):
            step = next(scans, None)
            if step is None:
                raise asyncio.CancelledError
            delay, adv = step
            clock.now += delay
            return {adv[0].address: adv}
        class Client:
            def __init__(self, device, **kwargs):
                self.address = device.address
                self.services = SimpleNamespace(get_characteristic=lambda _: True)
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
        epochs = []
        centered = []
        async def receive(board, client):
            epochs.append(client.address)
            if client.address == "OLD":
                for seq in range(100):
                    clock.now += .02
                    board.update("Baton-IMU", seq, seq*20, (0,0,1), (0,0,0))
                centered.append(board.gesture.basis is not None)
                return
            centered.append(board.gesture.basis is not None or board.resume_state is not None)
            raise asyncio.CancelledError
        bleak = SimpleNamespace(BleakClient=Client, BleakScanner=SimpleNamespace(discover=discover))
        with (patch.dict(sys.modules, bleak=bleak), patch("view_pose.sys.platform", "darwin"),
              patch("view_pose.time", SimpleNamespace(monotonic=lambda: clock.now)),
              patch("view_pose.asyncio.sleep", new=AsyncMock()), patch("view_pose.receive_ble_session", receive)):
            with self.assertRaises(asyncio.CancelledError):
                await listen_ble(state, asyncio.Lock(), single=True)
        self.assertEqual(epochs, ["OLD", "NEW"])
        self.assertEqual(centered, [True, False])
        self.assertEqual(state.link, 2)


class LightingTests(unittest.IsolatedAsyncioTestCase):
    async def test_heartbeat_and_hit_share_one_write_lane(self):
        ops = []
        entered, release = asyncio.Event(), asyncio.Event()

        async def write(char, packet, response):
            op = packet[:1]
            ops.append(op)
            if op == b"P":
                entered.set()
                await release.wait()
            else:
                link.confirm(int.from_bytes(packet[2:], "little"), 1234)

        client = SimpleNamespace(is_connected=True, write_gatt_char=write)
        link = LightLink(client, "lamp")
        ping = asyncio.create_task(link.write(b"P", 0))
        await entered.wait()
        hit = asyncio.create_task(link.hit("stage", 1))
        await asyncio.sleep(0)
        self.assertTrue(link.write_lock.locked())
        self.assertEqual(ops, [b"P"])
        release.set()
        await ping
        self.assertEqual(await hit, 1234)
        self.assertEqual(await link.hit("stage", 1), 1234)
        self.assertEqual(ops, [b"P", b"H"])

    async def test_late_write_is_drained_before_retry(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def write(char, packet, response):
            calls.append(packet[:1])
            entered.set()
            await release.wait()
        link = LightLink(SimpleNamespace(is_connected=True, write_gatt_char=write), "lamp")
        ping = asyncio.create_task(link.write(b"P", 0))
        await entered.wait()
        with self.assertRaises(asyncio.TimeoutError):
            await ping
        with self.assertRaises(asyncio.TimeoutError):
            await link.write(b"H", 1)
        self.assertEqual(calls, [b"P"])
        release.set()
        await link.pending_write
        await link.write(b"P", 0)
        self.assertEqual(calls, [b"P", b"P"])

    async def test_lamp_error_does_not_unsubscribe_motion(self):
        state = LivePose("test", continuous=True)
        class Client:
            is_connected = True
            services = SimpleNamespace(get_characteristic=lambda _: "lamp")
            async def start_notify(self, char, callback):
                self.notify = callback
            writes = 0
            async def write_gatt_char(self, char, packet, response):
                self.writes += 1
                self.notify(None, struct.pack("<II", self.writes, self.writes*20)+bytes(12))
                if self.writes == 1:
                    raise OSError("lamp busy")
                self.is_connected = False
        client = Client()
        with patch("view_pose.asyncio.sleep", new=AsyncMock()):
            await asyncio.wait_for(receive_ble_session(state, client), 2)
        self.assertEqual(state.total, 2)
        self.assertEqual(client.writes, 2)
        self.assertIsNone(state.light)


class MotionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.stream = GalleryStream()
        self.board = LivePose("test", self.stream, continuous=True)
        self.host = 100
        self.seq = self.ms = 0
        clock = patch("view_pose.time.monotonic", side_effect=lambda: self.host)
        clock.start()
        self.addCleanup(clock.stop)
        self.board.status("online", True)
        for _ in range(100):
            self.sample(0)

    def sample(self, gz):
        self.host += .020
        self.seq += 1
        self.ms += 20
        self.board.update("test", self.seq, self.ms, (0, 0, 1), (0, 0, gz))

    def strokes(self, count):
        for i in range(count):
            for _ in range(16):
                self.sample(-170 if i % 2 else 170)

    def test_host_pause_at_65_then_keep_swinging(self):
        self.strokes(65)
        ref = self.board.filter.reference
        self.host += 2.625
        self.strokes(141)
        self.assertEqual(self.board.filter.reference, ref)
        self.assertGreaterEqual(self.board.gesture.serial, 205)
        self.assertLess(self.host*1000-self.stream.frames[-1]["t"], 120)

    def test_resume_after_real_reconnect_while_moving(self):
        self.strokes(65)
        ref = self.board.filter.reference
        basis = self.board.gesture.basis
        self.board.status("disconnected", False)
        self.host += 4.76
        self.seq += 238
        self.ms += 4760
        self.board.status("online", True)
        total = self.board.total
        self.board.update("test", self.seq-238, self.ms-4760, (0, 0, 1), (0, 0, 170))
        self.assertEqual(self.board.total, total)
        self.sample(170)
        self.assertNotEqual(self.board.filter.reference, ref)
        self.assertEqual(self.board.gesture.basis, basis)
        self.assertFalse(self.stream.frames[-1]["continuous"])
        self.assertIsNone(self.stream.frames[-1]["swing"])
        self.strokes(140)
        self.assertEqual(self.board.gesture.serial, 205)
        self.assertEqual(self.board.gesture.events[-1]["dir"], "R")

    def test_reboot_does_not_inherit_old_calibration(self):
        self.board.status("disconnected", False)
        self.board.status("online", True)
        self.seq = self.ms = 0
        self.sample(170)
        self.assertIsNone(self.board.gesture.basis)
        self.assertIsNone(self.board.filter.q)
        self.assertTrue(self.board.gesture.pending)

    def test_long_outage_requires_fresh_calibration(self):
        self.board.status("disconnected", False)
        self.host += 30
        self.ms += 30_000
        self.seq += 1500
        self.board.status("online", True)
        self.sample(170)
        self.assertIsNone(self.board.gesture.basis)
        self.assertTrue(self.board.gesture.pending)

    def test_same_link_gap_skips_missing_motion(self):
        self.strokes(65)
        basis = self.board.gesture.basis
        self.host += 2.625
        self.ms += 2625
        self.seq += 131
        self.sample(170)
        self.assertEqual(self.board.gesture.basis, basis)
        self.assertFalse(self.stream.frames[-1]["continuous"])
        self.assertIsNone(self.stream.frames[-1]["swing"])
        self.strokes(140)
        self.assertEqual(self.board.gesture.serial, 205)

    def test_buffered_samples_keep_original_times(self):
        clock = SampleClock()
        for ms in range(0, 2000, 20):
            clock.map(ms, 10000+ms)
        for i in range(70):
            ms = 2000+i*20
            self.assertEqual(clock.map(ms, 14000+i), 10000+ms)
        self.assertLess(clock.map(3400, 14071), 14071-120)


if __name__ == "__main__":
    unittest.main()
