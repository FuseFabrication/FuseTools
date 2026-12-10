@echo off
title Sheet Metal Nesting Tool
cd /d "%~dp0"
set PY=python
%PY% --version >nul 2>&1
if errorlevel 1 set PY=py
%PY% --version >nul 2>&1
if errorlevel 1 (
  echo Python was not found. Please install it first - see HOW_TO_INSTALL.txt
  echo.
  pause
  exit /b 1
)
echo Checking required add-ons (first time takes a few minutes)...
%PY% -m pip install --quiet --disable-pip-version-check numpy scipy pillow matplotlib openpyxl
if errorlevel 1 (
  echo.
  echo Could not install the add-ons. Check your internet connection or ask IT.
  pause
  exit /b 1
)
echo.
echo Starting the nesting tool. Your web browser will open.
echo Leave this window open while you use the tool.
%PY% nest_tool.py
pause
