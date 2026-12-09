"""Discovery and explicit A/B assignments, owned by the receiver's BLE event loop."""
import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

MOTION_SERVICE = "ca8bc5ba-7b8b-4d84-95b7-5627dea40001"


def settings_file(profile):
    if sys.platform == "darwin":
        root = Path.home() / "Library/Application Support"
    elif sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return root / "弧拍" / f"指挥棒绑定-{profile}.json"


def mac_peripherals(known):
    """Include connected batons that no longer advertise on this Mac."""
    from bleak.backends.corebluetooth.CentralManagerDelegate import CentralManagerDelegate
    from bleak.backends.device import BLEDevice
    from CoreBluetooth import CBUUID
    from Foundation import NSUUID

    async def retrieve():
        manager = CentralManagerDelegate()
        await manager.wait_until_ready()
        central = manager.central_manager
        devices = list(central.retrieveConnectedPeripheralsWithServices_([CBUUID.UUIDWithString_(MOTION_SERVICE)]))
        ids = [NSUUID.alloc().initWithUUIDString_(key) for key in known if key and len(key) == 36]
        if ids:
            devices.extend(p for p in central.retrievePeripheralsWithIdentifiers_(ids) if p.state() == 2)
        return [BLEDevice(str(p.identifier().UUIDString()).upper(), p.name(), (p, manager)) for p in devices]
    return retrieve()


class BatonBindings:
    def __init__(self, states, path, labels, physical_address):
        self.states, self.path, self.labels = states, path, labels
        self.physical_address = physical_address
        self.targets = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.devices = {}
        self.scan_task = None
        self.loop = None
        self.apply = None
        self.revision = 0
        self.change_lock = asyncio.Lock()

    def owner(self, index):
        key = "AB"[index]
        if key in self.targets:
            return self.targets[key]
        return self.states[index].peer

    def snapshot(self):
        rows = {}
        for peer, (device, rssi) in self.devices.items():
            mac = self.physical_address(device) if sys.platform == "darwin" else peer
            rows[peer] = dict(id=peer, name=device.name or "Baton-IMU", rssi=rssi, seen=True,
                              label=self.labels.get(peer) or self.labels.get(mac), address=mac)
        seats = {}
        for index, state in enumerate(self.states):
            seat = "AB"[index]
            peer = self.owner(index)
            seats[seat] = peer
            if peer:
                rows.setdefault(peer, dict(id=peer, name="Baton-IMU", label=self.labels.get(peer)))
            if state.connected and state.peer:
                row = rows.setdefault(state.peer, dict(id=state.peer, name="Baton-IMU", label=self.labels.get(state.peer)))
                row["online"] = True
        return dict(seats=seats, fixed={s: bool(self.targets.get(s)) for s in seats}, devices=list(rows.values()), revision=self.revision)

    async def scan(self):
        if self.scan_task is None or self.scan_task.done():
            self.scan_task = asyncio.create_task(self._scan())
        await asyncio.shield(self.scan_task)
        return self.snapshot()

    async def _scan(self):
        from bleak import BleakScanner

        async with self.scan_lock:
            found = await asyncio.wait_for(BleakScanner.discover(timeout=3, return_adv=True), 8)
            available = {}
            for device, advert in found.values():
                peer = device.address.upper()
                name = (advert.local_name or device.name or "").casefold()
                if (name.startswith("baton-imu") or MOTION_SERVICE in [s.lower() for s in advert.service_uuids]
                        or peer in self.labels or peer in self.targets.values()):
                    available[peer] = device, advert.rssi
            if sys.platform == "darwin":
                known = set(self.labels) | set(self.targets.values()) | {s.peer for s in self.states}
                for device in await mac_peripherals(known):
                    available.setdefault(device.address.upper(), (device, None))
            self.devices = available

    async def bind(self, seat, peer, revision):
        async with self.change_lock:
            return await self._bind(seat, peer, revision)

    async def _bind(self, seat, peer, revision):
        if seat not in ("A", "B") or not isinstance(peer, str):
            raise ValueError("请选择一支指挥棒和席位")
        if revision != self.revision:
            raise ValueError("席位已更新，请重新检索后选择")
        if peer not in {row["id"] for row in self.snapshot()["devices"]}:
            raise ValueError("这支棒尚未检索到，请重新检索")
        index = "AB".index(seat)
        other = 1-index
        before = [self.owner(i) for i in range(2)]
        updated = {**self.targets, seat: peer}
        if before[other] == peer:
            updated["AB"[other]] = before[index] or ""  # Move, or exchange both occupied seats.
        if updated != self.targets:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False) as out:
                temp = Path(out.name)
                json.dump(updated, out, ensure_ascii=False)
            try:
                os.replace(temp, self.path)
            finally:
                temp.unlink(missing_ok=True)
            self.targets = updated
            self.revision += 1
        await self.apply()
        return self.snapshot()
