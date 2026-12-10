@echo off
title Sym to DXF
rem Starts Sym to DXF. Drag a job folder onto this file to open that folder directly.
where py >nul 2>nul
if %errorlevel%==0 (
  py "%~dp0sym_to_dxf.py" %*
) else (
  python "%~dp0sym_to_dxf.py" %*
)
if errorlevel 1 (
  echo.
  echo Sym to DXF stopped with an error. If it says Python was not found, install Python from python.org.
  pause
)
