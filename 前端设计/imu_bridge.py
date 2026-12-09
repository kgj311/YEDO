#!/usr/bin/env python3
"""
6DoF 实时可视化 —— 串口桥接服务（只用标准库）

读取 T5 板上 MPU 的 CSV 输出：
    MPU6050,<MAC>,<seq>,<t_ms>,ax,ay,az,gx,gy,gz
做互补滤波得到 roll / pitch / yaw，通过 SSE 推给浏览器。

用法：
    python3 imu_bridge.py                       # 自动找 usbmodem 串口
    python3 imu_bridge.py --port /dev/cu.usbmodemXXXX --http 8770
    python3 imu_bridge.py --demo                # 没有板子时用模拟数据

浏览器打开 http://127.0.0.1:8770/
"""
import argparse
import glob
import json
import math
import os
import queue
import select
import socket
import sys
import termios
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------- 全局状态 ----------------
clients = []                 # 每个 SSE 客户端一个 queue
clients_lock = threading.Lock()
# 浏览器对同一个 host 只开 6 条 HTTP/1.1 连接。每次刷新页面都会新开一条 SSE，
# 旧的如果不主动关掉就会一直占着名额，攒到 5~6 条后新页面就永远等不到连接。
MAX_SSE = 3
KICK = b"__kick__"           # 塞进队列让旧连接自己退出
cmd_q: "queue.Queue[str]" = queue.Queue()
status = {"port": None, "connected": False, "rate_hz": 0.0, "lines": 0, "bad": 0, "chip": None}


def broadcast(obj: dict) -> None:
    data = ("data: " + json.dumps(obj, separators=(",", ":")) + "\n\n").encode()
    with clients_lock:
        dead = []
        for q in clients:
            try:
                q.put_nowait(data)
            except queue.Full:
                dead.append(q)
        for q in dead:
            clients.remove(q)


# ---------------- 姿态解算：互补滤波 ----------------
class Fusion:
    """
    roll/pitch：陀螺积分 + 加速度计修正（alpha=0.98）
    yaw：纯陀螺积分（6 轴没有磁力计，会慢慢漂，按 R 键归零）
    陀螺零偏：开机前 1 秒静置估计，也可按 C 键重新校准
    """

    def __init__(self, alpha: float = 0.98):
        self.alpha = alpha
        self.roll = 0.0
        self.pitch = 0.0
        self.yaw = 0.0
        self.bias = [0.0, 0.0, 0.0]
        self.calib_buf = []
        self.calib_until = None
        self.last_t = None

    def start_calib(self, secs: float = 1.0) -> None:
        self.calib_buf = []
        self.calib_until = time.time() + secs

    def reset_yaw(self) -> None:
        self.yaw = 0.0

    def update(self, t_ms: float, a, g):
        ax, ay, az = a
        gx, gy, gz = g

        # 校准阶段：只收集陀螺零偏
        if self.calib_until is not None:
            self.calib_buf.append((gx, gy, gz))
            if time.time() >= self.calib_until and len(self.calib_buf) >= 10:
                n = len(self.calib_buf)
                self.bias = [sum(v[i] for v in self.calib_buf) / n for i in range(3)]
                self.calib_until = None
                # 用加速度直接初始化 roll/pitch，避免慢慢收敛
                self.roll = math.degrees(math.atan2(ay, az))
                # 棒尖抬起时 ax 为正 -> pitch 为正（与固件 swing.c 的 asin(ax) 一致）
                self.pitch = math.degrees(math.atan2(ax, math.hypot(ay, az)))
                self.yaw = 0.0
                broadcast({"type": "calib", "bias": [round(b, 3) for b in self.bias], "n": n})

        gx -= self.bias[0]
        gy -= self.bias[1]
        gz -= self.bias[2]

        if self.last_t is None:
            dt = 0.02
        else:
            dt = (t_ms - self.last_t) / 1000.0
            if dt <= 0 or dt > 0.5:   # 时间戳跳变（重启、溢出）时不积分
                dt = 0.02
        self.last_t = t_ms

        # 陀螺积分
        r_g = self.roll + gx * dt
        p_g = self.pitch + gy * dt
        self.yaw += gz * dt

        # 加速度计观测
        anorm = math.sqrt(ax * ax + ay * ay + az * az)
        if 0.85 < anorm < 1.15:          # 只在近似静止 / 匀速时信任重力方向
            r_a = math.degrees(math.atan2(ay, az))
            p_a = math.degrees(math.atan2(ax, math.hypot(ay, az)))
            self.roll = self.alpha * r_g + (1 - self.alpha) * r_a
            self.pitch = self.alpha * p_g + (1 - self.alpha) * p_a
        else:
            self.roll, self.pitch = r_g, p_g

        return self.roll, self.pitch, self.yaw, anorm


