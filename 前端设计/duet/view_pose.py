"""Serve the live baton view on localhost. Input: T5 BLE, USB serial or ESP32 UDP."""
import argparse
import asyncio
import json
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4

from baton_binding import BatonBindings, settings_file
from gallery_stream import GalleryStream, SampleClock, VERSION, monotonic_ms
from gesture import AXES, MASK, ContinuousGesture, Gesture
from orientation import HandheldOrientation, Orientation
from receive import decode_sample


SAMPLE_UUID = "ca8bc5ba-7b8b-4d84-95b7-5627dea40002"
LIGHT_UUID = "ca8bc5ba-7b8b-4d84-95b7-5627dea40003"
GUEST_ADDRESS = "D0:82:EB:A6:95:E9"
GUEST_MACOS_ID = "802E0FD3-19E9-73E1-5B49-5F001EF6EFFE"
GUEST_PATH = "/single-gallery?players=1&playMode=free#lowy-concert-hall"
DUET_ADDRESSES = ("BC:35:1E:41:24:A1", "00:33:7A:CD:58:EB")
PAGE = Path(__file__).with_name("pose.html")
HANDHELD_RESUME_MS = 15_000
MOTION_TIMEOUT = 6.0

class LightLink:
    """One BLE connection. Serialize patterns and keep retries on the same wire ID."""
    def __init__(self, client, characteristic):
        self.client, self.characteristic = client, characteristic
        self.loop = asyncio.get_running_loop()
        self.epoch = uuid4().hex
        self.lock = asyncio.Lock()
        self.write_lock = asyncio.Lock()
        self.pending_write = None
        self.closed = False
        self.latest = {}
        self.wire_id = 0
        self.active = None

    async def write(self, op, number):
        packet = struct.pack("<cBI", op, 1, number)
        async with self.write_lock:
            if self.closed or not self.client.is_connected:
                raise ConnectionError("灯效连接已关闭")
            # A native write can still be pending after its caller times out.
            # CoreBluetooth has one response slot per characteristic.
            if self.pending_write is not None and not self.pending_write.done():
                raise asyncio.TimeoutError("上一次灯效写入仍在等待蓝牙回执")
            task = asyncio.create_task(self.client.write_gatt_char(self.characteristic, packet, response=True))
            self.pending_write = task
            task.add_done_callback(self.write_finished)
            await asyncio.wait_for(asyncio.shield(task), 1.2)

    def write_finished(self, task):
        if self.pending_write is task:
            self.pending_write = None
        if not task.cancelled():
            task.exception()  # Observe a late failure even if the HTTP caller left.

    def close(self):
        self.closed = True
        if self.pending_write is not None:
            self.pending_write.cancel()
        if self.active is not None and not self.active.done():
            self.active.cancel()

    def confirm(self, number, ms):
        if self.active and number == self.wire_id and not self.active.done():
            self.active.set_result(ms)

    async def hit(self, session, seq):
        async with self.lock:
            if not self.client.is_connected:
                raise ConnectionError
            previous = self.latest.get(session)
            if previous:
                if seq < previous[0]:
                    raise ValueError("old event")
                if seq == previous[0] and previous[2] is not None:
                    return previous[2]
            # A timed-out write may have reached the board. Reuse its ID on retry.
            if not previous or seq != previous[0]:
                self.wire_id += 1
                self.latest[session] = (seq, self.wire_id, None)
            elif previous[1] != self.wire_id:
                raise ValueError("superseded event")
            self.active = self.loop.create_future()
            try:
                for attempt in range(2):
                    await self.write(b"H", self.wire_id)
                    try:
                        ms = await asyncio.wait_for(asyncio.shield(self.active), .85)
                        self.latest[session] = (seq, self.wire_id, ms)
                        return ms
                    except asyncio.TimeoutError:
                        if attempt:
                            raise
            finally:
                self.active.cancel()
                self.active = None


