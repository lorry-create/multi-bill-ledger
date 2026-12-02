@echo off
setlocal
set PYTHONUTF8=1
cd /d "%~dp0"

set "PYTHON_EXE=python"
if exist "C:\pythonai\anaconda\python.exe" set "PYTHON_EXE=C:\pythonai\anaconda\python.exe"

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
    echo [ERROR] web\node_modules\vite\bin\vite.js not found!
    pause
    exit /b 1
)

echo Starting Backend API (http://127.0.0.1:8000)...
start "Guizhang Backend API" /D "backend" cmd /k "%PYTHON_EXE%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000

echo Starting Frontend Web (http://127.0.0.1:5173)...
start "Guizhang Frontend Web" /D "web" cmd /k node --max-old-space-size=1024 .\node_modules\vite\bin\vite.js --host 127.0.0.1 --port 5173

echo.
echo Waiting 3 seconds for services to start...
timeout /t 3 /nobreak >nul
start "" "http://127.0.0.1:5173/sync"
echo.
echo Done! Backend and Frontend windows have been opened.
echo Keep those two windows open, then use the browser page.
pause
