@echo off
setlocal
title BOM Cut Sheets - Fuse Fabrication
cd /d "%~dp0"

set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY (
  python --version >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo Python is not installed on this computer.
  echo.
  echo   1. Go to  https://www.python.org/downloads/
  echo   2. Download and run the installer
  echo   3. IMPORTANT: tick "Add python.exe to PATH" on the first screen
  echo   4. Finish the install, then double-click this file again.
  echo.
  pause
  exit /b 1
)

if not exist ".setup_done" (
  echo First run: installing the pieces this tool needs. About a minute...
  echo.
  %PY% -m pip install --quiet --disable-pip-version-check reportlab pillow openpyxl xlrd anthropic pdfplumber
  if errorlevel 1 (
    echo.
    echo Install failed. Check that this computer is online, then try again.
    pause
    exit /b 1
  )
  echo done> ".setup_done"
)

%PY% bom_web.py
echo.
echo The program has stopped.
pause
