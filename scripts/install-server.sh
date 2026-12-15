#!/bin/bash
# 仓库和 App 使用同一个本机安装入口。只部署服务负载，不擅自启用第三方宿主。
set -eu
[[ $# == 0 ]] || { printf '用法：%s\n' "$0" >&2; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$HOME/.local/bin/python3.12"
[[ -x "$PY" ]] || PY="$(command -v python3.12 || true)"
[[ -x "$PY" ]] || { printf '请先安装 Python 3.12。\n' >&2; exit 1; }
exec "$PY" -I -B "$HERE/install_runtime.py"
