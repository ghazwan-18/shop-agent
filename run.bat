@echo off
cd /d "%~dp0"
echo Starting the shop agent...
set PY=py
where py >nul 2>nul || set PY=python
%PY% server.py
if errorlevel 1 echo Could not start. Install Python from python.org, then try again.
pause
