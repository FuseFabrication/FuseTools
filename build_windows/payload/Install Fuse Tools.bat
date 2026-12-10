@echo off
title Install Fuse Tools
set "SRC=%~dp0"
if "%SRC:~-1%"=="\" set "SRC=%SRC:~0,-1%"
set "DST=%LOCALAPPDATA%\FuseTools"
if /I "%SRC%"=="%DST%" goto shortcut
echo Installing Fuse Tools to %DST% ...
robocopy "%SRC%" "%DST%" /E /R:2 /W:1 /NFL /NDL /NJH /NJS /NP
if errorlevel 8 (
  echo.
  echo The copy failed. Close Fuse Tools if it is open and try again.
  pause
  exit /b 1
)
:shortcut
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Fuse Tools.lnk'); $s.TargetPath='%DST%\FuseTools.exe'; $s.WorkingDirectory='%DST%'; $s.IconLocation='%DST%\assets\fuse_icon.ico'; $s.Save()"
echo.
echo Done. Use the Fuse Tools icon on the Desktop to start it.
pause
