@echo off
title Build Fuse Tools installer (MSI)
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py -3 build_msi.py) else (python build_msi.py)
echo.
pause
