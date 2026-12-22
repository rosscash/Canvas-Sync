@echo off
setlocal
cd /d "%~dp0"
echo TEST: Copy Obsidian notes to Google Drive. Canvas will not open.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0daily_canvas_sync.ps1" -MirrorOnly
set "rc=%errorlevel%"
echo.
echo Mirror exit code: %rc%
pause
exit /b %rc%
