@echo off
setlocal
cd /d "%~dp0"
set "DETECTION_PYTHON=%~dp0..\.venv\Scripts\python.exe"
if not exist "%DETECTION_PYTHON%" (
    echo Project Python not found.
    echo Create .venv and install tools\requirements-camera.txt first.
    pause
    exit /b 1
)
"%DETECTION_PYTHON%" -X utf8 "%~dp0material_viewer.py" %*
set "DETECTION_EXIT=%ERRORLEVEL%"
if not "%DETECTION_EXIT%"=="0" pause
exit /b %DETECTION_EXIT%
