@echo off
title DXF to RADAN SYM
REM Double-click to start. Your browser opens the converter page.
REM Leave this window open while you work; close it to stop the tool.
set "SCRIPT=%~dp0dxf_to_radan_sym.py"
where py >nul 2>nul
if not errorlevel 1 goto usepy
where python >nul 2>nul
if not errorlevel 1 goto usepython
echo Python isn't installed. Get it from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during install. See READ ME.txt.
pause
goto :eof
:usepy
py -3 "%SCRIPT%"
goto end
:usepython
python "%SCRIPT%"
:end
if errorlevel 1 pause
