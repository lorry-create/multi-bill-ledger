@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set PYTHON_EXE=python
if exist "C:\pythonai\anaconda\python.exe" set PYTHON_EXE=C:\pythonai\anaconda\python.exe

echo ========================================================
echo   归账桌面一体启动（交互式桌面会话：支持网页一键控微信）
echo ========================================================
echo 正在启动后端 (http://127.0.0.1:8000) 与前端 (http://127.0.0.1:5173)...

start "Guizhang Backend API" /D "%~dp0backend" cmd /k "chcp 65001 >nul && %PYTHON_EXE% -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
start "Guizhang Frontend Web" /D "%~dp0web" cmd /k "chcp 65001 >nul && node --max-old-space-size=1024 .\node_modules\vite\bin\vite.js --host 127.0.0.1 --port 5173"

timeout /t 3 /nobreak >nul
start "" "http://127.0.0.1:5173/sync"
echo.
echo 已在桌面交互会话启动前后端！现在打开网页点击「一键启动本机助手」即可自动操控 PC 微信。