class LivePose:
    def __init__(self, address, stream=None, continuous=False):
        self.stream = stream
        self.clock = SampleClock()
        self.sim_motion = None
        self.lock = threading.Lock()
        self.device = address
        self.peer = None  # Last verified peripheral; survives an offline worker restart.
        self.filter = HandheldOrientation() if continuous else Orientation()
        self.seen = 0
        self.message = "等待传感器"
        self.raw = None
        self.total = 0
        self.connected = None
        self.link = 0
        self.gesture = ContinuousGesture() if continuous else Gesture()
        self.continuous = continuous
        self.resume_state = None
        self.button_ms = None
        self.button_count = None
        self.held = False
        self.light = None

    def reset_pose(self, remember=False):
        if not remember:
            self.resume_state = None
        elif self.continuous and self.gesture.basis and self.filter.q and not self.held:
            self.resume_state = (self.seen, self.filter, self.gesture.basis, self.clock)
        self.clock = SampleClock()
        self.filter = type(self.filter)()
        self.gesture.clear_center()
        self.raw = None
        self.seen = 0

    def resume_handheld(self, seq, ms, now):
        seen, old, basis, clock = self.resume_state
        self.resume_state = None
        # The BLE listener pins the board. Its two uint32 counters must also
        # continue across the interruption; a reboot needs fresh calibration.
        if (1000*(now-seen) > HANDHELD_RESUME_MS or not 0 < ((ms-old.last_ms) & MASK) <= HANDHELD_RESUME_MS
                or not 0 < ((seq-old.last_seq) & MASK) < 0x80000000):
            return
        self.filter.q = old.q
        self.filter.bias, self.filter.bias_ready = old.bias, old.bias_ready
        self.gesture.basis, self.gesture.pending = basis, False
        self.clock = clock
        # The fresh filter has no previous sample to integrate across the gap.
        # The first observation seeds a new stroke, without emitting a hit.

    def update(self, device, seq, ms, accel, gyro):
        with self.lock:
            if self.device and device != self.device:
                return
            self.device = device
            now = time.monotonic()
            host_age = now - self.seen if self.seen else 0
            host_gap = host_age >= .8
            old_seq, old_ms = self.filter.last_seq, self.filter.last_ms
            prior = self.resume_state[1] if self.resume_state is not None else self.filter
            if (seq, ms) == (prior.last_seq, prior.last_ms):
                return
            step = (seq-old_seq) & MASK if old_seq is not None else 0
            elapsed = (ms-old_ms) & MASK if old_ms is not None else 0
            sequential = step == 1 and 0 < elapsed <= 60
            device_gap = 0 < step < 0x80000000 and 250 < elapsed < 0x80000000
            if self.continuous and (device_gap or (host_gap and not sequential) or host_age*1000 > HANDHELD_RESUME_MS):
                self.reset_pose(remember=True)
                sequential = False
            elif host_gap and not self.continuous:
                self.reset_pose()
                sequential = False
            if self.resume_state is not None:
                self.resume_handheld(seq, ms, now)
            reference = self.filter.reference
            if not self.filter.update(seq, ms, accel, gyro):
                return
            if reference != self.filter.reference:
                self.clock = SampleClock()
                self.gesture.clear_center()
            consecutive = sequential and not host_gap
            self.gesture.update(ms, self.filter.q, self.filter.stationary, consecutive, self.held)
            self.raw = (accel, gyro)
            self.total += 1
            self.seen = now
            self.emit_gallery(seq, ms, now, consecutive)

    def emit_gallery(self, seq, ms, now, consecutive):
        if self.stream is None:
            return
        stamp = self.clock.map(ms, now * 1000)
        self.stream.publish(dict(device=self.device, reference=self.filter.reference, seq=seq,
                                 t=round(stamp, 2), angles=self.gesture.angles,
                                 continuous=consecutive, swing=self.gesture.gallery_swing,
                                 light=self.light.epoch if self.light else None))

    def button(self, held, releases, ms):
        with self.lock:
            if self.button_ms is not None and not 0 < ((ms-self.button_ms) & MASK) < 0x80000000:
                return
            previous_count = self.button_count
            if held and not self.held:
                self.resume_state = None
                self.gesture.disarm()
                self.gesture.steady_since = None
            if not held and previous_count is not None and releases != previous_count:
                self.resume_state = None
                self.gesture.request_center()
            self.held, self.button_count, self.button_ms = held, releases, ms

    def status(self, message, connected=None):
        with self.lock:
            if (message, connected) == (self.message, self.connected):
                return
            if connected and not self.connected:
                if self.resume_state is None:
                    self.reset_pose()
                self.held = False
                self.button_count = self.button_ms = None
                self.link += 1
            elif connected is False and self.connected:
                if self.continuous:
                    self.reset_pose(remember=True)
                else:
                    self.gesture.clear_center()
            self.message = message
            self.connected = connected
        print(self.device or "", message, flush=True)

    def snapshot(self):
        with self.lock:
            age = time.monotonic() - self.seen if self.seen else None
            f = self.filter
            return dict(device=self.device, peer=self.peer, age=age, q=f.q, total=self.total,
                        seq=f.last_seq, ms=f.last_ms, hz=f.rate, raw=self.raw,
                        calibration=1 if f.q is not None else min(1, f.still_ms / 1500),
                        gyroBias=f.bias if f.q is not None else None, stationary=f.stationary,
                        reference=f.reference, message=self.message,
                        connected=self.connected, link=self.link, gesture=self.gesture.snapshot(),
                        centerButton=self.held if self.button_ms is not None else None,
                        lightLink=self.light.epoch if self.light is not None else None)

    def recalibrate(self, reference):
        with self.lock:
            if (self.filter.reference != reference or self.connected is False or
                    not self.seen or time.monotonic() - self.seen >= .8):
                return False
            self.reset_pose()
            return True

    def set_control(self, reference, axis, center):
        with self.lock:
            if (not isinstance(axis, str) or axis not in AXES or self.filter.reference != reference or
                    self.connected is False or not self.seen or time.monotonic()-self.seen >= .8):
                return False
            if self.gesture.axis != axis:
                self.gesture.clear_center()
                self.gesture.axis = axis
            if center:
                self.gesture.request_center()
            return True


