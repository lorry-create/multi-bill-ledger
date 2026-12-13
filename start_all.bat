@echo off
setlocal
set PYTHONUTF8=1
cd /d "%~dp0"

set "PYTHON_EXE=python"
if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if exist "venv\Scripts\python.exe" set "PYTHON_EXE=%~dp0venv\Scripts\python.exe"
if exist "backend\.venv\Scripts\python.exe" set "PYTHON_EXE=%~dp0backend\.venv\Scripts\python.exe"
if "%PYTHON_EXE%"=="python" if exist "C:\pythonai\anaconda\python.exe" set "PYTHON_EXE=C:\pythonai\anaconda\python.exe"

echo ========================================================
echo   Guizhang Desktop Launcher (Interactive Session)
echo ========================================================
echo Working Dir: %CD%
echo Python:      %PYTHON_EXE%
echo.

if not exist "backend\app\main.py" (
    echo [ERROR] backend\app\main.py not found!
    pause
    exit /b 1
)
if not exist "web\node_modules\vite\bin\vite.js" (
    echo [ERROR] web\node_modules not found! Run "cd web && npm install" first.
    pause
    exit /b 1
)

echo Running database migration check...
pushd "%~dp0backend"
"%PYTHON_EXE%" -m app.migrate
if errorlevel 1 (
    popd
    echo [ERROR] Database migration failed! Check backend dependencies: pip install -r backend\requirements.txt
    pause
    exit /b 1
)
popd

echo Checking desktop auto-sync agent dependencies...
"%PYTHON_EXE%" -c "import httpx, apscheduler, watchdog, playwright, uiautomation, PIL, rapidocr_onnxruntime" >nul 2>&1
if errorlevel 1 (
    echo Installing desktop auto-sync agent dependencies ^(agent[windows]^)...
    "%PYTHON_EXE%" -m pip install -e "%~dp0agent[windows]"
    if errorlevel 1 (
        echo [WARN] Failed to install agent[windows]; web features still work, or install manually later.
    )
)

echo Starting Backend API (http://127.0.0.1:8000)...
start "Guizhang Backend API" /D "backend" cmd /k "chcp 65001 >nul && %PYTHON_EXE% -m uvicorn app.main:app --host 127.0.0.1 --port 8000"

echo Starting Frontend Web (http://127.0.0.1:5173)...
start "Guizhang Frontend Web" /D "web" cmd /k "chcp 65001 >nul && node --max-old-space-size=1024 .\node_modules\vite\bin\vite.js --host 127.0.0.1 --port 5173"

echo.
echo Waiting 3 seconds for services to start...
timeout /t 3 /nobreak >nul
start "" "http://127.0.0.1:5173/sync"
echo.
echo Done! Backend and Frontend windows have been opened.
echo Keep those two windows open, then use the browser page.
pause
