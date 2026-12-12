@echo off
setlocal
cd /d "%~dp0"
title L4534A Pulsed-Magnet DAQ

if exist ".venv\Scripts\pythonw.exe" goto run

echo ============================================================
echo  First start: setting up the program (needs internet,
echo  takes a few minutes). This happens only once.
echo ============================================================
set "PYCMD="
where py >nul 2>nul && set "PYCMD=py -3"
if not defined PYCMD (where python >nul 2>nul && set "PYCMD=python")
if not defined PYCMD goto nopython

%PYCMD% -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail

:run
start "" ".venv\Scripts\pythonw.exe" main.py %*
exit /b 0

:nopython
echo.
echo Python 3.10 or newer was not found.
echo Install it from https://www.python.org/downloads/  (tick "Add python.exe to PATH"),
echo then double-click Start_DAQ.bat again.
pause
exit /b 1

:fail
echo.
echo Setup failed - see the messages above. Check the internet connection and run again.
if exist ".venv" rmdir /s /q ".venv"
pause
exit /b 1
