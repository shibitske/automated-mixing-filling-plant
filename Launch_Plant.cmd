@echo off
setlocal
set "PLANT_PYTHON=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PLANT_PYTHON%" (
    echo For live sync, create the .venv and install the requirements using README.md.
    echo To browse synthetic sample history, double-click Preview_Dashboard.cmd.
    pause
    exit /b 1
)
start "" "%PLANT_PYTHON%" -B "%~dp0outputs\plant_launcher.pyw" %*
