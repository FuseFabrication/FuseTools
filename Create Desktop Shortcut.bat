@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Fuse Tools.lnk'); $s.TargetPath='%~dp0Start Fuse Tools.bat'; $s.WorkingDirectory='%~dp0'; $s.IconLocation='%~dp0assets\fuse_icon.ico'; $s.WindowStyle=7; $s.Save()"
if errorlevel 1 (echo Could not create the shortcut.) else (echo Done. A "Fuse Tools" shortcut is now on your Desktop.)
echo You can right-click it to pin to the taskbar or Start.
pause
