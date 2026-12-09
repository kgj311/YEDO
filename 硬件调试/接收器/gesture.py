"""Per-baton screen projection and outward ring crossings, timed on the sample clock."""
from collections import deque
from math import atan2, degrees, hypot

from orientation import cross


AXES = {sign + name: tuple((1 if sign == "+" else -1) if i == axis else 0
                          for i in range(3))
        for axis, name in enumerate("XYZ") for sign in "+-"}
MASK = 0xffffffff
CENTER_DEG, RING_DEG, MIN_SPEED = 9, 22, 100
CENTER_MS, LOCK_MS = 60, 140


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def tip_direction(q, axis):
    v = AXES[axis]
    first = cross(q[1:], v)
    second = cross(q[1:], first)
    return tuple(x + 2*(q[0]*y + z) for x, y, z in zip(v, first, second))


class Gesture:
    def __init__(self, axis="+X"):
        self.axis = axis
        self.basis = None
        self.pending = False
        self.steady_since = None
        self.angles = None
        self.serial = 0
        self.events = deque(maxlen=16)
        self.disarm()

    def disarm(self):
        self.state = "IDLE"
        self.inside_since = self.locked_at = self.previous = None

    def clear_center(self):
        self.basis = self.angles = self.steady_since = None
        self.pending = False
        self.events.clear()
        self.disarm()

    def request_center(self):
        self.clear_center()
        self.pending = True

    def update(self, ms, q, stationary, consecutive=True, held=False):
        if not consecutive or held or q is None:
            self.steady_since = None
            self.disarm()
        if held or q is None:
            self.angles = None
            return
        tip = tip_direction(q, self.axis)
        if self.pending:
            horizontal = hypot(*tip[:2])
            if not stationary or horizontal < .25:
                self.steady_since = None
                return
            if self.steady_since is None:
                self.steady_since = ms
            if ((ms - self.steady_since) & MASK) < 200:
                return
            right = (tip[1]/horizontal, -tip[0]/horizontal, 0)
            self.basis = (tip, right, cross(right, tip))
            self.pending = False
        if self.basis is None:
            return
        forward, right, up = self.basis
        depth = dot(tip, forward)
        if depth <= 0:
            self.angles = None
            self.disarm()
            return
        x = degrees(atan2(dot(tip, right), depth))
        y = degrees(atan2(dot(tip, up), depth))
        self.angles = (x, y)
        self.track(ms, x, y)

    def track(self, ms, x, y):
        radius = hypot(x, y)
        previous = self.previous
        self.previous = (ms, x, y, radius)
        if radius <= CENTER_DEG + 1e-8:
            if self.inside_since is None:
                self.inside_since = ms
            settled = ((ms - self.inside_since) & MASK) >= CENTER_MS
            unlocked = self.locked_at is None or ((ms - self.locked_at) & MASK) >= LOCK_MS
            if settled and unlocked:
                self.state = "CENTER"
                self.locked_at = None
        else:
            self.inside_since = None
        if self.state != "CENTER" or not previous or not previous[3] < RING_DEG-1e-8 <= radius:
            return
        old_ms, old_x, old_y, old_r = previous
        dt = (ms - old_ms) & MASK
        fraction = min(1, (RING_DEG - old_r) / (radius - old_r))
        crossing = (old_ms + round(fraction * dt)) & MASK
        self.state = "LOCKED"
        self.locked_at = crossing
        speed = 1000 * (radius - old_r) / dt
        theta = degrees(atan2(old_y + fraction*(y-old_y), old_x + fraction*(x-old_x)))
        sector = round(theta/90)
        if abs(theta - 90*sector) <= 32 + 1e-8 and speed >= MIN_SPEED - 1e-8:
            self.serial += 1
            self.events.append(dict(type="swing", seq=self.serial, devMs=crossing,
                                    dir="RULD"[sector % 4], speedDps=round(speed)))

    def snapshot(self):
        return dict(axis=self.axis, centered=self.basis is not None, pending=self.pending,
                    state=self.state, angles=self.angles, swings=list(self.events))
