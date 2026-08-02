@echo off
cd /d %~dp0
if not exist .venv (
  py -3.11 -m venv .venv
)
call .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
if not exist .env copy .env.example .env
echo.
echo 请确认 .env 中已填写 DEEPSEEK_API_KEY
echo 浏览器访问 http://127.0.0.1:8000
uvicorn app.main:app --host 0.0.0.0 --port 8000
