@echo off
cd /d "%~dp0"
if not exist canvas_config.json copy canvas_config.example.json canvas_config.json
python -m pip install -r requirements_canvas.txt
if errorlevel 1 goto :fail
python -m playwright install chromium
if errorlevel 1 goto :fail
python canvas_epub_sync.py --setup
pause
exit /b 0
:fail
echo Installation unsuccessful. Open PowerShell and check the error messages.
pause
exit /b 1
