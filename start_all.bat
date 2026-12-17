@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYLAUNCHER_ALLOW_INSTALL="
set "CHECK=import sys; sys.exit(not ((3,13,7) <= sys.version_info < (3,14)))"
if exist "runtime\portable\.venv\Scripts\python.exe" (
    "runtime\portable\.venv\Scripts\python.exe" -I -S -c "%CHECK%" >nul 2>&1
    if not errorlevel 1 (
        set "PYTHON_EXE=runtime\portable\.venv\Scripts\python.exe"
        goto :launch
    )
)
py -3.13 -I -S -c "%CHECK%" >nul 2>&1
if not errorlevel 1 (
    py -3.13 -I -S -X utf8 -u tools\start_portable.py %*
    goto :done
)
for /f "delims=" %%P in ('where.exe python.exe 2^>nul') do (
    if /i not "%%~dpP"=="%LOCALAPPDATA%\Microsoft\WindowsApps\" (
        "%%P" -I -S -c "%CHECK%" >nul 2>&1
        if not errorlevel 1 (
            set "PYTHON_EXE=%%P"
            goto :launch
        )
    )
)
echo [ERROR] Install Python 3.13.7+ ^(3.13 series^) with pip and the Python launcher or PATH, then retry.
if "%~1"=="" pause
exit /b 1

:launch
"%PYTHON_EXE%" -I -S -X utf8 -u tools\start_portable.py %*
:done
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" if "%~1"=="" pause
exit /b %RESULT%
