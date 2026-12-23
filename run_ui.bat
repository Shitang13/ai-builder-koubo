@echo off
setlocal
cd /d "%~dp0"

if not "%~1"=="" goto custom

where python >nul 2>nul
if errorlevel 1 (
  echo [ai-koubo] "python" not found in PATH. Install Python 3.10+ or edit this bat.
  pause
  exit /b 1
)
echo [ai-koubo] Starting web UI at http://127.0.0.1:8765 (keep this window open, Ctrl+C to stop)
python ui_server.py --port 8765 --open
pause
exit /b 0

:custom
python ui_server.py %*
exit /b %errorlevel%
