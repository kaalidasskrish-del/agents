@echo off
cd /d "%~dp0"
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
pip install -q -r platform\requirements.txt -r test-data-agent\requirements.txt
echo Open http://127.0.0.1:8080
python -m uvicorn app:app --app-dir platform --port 8080
pause
