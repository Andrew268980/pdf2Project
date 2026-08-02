#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
test -f .env || cp .env.example .env
echo "请确认 .env 中已填写 DEEPSEEK_API_KEY"
uvicorn app.main:app --host 0.0.0.0 --port 8000
