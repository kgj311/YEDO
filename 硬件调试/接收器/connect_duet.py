"""Start the two-baton receiver or open the one already running on this PC."""
import json
import subprocess
import sys
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from view_pose import DUET_ADDRESSES


BASE = "http://127.0.0.1:8766"
HERE = Path(__file__).resolve().parent


def existing_receiver():
    conn = HTTPConnection("127.0.0.1", 8766, timeout=3)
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
            if (data["transport"] == "BLE" and
                    tuple(board["device"] for board in boards) == DUET_ADDRESSES):
                return boards
    except (HTTPException, OSError, ValueError, KeyError, TypeError):
        pass
    finally:
        conn.close()
    raise RuntimeError("本机 8766 端口已被其他服务或单棒接收器占用。请先关闭占用该端口的程序，再启动双棒。")


def receiver_python():
    env_dir = HERE.parent / ".venv"
    python = env_dir / "Scripts" / "python.exe"
    if not python.is_file():
        print("首次启动，正在创建接收器的 Python 环境……", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(env_dir)], check=True)
    if subprocess.run([str(python), "-c", "import sys; sys.exit(sys.version_info < (3, 10))"]).returncode:
        raise RuntimeError("本包的 .venv 无法运行 Python 3.10+。请将包解压到新目录后重新启动。")
    check = "from importlib.metadata import version; import bleak, sys; sys.exit(version('bleak') != '3.1.0')"
    if subprocess.run([str(python), "-c", check], stderr=subprocess.DEVNULL).returncode:
        subprocess.run([str(python), "-m", "pip", "install", "bleak==3.1.0"], check=True)
    return python


def main():
    boards = existing_receiver()
    if boards is not None:
        print("已复用本机双棒接收器。")
        for index, board in enumerate(boards, 1):
            age = board.get("age")
            live = board.get("connected") and age is not None and age < 0.8 and board.get("q")
            print(f"{index} 号棒  {board['device']}  {'实时姿态' if live else '等待连接或校准'}")
        print(f"{BASE}/duet")
        webbrowser.open(f"{BASE}/duet")
        return
    python = receiver_python()
    print("正在启动双棒蓝牙接收器。使用期间请保留本窗口，按 Ctrl+C 可停止。", flush=True)
    subprocess.run([str(python), "-X", "utf8", "-u", str(HERE / "view_pose.py"),
                    "--duet", "--open-browser"], check=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
