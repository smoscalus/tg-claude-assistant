@echo off
rem Keeps the assistant running: restarts it 15 s after it exits or crashes
rem (e.g. no internet yet right after boot). Started hidden by autostart.py.
cd /d "%~dp0.."
if not exist logs mkdir logs
set PYTHONIOENCODING=utf-8
:loop
echo [%date% %time%] starting assistant >> "logs\service.log"
".venv\Scripts\python.exe" -m assistant >> "logs\service.log" 2>&1
rem "timeout" fails without a console window; ping works as a 15 s sleep
ping -n 16 127.0.0.1 >nul
goto loop
