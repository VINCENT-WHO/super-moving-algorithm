@echo off
cd /d "%~dp0"
"%~dp0..\.venv\Scripts\python.exe" -B -X utf8 measure_vision.py
pause