def motion_notification(state, address, payload):
    if len(payload) == 8 and payload[:2] == b"B\x01" and payload[2] in (0, 1):
        state.button(bool(payload[2]), payload[3], struct.unpack_from("<I", payload, 4)[0])
    elif len(payload) == 20:
        seq, ms = struct.unpack_from("<II", payload)
        axes = struct.unpack_from(">6h", payload, 8)
        state.update(address, seq, ms, tuple(v/4096 for v in axes[:3]),
                     tuple(v/32.8 for v in axes[3:]))


async def receive_ble_session(state, client):
    light = None
    last_motion = 0.0

    def sample(_, payload):
        nonlocal last_motion
        if light and len(payload) == 10 and payload[:2] == b"L\x01":
            light.confirm(*struct.unpack_from("<II", payload, 2))
        else:
            if len(payload) == 20:
                last_motion = time.monotonic()
            motion_notification(state, state.device, payload)

    await client.start_notify(SAMPLE_UUID, sample)
    last_motion = time.monotonic()
    characteristic = client.services.get_characteristic(LIGHT_UUID)
    if characteristic:
        light = LightLink(client, characteristic)
    try:
        while client.is_connected:
            if time.monotonic() - last_motion > MOTION_TIMEOUT:
                raise ConnectionError("六轴通知超时")
            if light:
                try:
                    await light.write(b"P", 0)
                    available = light
                except Exception:
                    # The optional lamp can fail while motion notifications are healthy.
                    available = None
                with state.lock:
                    state.light = available
            await asyncio.sleep(1)
    finally:
        if light:
            light.close()
        with state.lock:
            state.light = None


def mac_wire_address(device):
    # Bleak normally exposes a host UUID. Use the same optional CoreBluetooth
    # lookup as its use_bdaddr mode, retaining the real BLEDevice for GATT.
    try:
        peripheral, manager = device.details
        raw = manager.central_manager.retrieveAddressForPeripheral_(peripheral)
        if raw is not None:
            return memoryview(raw).tobytes().hex(":").upper()
    except (AttributeError, TypeError, ValueError):
        pass
    return None


def mac_seat_bindings():
    file = Path.home() / "Library/Application Support/弧拍/蓝牙席位.json"
    try:
        saved = json.loads(file.read_text(encoding="utf-8"))
        return tuple(str(UUID(saved[address])).upper() if address in saved else None for address in DUET_ADDRESSES)
    except FileNotFoundError:
        return (None, None)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"蓝牙席位文件无效，请检查 {file}") from exc


def select_mac_baton(advertisements, pinned, allow_new, choose_first=False, slot=None, bound_peer=None):
    # CoreBluetooth can assign a new identifier after the baton loses power.
    # Prefer the established peer even when its current advertisement has no name.
    candidates = []
    registered = None
    for device, adv in advertisements.values():
        if device.address.upper() in (pinned, bound_peer):
            return device
        if (adv.local_name or device.name) == "Baton-IMU":
            if slot is not None:
                physical = mac_wire_address(device)
                if physical == DUET_ADDRESSES[slot]:
                    registered = device
                if physical in DUET_ADDRESSES:
                    continue
            candidates.append(device)
    if registered is not None:
        return registered
    if bound_peer is None and allow_new and candidates and (len(candidates) == 1 or choose_first):
        return min(candidates, key=lambda device: device.address.upper())
    return None


