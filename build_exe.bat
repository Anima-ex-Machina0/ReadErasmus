@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" "packaging\build_release.py"
if errorlevel 1 (
    echo Build failed!
    pause
    exit /b 1
)
echo Done! Release files are in .\release\
pause
