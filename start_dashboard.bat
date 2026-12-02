@echo off
cd /d "%~dp0"
set "PY_CMD="
for /d %%D in ("%LOCALAPPDATA%\Python\pythoncore-*") do (
    if exist "%%D\python.exe" set "PY_CMD=%%D\python.exe"
)
if not defined PY_CMD (
    for /f "delims=" %%P in ('py -c "import sys; print(sys.executable)" 2^>nul') do set "PY_CMD=%%P"
)
if not defined PY_CMD set "PY_CMD=python"
echo Using Python: %PY_CMD%
"%PY_CMD%" scripts\run_server.py %*
if errorlevel 1 (
    echo.
    echo [ERROR] Failed to start dashboard. Check dependencies: "%PY_CMD%" -m pip install -r requirements.txt
    pause
)