async def find_guest_baton():
    from bleak import BleakScanner
    if sys.platform != "darwin":
        return await BleakScanner.find_device_by_address(GUEST_ADDRESS, timeout=4)

    from bleak.backends.corebluetooth.CentralManagerDelegate import CentralManagerDelegate
    from bleak.backends.device import BLEDevice
    from Foundation import NSUUID

    # On a new Mac, resolve the physical board in this computer’s own BLE namespace.
    device = await BleakScanner.find_device_by_filter(
        lambda d, _: d.address.upper() == GUEST_MACOS_ID or mac_wire_address(d) == GUEST_ADDRESS,
        timeout=2,
    )
    if device is not None:
        return device
    # The on-site diagnostic may already own a subscription. A connected board
    # can stop advertising while still allowing the gallery to subscribe.
    manager = CentralManagerDelegate()
    await manager.wait_until_ready()
    identifier = NSUUID.alloc().initWithUUIDString_(GUEST_MACOS_ID)
    for peripheral in manager.central_manager.retrievePeripheralsWithIdentifiers_([identifier]):
        return BLEDevice(GUEST_MACOS_ID, peripheral.name(), (peripheral, manager))
    return None


async def listen_ble(state, scan_lock, single=False, seats=None, slot=0, join=None, bound_peer=None, guest=False, bindings=None):
    from bleak import BleakClient, BleakScanner

    pinned = state.peer if single else state.device
    mac_single = (single or bindings is not None) and sys.platform == "darwin"
    allow_new_after = time.monotonic() + HANDHELD_RESUME_MS / 1000 if pinned and single else 0.0
    def matches(device, adv):
        address = device.address.upper()
        if seats and address == seats[1-slot] or bindings and address == bindings.targets.get("BA"[slot]):
            return False
        if pinned:
            return address == pinned
        if (adv.local_name or device.name) != "Baton-IMU":
            return False
        return not single or sys.platform != "win32" or address in DUET_ADDRESSES

    while True:
        target = bindings.targets.get("AB"[slot]) if bindings else None
        if target == "" or (guest and slot == 1 and target is None):
            state.status("等待选择指挥棒", False)
            await asyncio.sleep(.35)
            continue
        state.status("正在查找 Baton-IMU 蓝牙广播", False)
        try:
            # A single Windows adapter scans for one missing address at a time.
            # Established sessions keep receiving while the other baton reconnects.
            async with scan_lock:
                if target:
                    cached = bindings.devices.get(target)
                    device = cached[0] if cached else None
                    if device is None and sys.platform == "darwin":
                        from baton_binding import mac_peripherals
                        device = next((d for d in await mac_peripherals([target]) if d.address.upper() == target), None)
                    if device is None:
                        device = await BleakScanner.find_device_by_address(target, timeout=3)
                elif guest:
                    device = await find_guest_baton()
                elif mac_single:
                    adverts = await asyncio.wait_for(BleakScanner.discover(timeout=2, return_adv=True), 8)
                    excluded = {seats[1-slot]} if seats else set()
                    if bindings:
                        excluded.add(bindings.targets.get("BA"[slot]))
                    adverts = {key: item for key, item in adverts.items() if item[0].address.upper() not in excluded}
                    device = select_mac_baton(adverts, pinned, single and time.monotonic() >= allow_new_after,
                                              choose_first=bool(join and join.is_set()),
                                              slot=slot if seats is not None else None, bound_peer=bound_peer)
                else:
                    device = await BleakScanner.find_device_by_filter(matches, timeout=4)
                if device and bindings and device.address.upper() == bindings.targets.get("BA"[slot]):
                    device = None
                if device and seats is not None:
                    seats[slot] = device.address.upper()
            if device is None:
                await asyncio.sleep(.5)
                continue
            state.status("已发现广播，正在连接", False)
            async with BleakClient(device, timeout=10, winrt={"use_cached_services": False}) as client:
                address = device.address.upper()
                if bindings and address == bindings.targets.get("BA"[slot]):
                    continue  # The other seat was assigned this peer while GATT was connecting.
                if (mac_single or guest or target) and not client.services.get_characteristic(SAMPLE_UUID):
                    raise ConnectionError("设备没有指挥棒六轴服务")
                if pinned and address != pinned:
                    # Identity changed. Even matching sample counters cannot establish continuity.
                    with state.lock:
                        state.resume_state = None
                pinned = address
                with state.lock:
                    state.peer = address
                state.status("蓝牙已连接，等待六轴采样", True)
                try:
                    await receive_ble_session(state, client)
                finally:
                    allow_new_after = time.monotonic() + HANDHELD_RESUME_MS / 1000
        except Exception as exc:  # WinRT exposes several backend-specific connection errors.
            state.status(f"蓝牙连接中断，正在重试 · {type(exc).__name__}: {exc}", False)
            await asyncio.sleep(1)
        finally:
            if seats is not None:
                seats[slot] = pinned


