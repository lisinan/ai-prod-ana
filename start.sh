#!/bin/bash
# 本地启动脚本（macOS / Linux，建议先激活 conda env，如 pandaquant）
set -e
cd "$(dirname "$0")"
PY="${CONDA_PREFIX:+$CONDA_PREFIX/bin/}python3"
PORT="${PORT:-8000}"
echo "启动 AI 产业链投研系统 → http://127.0.0.1:${PORT}"
PORT="$PORT" "$PY" run.py
