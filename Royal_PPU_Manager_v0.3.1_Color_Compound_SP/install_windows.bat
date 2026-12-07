@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -m pip install -r requirements.txt
if errorlevel 1 goto fail
echo.
echo Royal PPU ASM Bridge installed. Run start_gui.bat.
pause
exit /b 0
:fail
echo Installation failed. Python 3.10+ and Internet required.
pause
exit /b 1
