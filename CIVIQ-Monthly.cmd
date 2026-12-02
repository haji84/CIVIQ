@echo off
setlocal
cd /d "%~dp0"
set "CIVIQ_PYTHON=%LOCALAPPDATA%\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\pythonw.exe"
if exist "%CIVIQ_PYTHON%" (
    start "" "%CIVIQ_PYTHON%" -B -m civiq.attendance_ui
) else (
    py -3 -B -m civiq.attendance_ui
    if errorlevel 1 pause
)