async def listen_ble_boards(states, single=False, join=None, retry=None, bound_peers=(None, None), guest=False, bindings=None):
    scan_lock = asyncio.Lock()
    seats = [None, None] if len(states) == 2 and (bindings or join is not None) else None

    async def listen_slot(slot):
        if join is not None and slot == 1:
            while not join.is_set() and not (bindings and bindings.targets.get("B")):
                await asyncio.sleep(.2)
        await listen_ble(states[slot], scan_lock, single=single, seats=seats, slot=slot, join=join, bound_peer=bound_peers[slot], guest=guest, bindings=bindings)

    workers = [asyncio.create_task(listen_slot(i)) for i in range(len(states))]
    worker_lock = asyncio.Lock()
    applied = dict(bindings.targets) if bindings else {}

    async def apply_bindings():
        nonlocal applied
        async with worker_lock:
            changed = [i for i in range(len(states)) if bindings.targets.get("AB"[i]) != applied.get("AB"[i])]
            restarting = [i for i in changed if not (states[i].connected and states[i].peer == bindings.targets.get("AB"[i]))]
            for i in restarting:
                workers[i].cancel()
            await asyncio.gather(*(workers[i] for i in restarting), return_exceptions=True)
            for i in restarting:
                board = states[i]
                board.status("正在应用席位", False)
                with board.lock:
                    board.peer = None
                    board.reset_pose()
                seats[i] = None
            for i in restarting:
                workers[i] = asyncio.create_task(listen_slot(i))
            applied = dict(bindings.targets)
            if join is not None and bindings.targets.get("B"):
                join.set()

    if bindings:
        bindings.apply = apply_bindings
        bindings.scan_lock = scan_lock
        bindings.loop = asyncio.get_running_loop()
    try:
        if retry is None:
            await asyncio.gather(*workers)
            return
        last_restart = [float("-inf")] * len(states)
        while True:
            if retry.is_set():
                retry.clear()
                async with worker_lock:
                    now = time.monotonic()
                    restarting = []
                    for i, (state, worker) in enumerate(zip(states, workers)):
                        # Runs on the BLE loop. A connection cannot go live between
                        # checking this flag and cancelling its offline worker.
                        if not state.connected and now - last_restart[i] >= 4:
                            last_restart[i] = now
                            worker.cancel()
                            restarting.append(i)
                    if restarting:
                        await asyncio.gather(*(workers[i] for i in restarting), return_exceptions=True)
                        for i in restarting:
                            workers[i] = asyncio.create_task(listen_slot(i))
            await asyncio.sleep(.15)
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


def read_packet(state, packet):
    try:
        decoded = decode_sample(packet)
    except ValueError:
        return
    state.update(*decoded)


