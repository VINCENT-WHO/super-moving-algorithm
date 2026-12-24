@echo off
setlocal
cd /d "%~dp0"
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Project Python not found. Check the .venv directory.
    pause
    exit /b 1
)
"%PY%" -B -X utf8 "%~dp0top_annotation_editor.py" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
exit /b %RC%