fusion = Fusion()


# ---------------- 串口 ----------------
def open_serial(port: str, baud: int = 115200) -> int:
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    iflag, oflag, cflag, lflag, _, _, cc = termios.tcgetattr(fd)
    iflag &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP |
               termios.INLCR | termios.IGNCR | termios.ICRNL | termios.IXON)
    oflag &= ~termios.OPOST
    lflag &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
    cflag &= ~(termios.CSIZE | termios.PARENB)
    cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL
    cc[termios.VMIN] = 0
    cc[termios.VTIME] = 0
    sp = getattr(termios, f"B{baud}", termios.B115200)
    termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, sp, sp, cc])
    return fd


def find_port():
    cands = sorted(glob.glob("/dev/cu.usbmodem*") + glob.glob("/dev/cu.usbserial*") +
                   glob.glob("/dev/cu.SLAB_USBtoUART*") + glob.glob("/dev/cu.wchusbserial*"))
    # 先挑能读出 "MPU" 文本行的那个
    for p in cands:
        try:
            fd = open_serial(p)
        except OSError:
            continue
        buf = b""
        end = time.time() + 1.5
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.1)
            if r:
                try:
                    buf += os.read(fd, 4096)
                except OSError:
                    break
        os.close(fd)
        if b"MPU" in buf:
            return p
    return cands[0] if cands else None


def parse_line(line: str):
    # 形如 MPU6050,D0:82:EB:A6:9A:27,5544,111278,-0.0439,0.2588,1.0146,-0.58,1.40,-1.25
    p = line.strip().split(",")
    if len(p) != 10 or not p[0].startswith("MPU"):
        return None
    try:
        seq = int(p[2])
        t = float(p[3])
        vals = [float(x) for x in p[4:10]]
    except ValueError:
        return None
    return seq, t, vals


