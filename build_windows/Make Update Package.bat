@echo off
title Make Fuse Tools update package
cd /d "%~dp0"
echo   S = scripts and settings only (small, fast - the usual update)
echo   F = full program (needed after a rebuild or a new library)
choice /c SF /n /m "Which package? [S/F] "
if errorlevel 2 (set MODE=full) else (set MODE=scripts)
where py >nul 2>nul
if %errorlevel%==0 (py -3 build_windows.py update %MODE%) else (python build_windows.py update %MODE%)
echo.
pause
