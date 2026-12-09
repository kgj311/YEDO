"""Gravity-referenced body-to-world quaternion for MPU6050 samples (g, deg/s)."""
from collections import deque
from math import atan2, cos, dist, expm1, hypot, radians, sin
from uuid import uuid4


def cross(a, b):
    return (a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0])


def multiply(q, r):
    w, x, y, z = q
    a, b, c, d = r
    return (w*a-x*b-y*c-z*d, w*b+x*a+y*d-z*c,
            w*c-x*d+y*a+z*b, w*d+x*c-y*b+z*a)


def from_gravity(accel):
    x, y, z = accel
    roll = atan2(y, z) / 2
    pitch = atan2(-x, hypot(y, z)) / 2
    return multiply((cos(pitch), 0, sin(pitch), 0), (cos(roll), sin(roll), 0, 0))


class DirectionWindow:
    """Mean of a short cone of unit vectors, on the device's uint32 clock."""
    def __init__(self, span_ms):
        self.span_ms = span_ms
        self.samples = deque()
        self.cone_limit = cos(radians(10))
        self.drift_limit = cos(radians(12))

    def clear(self):
        self.samples.clear()

    def add(self, ms, direction):
        samples = self.samples
        samples.append((ms, direction))
        while len(samples) > 1 and ((ms-samples[1][0]) & 0xffffffff) >= self.span_ms:
            samples.popleft()
        first_ms, first = samples[0]
        if len(samples) < 5 or ((ms-first_ms) & 0xffffffff) < self.span_ms:
            return None
        if sum(a*b for a, b in zip(first, direction)) < self.drift_limit:
            return None
        vectors = [v for _, v in samples]
        total = tuple(map(sum, zip(*vectors)))
        length = hypot(*total)
        if length < 1e-6:
            return None
        mean = tuple(x/length for x in total)
        if any(sum(a*b for a, b in zip(v, mean)) < self.cone_limit for v in vectors):
            return None
        return mean


class Orientation:
    def __init__(self):
        self.q = None
        # A new gravity reference also invalidates any screen-centre calibration.
        self.reference = uuid4().hex
        self.bias = (0, 0, 0)
        self.bias_ready = False
        self.last_ms = self.last_seq = None
        self.count = 0
        self.still = []
        self.still_ms = 0
        self.stationary = False
        self.rate = 0

    def observe_rest(self, dt_ms, accel, gyro, magnitude):
        initial = not self.bias_ready
        limit_ms = 1500 if initial else 600
        speed = hypot(*gyro) if initial else dist(gyro, self.bias)
        if dt_ms > 125 or not .90 < magnitude < 1.10 or speed > (8 if initial else 4):
            self.still.clear()
            self.still_ms = 0
            self.stationary = False
            return
        if self.still:
            self.still_ms += dt_ms
        self.still.append((accel, gyro))
        if self.still_ms < limit_ms or len(self.still) < (30 if initial else 8):
            return
        n = len(self.still)
        mean_accel, mean_gyro = [tuple(sum(axis) / n for axis in zip(*values))
                                 for values in zip(*self.still)]
        # Use the whole window so one noisy first sample cannot veto calibration.
        accel_var = sum(dist(a, mean_accel)**2 for a, _ in self.still) / n
        gyro_var = sum(dist(g, mean_gyro)**2 for _, g in self.still) / n
        self.stationary = (accel_var < .014**2 and gyro_var < 1.25**2 and
                           (hypot(*mean_gyro) <= 6 if initial else dist(mean_gyro, self.bias) <= .6))
        if self.stationary:
            if initial:
                self.bias = mean_gyro
                self.bias_ready = True
                if self.q is None:
                    self.q = from_gravity(mean_accel)
            else:
                # Track slow thermal drift only in quiet windows. Keep integrating
                # real motion; there is no per-sample gyro dead band.
                gain = -expm1(-self.still_ms / 5000)
                self.bias = tuple(b + gain*(g-b) for b, g in zip(self.bias, mean_gyro))
        self.still.clear()
        self.still_ms = 0

    def update(self, seq, ms, accel, gyro):
        dt_ms = 0
        if self.last_ms is not None:
            dt_ms = (ms - self.last_ms) & 0xffffffff
            step = (seq - self.last_seq) & 0xffffffff
            if step == 0 or step >= 0x80000000 or not 0 < dt_ms < 0x80000000:
                return False
            if dt_ms > 250:
                # Motion during the gap is unknown. Require a new gravity reference.
                self.__init__()
                dt_ms = 0
        self.last_ms, self.last_seq = ms, seq
        self.count += 1
        if dt_ms:
            hz = 1000 / dt_ms
            self.rate = .92*self.rate + .08*hz if self.rate else hz
        magnitude = hypot(*accel)
        calibrating = self.q is None
        self.observe_rest(dt_ms, accel, gyro, magnitude)
        if calibrating:
            return True
        dt = dt_ms / 1000
        omega = [radians(g-b) for g, b in zip(gyro, self.bias)]
        # World +Z expressed in body axes. Down-weight gravity during swings.
        w, x, y, z = self.q
        up = (2*(x*z-w*y), 2*(y*z+w*x), 1-2*(x*x+y*y))
        weight = max(0, 1 - abs(magnitude-1) / .18)
        # A fast arc can produce linear acceleration even near a magnitude of 1 g.
        weight *= max(0, min(1, (120 - dist(gyro, self.bias)) / 75))
        if weight:
            error = cross(tuple(a / magnitude for a in accel), up)
            omega = [v + 1.8*weight*e for v, e in zip(omega, error)]
        speed = hypot(*omega)
        if speed:
            half = speed * dt / 2
            delta = (cos(half), *(v*sin(half)/speed for v in omega))
            q = multiply(self.q, delta)
            length = hypot(*q)
            self.q = tuple(v / length for v in q)
        return True


class HandheldOrientation(Orientation):
    """Acquire gravity while held. Learn gyro bias only from a quiet rest window."""
    def __init__(self):
        super().__init__()
        self.gravity_window = DirectionWindow(400)

    def observe_rest(self, dt_ms, accel, gyro, magnitude):
        super().observe_rest(dt_ms, accel, gyro, magnitude)
        if self.q is not None:
            return
        if dt_ms > 60 or not .78 < magnitude < 1.22 or hypot(*gyro) > 85:
            self.gravity_window.clear()
            return
        gravity = self.gravity_window.add(self.last_ms, tuple(v/magnitude for v in accel))
        if gravity is not None:
            self.q = from_gravity(gravity)
            self.gravity_window.clear()
