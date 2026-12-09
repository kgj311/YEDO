"""Two local pose sources. Use the same projected gesture and gallery event path as BLE."""
import asyncio
import math
import time
from uuid import uuid4

from gesture import MASK

DIRECTIONS = ("R", "UR", "U", "UL", "L", "DL", "D", "DR")


class SimLight:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.epoch = uuid4().hex
        self.latest = {}

    async def hit(self, session, seq):
        last, applied = self.latest.get(session, (0, None))
        if seq < last:
            raise ValueError("old event")
        if seq > last:
            applied = round(time.monotonic() * 1000) & MASK
            self.latest[session] = (seq, applied)
        return applied


class SimMotion:
    def __init__(self, state, offset):
        self.state, self.offset = state, offset
        state.status("模拟棒在线", True)
        with state.lock:
            state.light = SimLight()
            state.gesture.request_center()
            self.started = self.release = 0
            self.angle = 0

    def command(self, direction, down):
        # Called under the board lock. Quick clicks still cross the ring.
        now = time.monotonic()
        if down:
            self.angle = DIRECTIONS.index(direction) * math.pi / 4
            self.started, self.release = now, now + 5
        else:
            self.release = min(self.release, max(now, self.started + .085))

    def tick(self, now):
        s = self.state
        with s.lock:
            ms = (round(now * 1000) + self.offset) & MASK
            if ms == s.filter.last_ms:
                return
            previous, seq = s.filter.last_ms, (s.total + 1) & MASK
            # A 58 ms stroke to 32 degrees, then back to centre on release.
            reach = min(1, (now-self.started)/.058, max(0, 1-(now-self.release)/.065))
            radius = math.radians(32 * reach)
            # Body +X aims forwards. Screen right is -Y and screen up is +Z.
            c, a = math.cos(radius/2), math.sin(radius/2)
            q = (c, 0, -a*math.sin(self.angle), -a*math.cos(self.angle))
            f = s.filter
            f.q, f.last_seq, f.last_ms, f.rate, f.stationary = q, seq, ms, 50, reach == 0
            consecutive = previous is not None and 0 < ((ms - previous) & MASK) <= 60
            s.gesture.update(ms, q, f.stationary, consecutive)
            s.seen, s.total = now, s.total + 1
            s.emit_gallery(seq, ms, now, consecutive)


async def simulate(states):
    motions = []
    for index, state in enumerate(states):
        motion = SimMotion(state, (120000, 3900000)[index])
        with state.lock:
            state.sim_motion = motion
        motions.append(motion)
    while True:
        now = time.monotonic()
        for motion in motions:
            motion.tick(now)
        await asyncio.sleep(.02)
