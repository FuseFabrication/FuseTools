@echo off
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (python fuse_launcher.py) else (py -3 fuse_launcher.py)
if errorlevel 1 pause
