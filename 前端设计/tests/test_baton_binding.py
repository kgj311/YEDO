"""A third physical baton can replace or exchange either logical seat."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "duet"))
from baton_binding import BatonBindings
from view_pose import LivePose, listen_ble_boards


class BindingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "seats.json"
        self.states = [LivePose("seat-A", continuous=True), LivePose("seat-B", continuous=True)]
        self.manager = BatonBindings(self.states, self.path, {}, lambda _: None)
        self.manager.scan_lock = asyncio.Lock()
        self.manager.apply = AsyncMock()
        self.devices = {p: SimpleNamespace(name="Baton-IMU", address=p) for p in ("ONE", "TWO", "THREE")}
        self.manager.devices = {p: (d, -48) for p, d in self.devices.items()}

    async def test_scan_coalesces_filters_and_includes_connected_nonadvertiser(self):
        self.states[0].peer, self.states[0].connected = "THREE", True
        adv = SimpleNamespace(local_name="Baton-IMU", rssi=-60, service_uuids=[])
        seen = {p: (self.devices[p], adv) for p in ("ONE", "TWO")}
        seen["HEADSET"] = (SimpleNamespace(address="HEADSET", name="Headset"),
                            SimpleNamespace(local_name="Headset", rssi=-42, service_uuids=[]))
        discover = AsyncMock(return_value=seen)
        with patch.dict(sys.modules, bleak=SimpleNamespace(BleakScanner=SimpleNamespace(discover=discover))), patch("sys.platform", "win32"):
            first, second = await asyncio.gather(self.manager.scan(), self.manager.scan())
        discover.assert_awaited_once()
        self.assertEqual(first, second)
        self.assertEqual({d["id"] for d in first["devices"]}, set(self.devices))
        self.assertEqual(self.manager.targets, {})

    async def test_exchange_persist_and_stale_page(self):
        self.states[0].peer, self.states[1].peer = "ONE", "TWO"
        await self.manager.bind("A", "THREE", 0)
        await self.manager.bind("B", "THREE", 1)
        self.assertEqual(self.manager.targets, {"A": "TWO", "B": "THREE"})
        with self.assertRaises(ValueError):
            await self.manager.bind("A", "ONE", 1)
        with self.assertRaises(ValueError):
            await self.manager.bind("A", "HEADSET", 2)
        fresh = BatonBindings(self.states, self.path, {}, lambda _: None)
        self.assertEqual(fresh.targets, self.manager.targets)

    async def test_replacing_seat_keeps_peer_worker_and_reconnects_selected_device(self):
        self.manager.targets = {"A":"ONE", "B":"TWO"}
        joins = asyncio.Event()
        visits = []
        class Client:
            def __init__(_, device, **kwargs):
                _.device = device
                _.services = SimpleNamespace(get_characteristic=lambda uuid: True)
            async def __aenter__(_): return _
            async def __aexit__(_, *args): pass
        async def receive(state, client):
            visits.append((state.device, client.device.address))
            joins.set()
            await asyncio.Future()
        async def wait_for(count):
            while len(visits) < count:
                joins.clear()
                await asyncio.wait_for(joins.wait(), 2)
        with patch.dict(sys.modules, bleak=SimpleNamespace(BleakClient=Client,BleakScanner=object())), patch("view_pose.receive_ble_session", receive):
            task = asyncio.create_task(listen_ble_boards(self.states, True, guest=True, bindings=self.manager))
            try:
                await wait_for(2)
                ref = self.states[1].filter.reference
                await self.manager.bind("A", "THREE", 0)
                await wait_for(3)
                self.assertEqual(visits, [("seat-A","ONE"),("seat-B","TWO"),("seat-A","THREE")])
                self.assertEqual(ref, self.states[1].filter.reference)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
