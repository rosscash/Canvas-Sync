@echo off
setlocal
cd /d "%~dp0"
echo Link this EXISTING Canvas scheduler to your EXISTING Google Drive mirror...
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0configure_mirror_link.ps1"
echo.
if errorlevel 1 echo Link setup did not complete. Check message above.
pause
