@echo off
title Build Fuse Tools (Windows)
cd /d "%~dp0"
rem The STEP Viewer library (cadquery/OCP) has no build for the newest Python (3.14/3.15),
rem so prefer Python 3.13, then 3.12, then 3.11, then whatever 'python' is.
where py >nul 2>nul
if %errorlevel% neq 0 goto plain
py -3.13 --version >nul 2>nul
if %errorlevel%==0 (py -3.13 build_windows.py build & goto done)
py -3.12 --version >nul 2>nul
if %errorlevel%==0 (py -3.12 build_windows.py build & goto done)
py -3.11 --version >nul 2>nul
if %errorlevel%==0 (py -3.11 build_windows.py build & goto done)
:plain
python build_windows.py build
:done
echo.
pause
