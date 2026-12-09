"""Per-baton screen projection and outward ring crossings, timed on the sample clock."""
from collections import deque
from math import atan2, cos, degrees, hypot, radians

from orientation import DirectionWindow, cross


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
        self.gallery_swing = None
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
        self.gallery_swing = None
        if not consecutive or held or q is None:
            self.steady_since = None
            self.disarm()
        if held or q is None:
            self.angles = None
            return
        tip = tip_direction(q, self.axis)
        if self.pending:
            center = self.center_direction(ms, tip, stationary)
            if center is None:
                return
            horizontal = hypot(*center[:2])
            right = (center[1]/horizontal, -center[0]/horizontal, 0)
            self.basis = (center, right, cross(right, center))
            self.pending = False
        if self.basis is None:
            return
        self.angles = self.project(tip)
        if self.angles is None:
            self.disarm()
        else:
            self.track(ms, *self.angles)

    def center_direction(self, ms, tip, stationary):
        if not stationary or hypot(*tip[:2]) < .25:
            self.steady_since = None
            return None
        if self.steady_since is None:
            self.steady_since = ms
        return tip if ((ms - self.steady_since) & MASK) >= 200 else None

    def project(self, tip):
        forward, right, up = self.basis
        depth = dot(tip, forward)
        if depth <= 0:
            return None
        return degrees(atan2(dot(tip, right), depth)), degrees(atan2(dot(tip, up), depth))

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
        if speed >= MIN_SPEED - 1e-8:
            directions = ("R", "UR", "U", "UL", "L", "DL", "D", "DR")
            self.gallery_swing = dict(dir=directions[round(theta/45) % 8],
                                      lag=(ms-crossing) & MASK, speed=round(speed))
        sector = round(theta/90)
        if abs(theta - 90*sector) <= 32 + 1e-8 and speed >= MIN_SPEED - 1e-8:
            self.serial += 1
            self.events.append(dict(type="swing", seq=self.serial, devMs=crossing,
                                    dir="RULD"[sector % 4], speedDps=round(speed)))

    def snapshot(self):
        return dict(axis=self.axis, centered=self.basis is not None, pending=self.pending,
                    state=self.state, angles=self.angles, swings=list(self.events))


class ContinuousGesture(Gesture):
    """Each deliberate leg of a wrist stroke starts at the last turn or pause."""
    travel = 12
    min_speed = 55
    min_interval = 85

    def __init__(self, axis="+X"):
        self.aim_window = DirectionWindow(240)
        super().__init__(axis)
        self.pending = True

    def clear_center(self):
        super().clear_center()
        # Reacquire a screen basis during the first stable window after reconnect.
        self.pending = True

    def disarm(self):
        super().disarm()
        self.aim_window.clear()
        self.bearing = self.anchor = self.last_direction = None
        self.quiet_since = self.last_hit = None
        self.horizontal = 0

    def center_direction(self, ms, tip, stationary):
        if hypot(*tip[:2]) < .25:
            self.aim_window.clear()
            return None
        center = self.aim_window.add(ms, tip)
        if center is not None and hypot(*center[:2]) >= .25:
            self.aim_window.clear()
            return center
        return None

    def project(self, tip):
        forward, right, up = self.basis
        z, x, y = dot(tip, forward), dot(tip, right), dot(tip, up)
        yaw = degrees(atan2(x, z))
        pitch = degrees(atan2(y, hypot(x, z)))
        if self.bearing is not None:
            old_yaw, old_pitch = self.bearing
            # Unwrap side-to-side motion through 180 degrees. Near a pole,
            # a large change of bearing represents only a small arc.
            delta = (yaw-old_yaw+180) % 360 - 180
            self.horizontal += delta*cos(radians((pitch+old_pitch)/2))
        self.bearing = yaw, pitch
        return self.horizontal, pitch

    def track(self, ms, x, y):
        previous = self.previous
        self.previous = ms, x, y
        if previous is None:
            self.anchor = (x, y)
            self.state = "READY"
            return
        old_ms, old_x, old_y = previous
        dt = (ms-old_ms) & MASK
        if not dt:
            return
        speed = 1000*hypot(x-old_x, y-old_y)/dt
        if speed < 25:
            if self.quiet_since is None:
                self.quiet_since = old_ms
            if ((ms-self.quiet_since) & MASK) >= 80:
                self.anchor, self.last_direction = (x, y), None
                self.state = "READY"
            return
        self.quiet_since = None
        ax, ay = self.anchor
        dx, dy = x-ax, y-ay
        travel = hypot(dx, dy)
        if self.last_direction is not None:
            ux, uy = self.last_direction
            # Follow the outgoing stroke to its tip. A turn builds displacement
            # from that tip, even when both endpoints are far from the screen centre.
            if dx*ux + dy*uy > .52*travel:
                self.anchor = (x, y)
                return
        if travel < self.travel:
            return
        if speed < self.min_speed:
            # A slow reposition must not supply the excursion of the next beat.
            self.anchor = (x, y)
            return
        old_distance = hypot(old_x-ax, old_y-ay)
        fraction = (self.travel-old_distance)/(travel-old_distance) if old_distance < self.travel else 1
        lag = round((1-fraction)*dt)
        crossing = (ms-lag) & MASK
        if self.last_hit is not None and ((crossing-self.last_hit) & MASK) < self.min_interval:
            return
        theta = degrees(atan2(dy, dx))
        direction = ("R","UR","U","UL","L","DL","D","DR")[round(theta/45) % 8]
        self.gallery_swing = dict(dir=direction, lag=lag, speed=round(speed), origin=(ax, ay))
        self.serial += 1
        self.events.append(dict(type="swing", seq=self.serial, devMs=crossing,
                                dir=direction, speedDps=round(speed)))
        self.last_hit = crossing
        self.anchor, self.last_direction = (x, y), (dx/travel, dy/travel)
        self.state = "STROKE"