def serial_loop(port: str):
    status["port"] = port
    rate_win = []
    while True:
        try:
            fd = open_serial(port)
        except OSError as e:
            status["connected"] = False
            broadcast({"type": "status", **status, "error": str(e)})
            time.sleep(1.0)
            continue

        status["connected"] = True
        fusion.start_calib(1.0)
        broadcast({"type": "status", **status})
        buf = b""
        try:
            while True:
                # 发出待发命令（如果以后固件支持下行指令）
                try:
                    while True:
                        c = cmd_q.get_nowait()
                        os.write(fd, (c + "\n").encode())
                except queue.Empty:
                    pass

                r, _, _ = select.select([fd], [], [], 0.2)
                if not r:
                    continue
                chunk = os.read(fd, 4096)
                if not chunk:
                    continue
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    if line.startswith("Ready"):
                        status["chip"] = line.replace("Ready", "").strip()
                        broadcast({"type": "status", **status})
                        continue
                    parsed = parse_line(line)
                    if parsed is None:
                        status["bad"] += 1
                        continue
                    seq, t, (ax, ay, az, gx, gy, gz) = parsed
                    status["lines"] += 1

                    now = time.time()
                    rate_win.append(now)
                    while rate_win and now - rate_win[0] > 2.0:
                        rate_win.pop(0)
                    status["rate_hz"] = len(rate_win) / 2.0

                    # 加速度量程修正：如果合模长长期停在 3~6 g，说明固件用的换算系数
                    # 和芯片实际量程对不上（±2g 与 ±8g 差 4 倍），按实测标定归一化
                    raw_norm = math.sqrt(ax * ax + ay * ay + az * az)
                    if 3.0 < raw_norm < 6.0:
                        status["acc_scale_hits"] = status.get("acc_scale_hits", 0) + 1
                        if status.get("acc_scale_hits", 0) > 50:
                            s = status.get("acc_scale") or raw_norm
                            status["acc_scale"] = s * 0.9 + raw_norm * 0.1
                    else:
                        status["acc_scale_hits"] = 0
                    sc = status.get("acc_scale")
                    if sc:
                        ax, ay, az = ax / sc, ay / sc, az / sc

                    roll, pitch, yaw, anorm = fusion.update(t, (ax, ay, az), (gx, gy, gz))

                    # 传感器健康检查：陀螺全零 / 加速度模长离谱 -> 判定为读数故障
                    if abs(gx) < 1e-6 and abs(gy) < 1e-6 and abs(gz) < 1e-6:
                        status["gyro_dead"] = status.get("gyro_dead", 0) + 1
                    elif status.get("gyro_dead", 0) < 9999:
                        status["gyro_dead"] = 0
                    if anorm < 0.4 or anorm > 2.0:
                        status["acc_bad"] = status.get("acc_bad", 0) + 1
                    else:
                        status["acc_bad"] = 0

                    warn = None
                    if status.get("gyro_dead", 0) > 50:      # 连续 1 秒
                        warn = "陀螺仪读数恒为 0，传感器可能未初始化或供电异常"
                    elif status.get("acc_bad", 0) > 50:
                        warn = f"加速度模长 {anorm:.2f} g 不合理（应在 1 g 附近）"

                    if warn and warn != status.get("warn"):
                        status["warn"] = warn
                        print(f"[!] 传感器异常: {warn}", flush=True)
                        broadcast({"type": "warn", "msg": warn})
                    elif not warn and status.get("warn"):
                        status["warn"] = None
                        broadcast({"type": "warn", "msg": None})

                    broadcast({
                        "type": "imu", "seq": seq, "t": t,
                        "a": [ax, ay, az], "g": [gx, gy, gz],
                        "rpy": [round(roll, 2), round(pitch, 2), round(yaw, 2)],
                        "anorm": round(anorm, 3),
                        "rate": round(status["rate_hz"], 1),
                        "calibrating": fusion.calib_until is not None,
                        "warn": status.get("warn"),
                    })
        except Exception as e:
            # 任何异常都不能让采集线程静默退出，否则前端只会看到数据停住
            print(f"[!] 串口线程异常，重开端口: {type(e).__name__}: {e}", flush=True)
            status["connected"] = False
            broadcast({"type": "status", **status, "error": str(e)})
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        time.sleep(0.5)


def demo_loop():
    """没有硬件时的模拟数据：慢慢转 + 偶尔甩一下"""
    status.update(port="demo", connected=True, chip="DEMO")
    fusion.start_calib(0.5)
    seq, t0 = 0, time.time()
    while True:
        t = time.time() - t0
        roll = 25 * math.sin(t * 0.7)
        pitch = 20 * math.sin(t * 0.5 + 1)
        # 加速度：按姿态算重力分量
        r, p = math.radians(roll), math.radians(pitch)
        ax = -math.sin(p)
        ay = math.sin(r) * math.cos(p)
        az = math.cos(r) * math.cos(p)
        gx = 25 * 0.7 * math.cos(t * 0.7)
        gy = 20 * 0.5 * math.cos(t * 0.5 + 1)
        gz = 30 * math.sin(t * 0.3)
        if int(t * 2) % 7 == 0:      # 周期性来一下"甩"
            gz += 300 * math.sin((t * 2 % 1) * math.pi)
        roll_f, pitch_f, yaw_f, anorm = fusion.update(t * 1000, (ax, ay, az), (gx, gy, gz))
        seq += 1
        status["lines"] = seq
        status["rate_hz"] = 50.0
        broadcast({"type": "imu", "seq": seq, "t": t * 1000,
                   "a": [ax, ay, az], "g": [gx, gy, gz],
                   "rpy": [round(roll_f, 2), round(pitch_f, 2), round(yaw_f, 2)],
                   "anorm": round(anorm, 3), "rate": 50.0,
                   "calibrating": fusion.calib_until is not None})
        time.sleep(0.02)


