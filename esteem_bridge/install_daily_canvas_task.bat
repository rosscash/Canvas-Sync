@echo off
setlocal
cd /d "%~dp0"
echo Installing ICL Canvas daily sync for the CURRENT Windows user...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_daily_canvas_task.ps1"
if errorlevel 1 (
    echo.
    echo Installation failed. Read the error above. Your existing Canvas files have not been changed.
) else (
    echo.
    echo Installation finished. It will next run on Windows login or unlock, at most once per day.
)
pause
