@echo off
setlocal
where py >nul 2>&1
if not errorlevel 1 (
    py -3.14 -B "%~dp0outputs\preview_dashboard.py" %*
) else (
    python -B "%~dp0outputs\preview_dashboard.py" %*
)
if errorlevel 1 (
    echo Check that Python 3.14 is installed. See README.md for the terminal command.
    pause
    exit /b 1
)