# ---------------- HTTP ----------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "imu_viz.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path in ("/gallery", "/imu_gallery.html"):
            with open(os.path.join(HERE, "imu_gallery.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path in ("/play", "/play.html"):
            with open(os.path.join(HERE, "imu_play.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/vendor/three.module.js":
            with open(os.path.join(HERE, "vendor", "three.module.js"), "rb") as f:
                self._send(200, f.read(), "text/javascript; charset=utf-8")
        elif self.path == "/status":
            self._send(200, json.dumps(status).encode(), "application/json")
        elif self.path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q: "queue.Queue[bytes]" = queue.Queue(maxsize=400)
            with clients_lock:
                dropped = []
                while len(clients) >= MAX_SSE:
                    old = clients.pop(0)
                    dropped.append(old)
                clients.append(q)
            # 名额满了先把最老的顶掉，否则新页面拿不到连接
            for old in dropped:
                try:
                    old.put_nowait(KICK)
                except queue.Full:
                    pass
            try:
                self.wfile.write(("data: " + json.dumps({"type": "status", **status}) + "\n\n").encode())
                self.wfile.flush()
                while True:
                    try:
                        data = q.get(timeout=3)
                    except queue.Empty:
                        # 顺手看一眼对端是不是已经关了（半开连接不会报错，只会一直挂着）
                        try:
                            r, _, _ = select.select([self.connection], [], [], 0)
                            if r and self.connection.recv(1, socket.MSG_PEEK) == b"":
                                break
                        except OSError:
                            break
                        data = b": ping\n\n"
                    if data is KICK:
                        try:
                            self.wfile.write(b'data: {"type":"kick"}\n\n')
                            self.wfile.flush()
                        except OSError:
                            pass
                        break
                    self.wfile.write(data)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                with clients_lock:
                    if q in clients:
                        clients.remove(q)
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path == "/calib":
            fusion.start_calib(1.0)
            self._send(200, b"ok", "text/plain")
        elif self.path == "/reset_yaw":
            fusion.reset_yaw()
            self._send(200, b"ok", "text/plain")
        elif self.path == "/cmd":
            # 往串口发一行文本，用来试探板子固件接不接受命令
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n).decode("utf-8", errors="replace") if n else ""
            cmd_q.put(body)
            self._send(200, b"queued", "text/plain")
        else:
            self._send(404, b"not found", "text/plain")


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # 浏览器关页面/刷新时会断开连接，这是正常的，不打印堆栈
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", help="串口路径，不填则自动找")
    ap.add_argument("--http", type=int, default=8770)
    ap.add_argument("--demo", action="store_true", help="用模拟数据")
    ap.add_argument("--idle", action="store_true", help="只起网页，不接串口（没有硬件时用）")
    args = ap.parse_args()

    if args.demo:
        threading.Thread(target=demo_loop, daemon=True).start()
        print("[*] DEMO 模式")
    elif args.idle:
        status.update(connected=False, chip=None)
        print("[*] 无硬件模式：只提供网页，键盘可测判定和特效")
    else:
        port = args.port or find_port()
        if not port:
            print("[!] 没找到串口，用 --port 指定，或 --demo / --idle 先看效果")
            sys.exit(1)
        print(f"[*] 串口 {port} @115200")
        threading.Thread(target=serial_loop, args=(port,), daemon=True).start()

    srv = QuietServer(("127.0.0.1", args.http), Handler)
    print(f"[*] 姿态可视化 http://127.0.0.1:{args.http}/")
    print(f"[*] 八向音游   http://127.0.0.1:{args.http}/play")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
