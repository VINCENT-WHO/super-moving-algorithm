@echo off
setlocal
cd /d "%~dp0"
set "CAMERA_PYTHON=%~dp0..\.venv\Scripts\python.exe"
if not exist "%CAMERA_PYTHON%" (
    echo Project Python not found. See camera_preview.md for setup instructions.
    pause
    exit /b 1
)
"%CAMERA_PYTHON%" -B -X utf8 "%~dp0camera_preview.py" %*
set "CAMERA_EXIT=%ERRORLEVEL%"
if not "%CAMERA_EXIT%"=="0" pause
exit /b %CAMERA_EXIT%
