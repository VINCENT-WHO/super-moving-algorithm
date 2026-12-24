@echo off
setlocal
cd /d "%~dp0"
"%~dp0..\.venv\Scripts\python.exe" -B -X utf8 competition_viewer.py
if errorlevel 1 pause
