#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
# 常规虚拟环境带 pip：按 requirements 同步依赖。
# 镜像预装的 .venv 可能以 --without-pip 创建（依赖已由外部装好），
# 此时只要能导入 uvicorn/fastapi 就直接启动，避免 pip 缺失导致启动失败。
if .venv/bin/python -m pip --version >/dev/null 2>&1; then
  .venv/bin/python -m pip install -q -r requirements.txt
elif ! .venv/bin/python -c "import uvicorn, fastapi" >/dev/null 2>&1; then
  echo "后端依赖缺失，且 .venv 中没有 pip，请先执行：python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
