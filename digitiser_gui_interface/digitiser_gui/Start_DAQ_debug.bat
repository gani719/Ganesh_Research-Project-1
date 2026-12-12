@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run Start_DAQ.bat once first to set the program up.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" main.py %*
echo.
echo (program closed)
pause
