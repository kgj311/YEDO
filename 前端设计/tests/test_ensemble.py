"""Two simultaneous BLE registrations must own distinct physical peripherals."""
import asyncio
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "duet"))
from view_pose import DUET_ADDRESSES, LivePose, listen_ble_boards, select_mac_baton


class EnsemblePairingTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_named_advertisements_are_reserved_separately(self):
        devices = [SimpleNamespace(address=address, name="Baton-IMU") for address in ("A1", "B2")]
        async def discover(**kwargs):
            return {d.address: (d, SimpleNamespace(local_name=d.name)) for d in devices}
        class Client:
            def __init__(self, device, **kwargs):
                self.device = device
                self.services = SimpleNamespace(get_characteristic=lambda uuid: True)
            async def __aenter__(self):
                # Both scans can finish before either native connection succeeds.
                await asyncio.sleep(.02)
                return self
            async def __aexit__(self, *args):
                pass
        owners = {}
        ready = asyncio.Event()
        async def receive(state, client):
            owners[state.device] = client.device.address
            if len(owners) == 2:
                ready.set()
            await asyncio.Future()
        boards = [LivePose("lead", continuous=True), LivePose("bass", continuous=True)]
        join = threading.Event()
        join.set()
        bleak = SimpleNamespace(BleakScanner=SimpleNamespace(discover=discover), BleakClient=Client)
        with (patch.dict(sys.modules, bleak=bleak), patch("view_pose.sys.platform", "darwin"),
              patch("view_pose.receive_ble_session", receive)):
            task = asyncio.create_task(listen_ble_boards(boards, True, join))
            try:
                await asyncio.wait_for(ready.wait(), 2)
                self.assertEqual(owners, {"lead":"A1","bass":"B2"})
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    def test_registered_seat_wins_over_an_unrelated_named_baton(self):
        def advertisement(host_id, mac):
            central = SimpleNamespace(retrieveAddressForPeripheral_=lambda _: bytes.fromhex(mac.replace(":", "")))
            device = SimpleNamespace(address=host_id, name="Baton-IMU",
                                     details=(object(), SimpleNamespace(central_manager=central)))
            return device, SimpleNamespace(local_name=device.name)
        adverts = dict(spare=advertisement("1", "00:11:22:33:44:55"),
                       b=advertisement("2", DUET_ADDRESSES[1]), a=advertisement("3", DUET_ADDRESSES[0]))
        for slot, key in enumerate(("a", "b")):
            self.assertIs(select_mac_baton(adverts, None, True, True, slot), adverts[key][0])
        self.assertIsNone(select_mac_baton({"b": adverts["b"]}, None, True, True, 0))
        self.assertIsNone(select_mac_baton({"spare": adverts["spare"]}, None, True, True, 0, "3"))
        self.assertIs(select_mac_baton(adverts, None, True, True, 0, "OLD-UUID"), adverts["a"][0])

    async def test_retry_replaces_stalled_offline_scan_without_touching_live_peer(self):
        a = SimpleNamespace(address="A1", name="Baton-IMU")
        b = SimpleNamespace(address="B2", name="Baton-IMU")
        boards = [LivePose("A", continuous=True), LivePose("B", continuous=True)]
        join, retry = threading.Event(), threading.Event()
        join.set()
        stalled, b_live, a_back = asyncio.Event(), asyncio.Event(), asyncio.Event()
        a_sessions, b_sessions = [], []
        async def discover(**kwargs):
            if b_sessions and len(a_sessions) == 1 and not stalled.is_set():
                stalled.set()
                await asyncio.Future()
            return {d.address: (d, SimpleNamespace(local_name=d.name)) for d in (a, b)}

        class Client:
            def __init__(self, device, **kwargs):
                self.device = device
                self.services = SimpleNamespace(get_characteristic=lambda uuid: True)
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass

        async def receive(state, client):
            if state is boards[0]:
                a_sessions.append(client.device.address)
                if len(a_sessions) == 1:
                    await b_live.wait()
                    return
                a_back.set()
            else:
                b_sessions.append(client.device.address)
                b_live.set()
            await asyncio.Future()

        bleak = SimpleNamespace(BleakScanner=SimpleNamespace(discover=discover), BleakClient=Client)
        with (patch.dict(sys.modules, bleak=bleak), patch("view_pose.sys.platform", "darwin"),
              patch("view_pose.receive_ble_session", receive)):
            service = asyncio.create_task(listen_ble_boards(boards, True, join, retry))
            try:
                await asyncio.wait_for(stalled.wait(), 2)
                original_reference = boards[1].filter.reference
                self.assertFalse(boards[0].connected)
                retry.set()
                await asyncio.wait_for(a_back.wait(), 2)
                retry.set()
                await asyncio.sleep(.3)
                self.assertEqual(a_sessions, ["A1", "A1"])
                self.assertEqual(b_sessions, ["B2"])
                self.assertEqual(boards[1].link, 1)
                self.assertEqual(boards[1].filter.reference, original_reference)
            finally:
                service.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await service
