@echo off
setlocal
cd /d "%~dp0"
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Missing Python environment. See tools\motion_panel.md
    pause
    exit /b 1
)
"%PY%" -B -X utf8 "%~dp0motion_panel.py"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%

