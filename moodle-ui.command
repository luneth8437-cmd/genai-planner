#!/bin/bash
set -e

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
python="$PWD/.venv/bin/python"
if [[ ! -x "$python" ]]; then
    printf '%s\n' '请先按 docs/INSTALL_MAC.md 安装 Python 依赖，再双击启动。' >&2
    exit 1
fi

exec "$python" -I -B "$PWD/tum_moodle_auto.py" ui "$@"
