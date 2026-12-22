@echo off
setlocal
cd /d "%~dp0"
echo MANUAL FULL SYNC: Canvas -^> Obsidian -^> Google Drive.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0daily_canvas_sync.ps1" -Force
set "rc=%errorlevel%"
echo.
echo Combined sync exit code: %rc%
pause
exit /b %rc%
