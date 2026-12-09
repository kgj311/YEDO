"""Broadcast fresh, device-timed samples to local gallery clients."""
import collections
import json
import threading
import time

VERSION = "0.4.6"
MASK = 0xffffffff


class SampleClock:
    """Unwrap a single board's millisecond clock and reject BLE arrival jitter."""
    def __init__(self):
        self.previous = None
        self.elapsed = 0
        self.last_arrival = None
        self.paced_ms = None
        self.offsets = collections.deque(maxlen=120)

    def map(self, ms, received):
        dt = (ms - self.previous) & MASK if self.previous is not None else 0
        arrival_dt = received - self.last_arrival if self.last_arrival is not None else 0
        self.elapsed += dt
        self.previous, self.last_arrival = ms, received
        offset = received - self.elapsed
        self.offsets.append(offset)
        stamp = self.elapsed + min(self.offsets)
        if arrival_dt >= 800 and arrival_dt - dt > 120:
            self.paced_ms = 0
        if self.paced_ms is not None:
            # Bursts after a host stall keep their device timestamps. If fresh
            # packets stay paced but late, the device clock itself paused.
            if received - stamp <= 120:
                self.paced_ms = None
            elif 10 <= dt <= 60 and abs(arrival_dt-dt) <= 8:
                self.paced_ms += dt
                if self.paced_ms >= 100:
                    self.offsets.clear()
                    self.offsets.append(offset)
                    self.paced_ms = None
                    stamp = received
            else:
                self.paced_ms = 0
        return stamp


class GalleryStream:
    def __init__(self):
        self.changed = threading.Condition()
        self.serial = 0
        self.frames = collections.deque(maxlen=256)

    def publish(self, frame):
        with self.changed:
            self.frames.append(frame)
            self.serial += 1
            self.changed.notify_all()

    def serve(self, handler, device=None):
        with self.changed:
            cursor = self.serial
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        try:
            handler.wfile.write(b"retry: 500\n\n")
            handler.wfile.flush()
            while True:
                with self.changed:
                    self.changed.wait_for(lambda: self.serial > cursor, timeout=1)
                    count = self.serial - cursor
                    if count > len(self.frames):
                        return  # EventSource reconnects at the tail.
                    batch = list(self.frames)[-count:] if count else []
                    cursor = self.serial
                if device is not None:
                    batch = [frame for frame in batch if frame["device"] == device]
                packet = ("data: " + json.dumps(batch, separators=(",", ":")) + "\n\n").encode() if batch else b": idle\n\n"
                handler.wfile.write(packet)
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return


def monotonic_ms():
    return time.monotonic() * 1000
