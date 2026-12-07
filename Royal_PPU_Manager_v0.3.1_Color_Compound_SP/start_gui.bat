@echo off
cd /d "%~dp0"
py -m ppu_manager.gui
if errorlevel 1 pause
