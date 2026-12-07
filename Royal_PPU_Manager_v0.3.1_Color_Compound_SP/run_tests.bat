@echo off
cd /d "%~dp0"
py -m pip install pytest
if errorlevel 1 exit /b 1
py -m pytest tests -q
pause
