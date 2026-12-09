"""Serve the live baton view on localhost. Input: T5 BLE, USB serial or ESP32 UDP."""
import argparse
import asyncio
import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from gesture import AXES, MASK, Gesture
from orientation import Orientation
from receive import decode_sample


SAMPLE_UUID = "ca8bc5ba-7b8b-4d84-95b7-5627dea40002"
LIGHT_UUID = "ca8bc5ba-7b8b-4d84-95b7-5627dea40003"
DUET_ADDRESSES = ("BC:35:1E:41:24:A1", "00:33:7A:CD:58:EB")
PAGE = Path(__file__).with_name("pose.html")

class LightLink:
    """One BLE connection. Serialize patterns and keep retries on the same wire ID."""
    def __init__(self, client, characteristic):
        self.client, self.characteristic = client, characteristic
        self.loop = asyncio.get_running_loop()
        self.epoch = uuid4().hex
        self.lock = asyncio.Lock()
        self.latest = {}
        self.wire_id = 0
        self.active = None

    async def write(self, op, number):
        packet = struct.pack("<cBI", op, 1, number)
        await asyncio.wait_for(self.client.write_gatt_char(self.characteristic, packet, response=True), 1.2)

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
    def __init__(self, address):
        self.lock = threading.Lock()
        self.device = address
        self.filter = Orientation()
        self.seen = 0
        self.message = "等待传感器"
        self.raw = None
        self.total = 0
        self.connected = None
        self.link = 0
        self.gesture = Gesture()
        self.button_ms = None
        self.button_count = None
        self.held = False
        self.light = None

    def reset_pose(self):
        self.filter = Orientation()
        self.gesture.clear_center()
        self.raw = None
        self.seen = 0

    def update(self, device, seq, ms, accel, gyro):
        with self.lock:
            if self.device and device != self.device:
                return
            self.device = device
            now = time.monotonic()
            if self.seen and now - self.seen >= .8:
                self.reset_pose()
            old_seq, old_ms = self.filter.last_seq, self.filter.last_ms
            reference = self.filter.reference
            if not self.filter.update(seq, ms, accel, gyro):
                return
            if reference != self.filter.reference:
                self.gesture.clear_center()
            consecutive = (old_seq is not None and ((seq-old_seq) & MASK) == 1
                           and ((ms-old_ms) & MASK) <= 60)
            self.gesture.update(ms, self.filter.q, self.filter.stationary, consecutive, self.held)
            self.raw = (accel, gyro)
            self.total += 1
            self.seen = now

    def button(self, held, releases, ms):
        with self.lock:
            if self.button_ms is not None and not 0 < ((ms-self.button_ms) & MASK) < 0x80000000:
                return
            previous_count = self.button_count
            if held and not self.held:
                self.gesture.disarm()
                self.gesture.steady_since = None
            if not held and previous_count is not None and releases != previous_count:
                self.gesture.request_center()
            self.held, self.button_count, self.button_ms = held, releases, ms

    def status(self, message, connected=None):
        with self.lock:
            if (message, connected) == (self.message, self.connected):
                return
            if connected and not self.connected:
                self.reset_pose()
                self.held = False
                self.button_count = self.button_ms = None
                self.link += 1
            elif connected is False:
                self.gesture.clear_center()
            self.message = message
            self.connected = connected
        print(self.device or "", message, flush=True)

    def snapshot(self):
        with self.lock:
            age = time.monotonic() - self.seen if self.seen else None
            f = self.filter
            return dict(device=self.device, age=age, q=f.q, total=self.total,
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


async def listen_ble(state, scan_lock):
    from bleak import BleakClient, BleakScanner

    def matches(device, adv):
        return adv.local_name == "Baton-IMU" and (not state.device or device.address.upper() == state.device)

    while True:
        state.status("正在查找 Baton-IMU 蓝牙广播", False)
        try:
            # A single Windows adapter scans for one missing address at a time.
            # Established sessions keep receiving while the other baton reconnects.
            async with scan_lock:
                device = await BleakScanner.find_device_by_filter(matches, timeout=4)
            if device is None:
                await asyncio.sleep(.5)
                continue
            state.status("已发现广播，正在连接", False)
            async with BleakClient(device, timeout=10, winrt={"use_cached_services": False}) as client:
                state.status("蓝牙已连接，等待六轴采样", True)
                light = None
                def sample(_, payload):
                    if light and len(payload) == 10 and payload[:2] == b"L\x01":
                        light.confirm(*struct.unpack_from("<II", payload, 2))
                    else:
                        motion_notification(state, device.address.upper(), payload)

                await client.start_notify(SAMPLE_UUID, sample)
                characteristic = client.services.get_characteristic(LIGHT_UUID)
                try:
                    if characteristic:
                        light = LightLink(client, characteristic)
                        await light.write(b"P", 0)
                        with state.lock:
                            state.light = light
                    while client.is_connected:
                        await asyncio.sleep(1)
                        if light and client.is_connected:
                            await light.write(b"P", 0)
                finally:
                    with state.lock:
                        state.light = None
        except Exception as exc:  # WinRT exposes several backend-specific connection errors.
            state.status(f"蓝牙连接中断，正在重试 · {exc}", False)
            await asyncio.sleep(1)


async def listen_ble_boards(states):
    scan_lock = asyncio.Lock()
    await asyncio.gather(*(listen_ble(state, scan_lock) for state in states))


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
    parser.add_argument("--device", help="select one device MAC")
    parser.add_argument("--port", type=int, default=8766, help="local web port")
    parser.add_argument("--open-browser", action="store_true", help="open the local pose page on startup")
    args = parser.parse_args()
    if args.duet and args.device:
        parser.error("--duet uses the two on-site addresses; use --device for single-board mode")
    address = args.device.upper() if args.device else None
    states = [LivePose(a) for a in (DUET_ADDRESSES if args.duet else [address])]
    state = states[0]
    transport = args.serial or (f"UDP {args.udp}" if args.udp else "BLE")
    if args.udp:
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
        def listen():
            asyncio.run(listen_ble_boards(states))

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path not in ("/pose/recalibrate", "/pose/center", "/pose/axis", "/feedback/hit"):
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
            if self.path in ("/", "/duet"):
                body, mime = PAGE.read_bytes(), "text/html; charset=utf-8"
            elif self.path == "/pose":
                body = json.dumps(dict(transport=transport, **state.snapshot())).encode()
                mime = "application/json"
            elif self.path == "/poses":
                body = json.dumps(dict(transport=transport, boards=[s.snapshot() for s in states])).encode()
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
        url = f"http://127.0.0.1:{args.port}/" + ("duet" if args.duet else "")
        print(url, flush=True)
        if args.open_browser:
            import webbrowser
            webbrowser.open(url)
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
