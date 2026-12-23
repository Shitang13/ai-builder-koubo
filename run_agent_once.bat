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
  echo [ai-koubo] "python" not found in PATH. Install Python 3.10+ or edit this bat to use your python path.
  pause
  exit /b 1
)
echo [ai-koubo] Running one pass (auto mode)...
python agent.py --mode auto --out-dir "%~dp0output\ai-koubo"
echo [ai-koubo] Done.
pause
exit /b 0

:custom
python agent.py %*
exit /b %errorlevel%
