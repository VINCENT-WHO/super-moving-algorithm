@echo off
setlocal
cd /d "%~dp0"
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Missing project .venv. See tools\material_yolo.md
    pause
    exit /b 1
)
if not exist "%~dp0..\models\material_top_v1_1\best.pt" (
    echo Missing models\material_top_v1_1\best.pt
    pause
    exit /b 1
)
"%PY%" -B -X utf8 "%~dp0material_viewer.py" --yolo %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
exit /b %RC%
