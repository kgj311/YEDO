"""Listen for MPU6050 samples. Run with --all to print every packet."""
import argparse
import math
import re
import socket
import time


def decode_sample(packet):
    text = packet.decode("ascii").partition(" | ")[0].strip()
    tag, device, seq, ms, *values = text.split(",")
    if tag != "MPU6050" or not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", device):
        raise ValueError("unknown device or sample format")
    seq, ms = int(seq), int(ms)
    axes = tuple(map(float, values))
    if (len(axes) != 6 or not all(map(math.isfinite, axes)) or
            not (0 <= seq <= 0xffffffff and 0 <= ms <= 0xffffffff)):
        raise ValueError("invalid sample")
    return device, seq, ms, axes[:3], axes[3:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="print every sample (default: twice a second per board)")
    args = parser.parse_args()
    last_print = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("", 4210))
        print("Listening on UDP 0.0.0.0:4210. Waiting for ESP32 samples...", flush=True)
        while True:
            packet, (ip, _) = sock.recvfrom(2048)
            try:
                device, seq, ms, accel, gyro = decode_sample(packet)
            except ValueError:
                continue
            now = time.monotonic()
            if args.all or device not in last_print or now - last_print[device] >= 0.5:
                last_print[device] = now
                ax, ay, az = accel
                gx, gy, gz = gyro
                print(f"{device} {ip}  seq={seq} t={ms}ms  "
                      f"a[g]=({ax:+.3f}, {ay:+.3f}, {az:+.3f})  "
                      f"gyro[deg/s]=({gx:+.1f}, {gy:+.1f}, {gz:+.1f})", flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
