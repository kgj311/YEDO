"""Start the gallery receiver or open the one already running on this PC."""
import argparse
import json
import subprocess
import sys
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from view_pose import DUET_ADDRESSES, GUEST_PATH
from gallery_stream import VERSION


HERE = Path(__file__).resolve().parent
GALLERY = HERE.parent / "imu_gallery.html"


def assemble_gallery():
    """Rebuild imu_gallery.html from its split parts when the file is absent.

    The gallery is one self-contained 103 MB HTML file. GitHub rejects files
    larger than 100 MB, so this repository stores it as imu_gallery.html.part1
    and imu_gallery.html.part2. First launch concatenates them back, byte for
    byte; the restored file is listed in .gitignore and never committed.
    """
    parts = sorted(HERE.parent.glob("imu_gallery.html.part*"))
    if GALLERY.is_file() or not parts:
        return
    print("首次启动，正在由分片重组 imu_gallery.html……", flush=True)
    with GALLERY.open("wb") as out:
        for part in parts:
            out.write(part.read_bytes())
    print(f"已重组 {GALLERY.name}，{GALLERY.stat().st_size} 字节。", flush=True)


def existing_receiver(port, devices):
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.connect()
    except ConnectionRefusedError:
        return None
    try:
        conn.request("GET", "/poses")
        response = conn.getresponse()
        if response.status == 200:
            data = json.loads(response.read(65536))
            boards = data["boards"]
            if (data.get("galleryVersion") == VERSION and data["transport"] == "BLE" and
                    tuple(board["device"] for board in boards) == devices):
                return boards
    except (HTTPException, OSError, ValueError, KeyError, TypeError):
        pass
    finally:
        conn.close()
    raise RuntimeError(f"本机 {port} 端口已被其他服务或不同版本的接收器占用。请先关闭占用该端口的程序，再启动。")


def receiver_python():
    env_dir = HERE.parent / ".venv"
    python = env_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.is_file():
        print("首次启动，正在创建接收器的 Python 环境……", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(env_dir)], check=True)
    if subprocess.run([str(python), "-c", "import sys; sys.exit(sys.version_info < (3, 10))"]).returncode:
        raise RuntimeError("本包的 .venv 无法运行 Python 3.10+。请将包解压到新目录后重新启动。")
    check = "from importlib.metadata import version; import bleak, sys; sys.exit(version('bleak') != '3.1.0')"
    if subprocess.run([str(python), "-c", check], stderr=subprocess.DEVNULL).returncode:
        install = [str(python), "-m", "pip", "install", "--disable-pip-version-check"]
        wheels = HERE.parent / "vendor" / "wheels"
        if wheels.is_dir() and subprocess.run(
            [*install, "--no-index", "--find-links", str(wheels), "bleak==3.1.0"],
        ).returncode == 0:
            return python
        subprocess.run([*install, "bleak==3.1.0"], check=True)
    return python


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--guest", action="store_true", help="open the third baton in free mode")
    parser.add_argument("--single", action="store_true")
    parser.add_argument("--ensemble", action="store_true", help="open the shared two-part performance")
    parser.add_argument("--relay", action="store_true", help="open the two-player rhythm gallery")
    args = parser.parse_args()
    assemble_gallery()
    mode, port, path, devices = (("--single", 18773, "/single-gallery", ("Baton-IMU",)) if args.single or args.ensemble or args.relay else
                                 ("--duet", 8766, "/duet-gallery", DUET_ADDRESSES))
    if args.guest:
        mode, port, path, devices = "--guest", 18776, GUEST_PATH, ("Baton-IMU",)
    elif args.relay:
        path = "/single-gallery?players=2"
    elif args.ensemble:
        path = "/ensemble"
    url = f"http://127.0.0.1:{port}{path}"
    boards = existing_receiver(port, devices)
    if boards is not None:
        if args.single or args.relay or args.guest:
            conn = HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/duet/input.js")
                response = conn.getresponse()
                if response.status != 200 or response.read() != (HERE / "input.js").read_bytes():
                    raise RuntimeError("当前接收器提供旧版画廊。请在旧接收器终端按 Ctrl+C，再从本包启动画廊。")
                conn.request("GET", "/ensemble/poses")
                boards = json.loads(conn.getresponse().read(65536))["boards"]
            finally:
                conn.close()
        print("已复用本机蓝牙接收器。")
        for index, board in enumerate(boards, 1):
            age = board.get("age")
            live = board.get("connected") and age is not None and age < 0.8 and board.get("q")
            print(f"{index} 号棒  {board['device']}  {'实时姿态' if live else '等待连接或校准'}")
        print(url)
        webbrowser.open(url)
        return
    python = receiver_python()
    print("正在启动蓝牙接收器。使用期间请保留本窗口，按 Ctrl+C 可停止。", flush=True)
    opening = "--open-relay" if args.relay else "--open-ensemble" if args.ensemble else "--open-browser"
    subprocess.run([str(python), "-X", "utf8", "-u", str(HERE / "view_pose.py"),
                    mode, "--port", str(port), opening], check=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
