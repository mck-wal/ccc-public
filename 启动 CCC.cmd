@echo off
setlocal
cd /d "%~dp0"
if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\pythonw.exe" (
  start "" "%LOCALAPPDATA%\Python\pythoncore-3.14-64\pythonw.exe" -B "%~dp0CCC.pyw"
  exit /b
)
start "" pythonw.exe -B "%~dp0CCC.pyw"
