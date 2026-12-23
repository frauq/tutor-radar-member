@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || goto failure
)
if not exist ".venv\installed-8ffbfb46a4" (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failure
    type nul > ".venv\installed-8ffbfb46a4"
)
set "mode=%~1"
if not defined mode set "mode=--start"
for %%m in (--tg --tg-login --sites --daily --status --top --leads --discover) do if "%mode%"=="%%m" goto run
if not exist ".venv\chromium-1.66.0" (
    ".venv\Scripts\python.exe" -m playwright install chromium || goto failure
    type nul > ".venv\chromium-1.66.0"
)
:run
".venv\Scripts\python.exe" -B -u -X utf8 member_radar.py "%mode%"
set "result=%errorlevel%"
pause
exit /b %result%
:failure
echo Installation failed. Check Python 3.12 and your Internet connection.
pause
exit /b 1
