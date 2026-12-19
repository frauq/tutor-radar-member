@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || goto failure
)
if not exist ".venv\installed-2793806f67" (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failure
    ".venv\Scripts\python.exe" -m playwright install chromium || goto failure
    type nul > ".venv\installed-2793806f67"
)
set "mode=%~1"
if not defined mode set "mode=--start"
".venv\Scripts\python.exe" -B -u -X utf8 member_radar.py "%mode%"
set "result=%errorlevel%"
pause
exit /b %result%
:failure
echo Installation failed. Check Python 3.12 and your Internet connection.
pause
exit /b 1
