@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   归账桌面同步助手（PC 微信 4.0 账单自动下载 + 自动入账）
echo ========================================================
echo.
echo [1] 启动常驻同步助手（网页点「立即同步」或 Downloads 落盘即自动入账）
echo [2] 立即执行一次：自动点击 PC 微信「账单流水文件 -^> 查看详情 -^> 保存」并上传
echo [3] 立即扫描本机下载目录（Downloads）中已保存的微信账单并上传
echo [4] 绑定 / 更换设备同步令牌
echo.
set /p CHOICE=请选择操作编号 (1/2/3/4，默认 1): 
if "%CHOICE%"=="" set CHOICE=1

set PYTHON_EXE=python
if exist "C:\pythonai\anaconda\python.exe" set PYTHON_EXE=C:\pythonai\anaconda\python.exe

if "%CHOICE%"=="4" (
  set /p SYNC_TOKEN=请粘贴网页「自动同步 -^> 设备令牌」生成的 mbl_sync_xxx 令牌: 
  "%PYTHON_EXE%" -m bill_sync_agent.main --backend-url http://127.0.0.1:8000 --bind-token "%SYNC_TOKEN%"
  pause
  exit /b %ERRORLEVEL%
)

if "%CHOICE%"=="2" (
  echo 请确保电脑版微信已打开，5 秒内将自动点击「微信支付 -^> 账单流水文件 -^> 查看详情 -^> 保存」...
  "%PYTHON_EXE%" -m bill_sync_agent.main --backend-url http://127.0.0.1:8000 --download-wechat-bill
  pause
  exit /b %ERRORLEVEL%
)

if "%CHOICE%"=="3" (
  "%PYTHON_EXE%" -m bill_sync_agent.main --backend-url http://127.0.0.1:8000 --scan-inbox-now
  pause
  exit /b %ERRORLEVEL%
)

echo 正在后台常驻运行 bill-sync-agent（按 Ctrl+C 退出）...
"%PYTHON_EXE%" -m bill_sync_agent.main --backend-url http://127.0.0.1:8000 --daemon
pause