def listen_serial(state, port):
    import serial
    while True:
        try:
            stream = serial.Serial(None, 115200, timeout=.5)
            stream.port, stream.dtr, stream.rts = port, False, False
            with stream:
                state.status(f"已打开 {port}，等待读取 MPU6050")
                while True:
                    line = stream.read_until(size=384)
                    start = line.find(b"MPU6050,")
                    if start >= 0:
                        read_packet(state, line[start:])
                    elif b"No ready MPU6050" in line:
                        state.status("I²C 探测无响应，请核对供电和 SDA / SCL")
        except serial.SerialException as exc:
            state.status(f"{port} 暂不可用 · {exc}")
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--serial", metavar="COM")
    source.add_argument("--udp", type=int, metavar="PORT")
    source.add_argument("--duet", action="store_true", help="connect both on-site Baton-IMU devices over BLE")
    source.add_argument("--guest", action="store_true", help="use the third on-site baton as a single-player gallery")
    source.add_argument("--single", action="store_true", help="connect one powered-on Baton-IMU")
    source.add_argument("--simulate", action="store_true", help="two simulated batons, no Bluetooth")
    parser.add_argument("--device", help="select one device MAC")
    parser.add_argument("--port", type=int, default=8766, help="local web port")
    parser.add_argument("--open-browser", action="store_true", help="open the local pose page on startup")
    parser.add_argument("--open-ensemble", action="store_true", help="open the two-part performance on startup")
    parser.add_argument("--open-relay", action="store_true", help="open the two-player relay gallery on startup")
    args = parser.parse_args()
    if args.guest:
        args.single = True
    if args.duet and args.device:
        parser.error("--duet uses the two on-site addresses; use --device for single-board mode")
    address = args.device.upper() if args.device else None
    gallery = args.duet or args.simulate or args.single
    if (args.open_ensemble or args.open_relay) and not gallery:
        parser.error("the ensemble and relay pages require a gallery receiver")
    stream = GalleryStream() if gallery else None
    ensemble_join = threading.Event() if args.single else None
    scan_retry = threading.Event() if args.single or args.duet else None
    states = [LivePose(a, stream, continuous=args.single) for a in (["Baton-IMU", "Baton-IMU-B"] if args.single else DUET_ADDRESSES if gallery else [address])]
    state = states[0]
    bindings = None
    transport = args.serial or (f"UDP {args.udp}" if args.udp else "BLE")
    if args.simulate:
        from simulator import DIRECTIONS, simulate
        transport = "SIM"
        def listen():
            asyncio.run(simulate(states))
    elif args.udp:
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("", args.udp))
        def listen():
            state.status(f"正在监听 UDP {args.udp}")
            while True:
                packet, _ = udp.recvfrom(2048)
                read_packet(state, packet)
    elif args.serial:
        import serial  # Check dependency before starting the web server.
        def listen():
            listen_serial(state, args.serial)
    else:
        import bleak
        bound_peers = mac_seat_bindings() if gallery and sys.platform == "darwin" else (None, None)
        if gallery:
            labels = {GUEST_ADDRESS: "第三支棒", GUEST_MACOS_ID: "第三支棒"}
            for i, (wire, peer) in enumerate(zip(DUET_ADDRESSES, bound_peers)):
                labels[wire] = "原配 " + "AB"[i] + " 棒"
                if peer:
                    labels[peer] = labels[wire]
            profile = "第三支" if args.guest else "画廊" if args.single else "双棒"
            bindings = BatonBindings(states, settings_file(profile), labels, mac_wire_address)
        def listen():
            asyncio.run(listen_ble_boards(states, args.single, ensemble_join, scan_retry, bound_peers, guest=args.guest, bindings=bindings))

    class Handler(BaseHTTPRequestHandler):
        def device_reply(self, code, payload):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path in ("/ensemble/discover", "/ensemble/bind"):
                if not bindings or not bindings.loop:
                    return self.device_reply(503, {"error": "蓝牙接收器尚未就绪"})
                if self.headers.get_content_type() != "application/json":
                    return self.device_reply(415, {"error": "需要 JSON 请求"})
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= 512:
                        raise ValueError("请求长度无效")
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict):
                        raise ValueError("请求格式无效")
                    action = bindings.scan() if self.path.endswith("/discover") else bindings.bind(
                        data.get("seat"), data.get("id"), data.get("revision"))
                    job = asyncio.run_coroutine_threadsafe(action, bindings.loop)
                    result = job.result(timeout=25)
                except ValueError as exc:
                    return self.device_reply(409, {"error": str(exc)})
                except Exception as exc:
                    return self.device_reply(503, {"error": "蓝牙服务暂时无法完成请求 · " + type(exc).__name__})
                return self.device_reply(200, result)
            if gallery and self.path in ("/ensemble/connect", "/ensemble/reconnect"):
                if ensemble_join is not None:
                    ensemble_join.set()
                if self.path == "/ensemble/reconnect" and scan_retry is not None:
                    scan_retry.set()
                self.send_response(204)
                self.end_headers()
                return
            simulation_command = args.simulate and self.path == "/duet/simulate"
            if not simulation_command and self.path not in ("/pose/recalibrate", "/pose/center", "/pose/axis", "/feedback/hit"):
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 512:
                    raise ValueError
                request = json.loads(self.rfile.read(size))
                device = request["device"]
                reference = request.get("reference")
            except (KeyError, TypeError, ValueError):
                self.send_error(400)
                return
            target = next((s for s in states if s.device == device), None)
            if target is None:
                self.send_error(409)
                return
            if simulation_command:
                direction, down = request.get("dir"), request.get("down")
                if direction not in DIRECTIONS or type(down) is not bool:
                    self.send_error(400)
                    return
                with target.lock:
                    if target.sim_motion is None:
                        self.send_error(503)
                        return
                    target.sim_motion.command(direction, down)
                self.send_response(204)
                self.end_headers()
                return
            if self.path == "/feedback/hit":
                session, seq = request.get("session"), request.get("seq")
                if not isinstance(session, str) or not 1 <= len(session) <= 64 or type(seq) is not int or not 0 < seq <= MASK:
                    self.send_error(400)
                    return
                with target.lock:
                    light = target.light
                if not light or light.epoch != request.get("lightLink"):
                    self.send_error(409, "Light link unavailable or changed")
                    return
                job = asyncio.run_coroutine_threadsafe(light.hit(session, seq), light.loop)
                try:
                    applied_ms = job.result(timeout=5)
                except ValueError:
                    self.send_error(409, "Older hit")
                    return
                except Exception:
                    job.cancel()
                    self.send_error(503, "No lamp completion received")
                    return
                body = json.dumps(dict(device=device, session=session, seq=seq, appliedMs=applied_ms)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/pose/recalibrate":
                applied = target.recalibrate(reference)
            else:
                applied = target.set_control(reference, request.get("axis"), self.path == "/pose/center")
            if not applied:
                self.send_error(409)
                return
            self.send_response(204)
            self.end_headers()

        def do_GET(self):
            path = self.path.partition("?")[0]
            game_path = "/single-gallery" if args.single else "/duet-gallery"
            if gallery and path in ("/duet/frames", "/ensemble/frames"):
                stream.serve(self, device=state.device if args.single and path == "/duet/frames" else None)
                return
            if gallery and path == "/duet/clock":
                body, mime = json.dumps(dict(t=monotonic_ms())).encode(), "application/json"
            elif gallery and path in (game_path, "/duet/input.js", "/duet/panel.css", "/ensemble", "/ensemble.js", "/ensemble.css"):
                root = PAGE.parent
                assets = {"/ensemble": (root / "ensemble.html", "text/html; charset=utf-8"),
                          "/ensemble.js": (root / "ensemble.js", "application/javascript; charset=utf-8"),
                          "/ensemble.css": (root / "ensemble.css", "text/css; charset=utf-8"),
                          game_path: (root.parent / "imu_gallery.html", "text/html; charset=utf-8"),
                          "/duet/input.js": (root / "input.js", "application/javascript; charset=utf-8"),
                          "/duet/panel.css": (root / "panel.css", "text/css; charset=utf-8")}
                file, mime = assets[path]
                body = file.read_bytes()
            elif self.path in ("/", "/duet"):
                body, mime = PAGE.read_bytes(), "text/html; charset=utf-8"
            elif self.path == "/pose":
                body = json.dumps(dict(transport=transport, **state.snapshot())).encode()
                mime = "application/json"
            elif path == "/poses" or (gallery and path == "/ensemble/poses"):
                visible = states[:1] if args.single and path == "/poses" else states
                body = json.dumps(dict(transport=transport, galleryVersion=VERSION if gallery else None, boards=[s.snapshot() for s in visible])).encode()
                mime = "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        threading.Thread(target=listen, daemon=True).start()
        url = f"http://127.0.0.1:{args.port}/" + ("single-gallery" if args.single else "duet-gallery" if gallery else "")
        if args.guest:
            url = f"http://127.0.0.1:{args.port}{GUEST_PATH}"
        elif args.open_relay:
            url += "?players=2"
        elif args.open_ensemble:
            url = f"http://127.0.0.1:{args.port}/ensemble"
        print(url, flush=True)
        if args.open_browser or args.open_ensemble or args.open_relay:
            import webbrowser
            webbrowser.open(url)
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
