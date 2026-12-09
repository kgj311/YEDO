#!/bin/sh
cd "$(dirname "$0")" || exit 1
for candidate in .venv/bin/python python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        exec "$candidate" -X utf8 duet/connect_duet.py --ensemble
    fi
done
if command -v uv >/dev/null 2>&1; then
    runtime=$(uv python find '>=3.10') && exec "$runtime" -X utf8 duet/connect_duet.py --ensemble
fi
echo '请先安装 Python 3.10 或更新版本，再重新打开此文件。'
exit 1
