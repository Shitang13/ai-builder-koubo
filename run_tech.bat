@echo off
setlocal
cd /d "%~dp0"

if not "%~1"=="" goto custom

if not exist ".env" (
  echo [ai-koubo] .env not found. Copy .env.example to .env and fill KOUBO_API_KEY first.
  pause
  exit /b 1
)
where python >nul 2>nul
if errorlevel 1 (
  echo [ai-koubo] "python" not found in PATH. Install Python 3.10+ or edit this bat.
  pause
  exit /b 1
)
echo [ai-koubo] Tech vertical: scanning every 600s. Keep this window open. Ctrl+C to stop.
python agent.py --vertical tech --loop --interval 600 --out-dir "%~dp0output\tech-koubo"
echo [ai-koubo] Agent exited.
pause
exit /b 0

:custom
python agent.py --vertical tech %*
exit /b %errorlevel%
