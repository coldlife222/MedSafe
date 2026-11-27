@echo off
cd /d "%~dp0"
start "" python "web\serve.py" 8000
timeout /t 3 /nobreak >nul
start "" "http://localhost:8000"
echo MedSafe web server started. Open http://localhost:8000
echo Press any key to exit this window (server keeps running).
pause >nul
