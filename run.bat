@echo off
REM APC Macropad Launcher for Windows
REM
REM Usage:
REM   run.bat              -> Start engine (MIDI + OBS + LED)
REM   run.bat --gui        -> Open configuration editor
REM   run.bat --learn      -> MIDI learn mode
REM   run.bat --list       -> List MIDI devices

setlocal
set "SCRIPT_DIR=%~dp0"

python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: Python not found. Install Python 3.11+ and add to PATH.
    pause
    exit /b 1
)

REM Use project-local venv
if exist "%SCRIPT_DIR%venv\Scripts\python.exe" (
    set "PYTHON=%SCRIPT_DIR%venv\Scripts\python.exe"
    goto :run
)

REM Fall back to system Python
set "PYTHON=python"

:check_deps
%PYTHON% -c "import mido" 2>nul
if %errorlevel% neq 0 (
    echo Installing dependencies...
    %PYTHON% -m pip install --no-input -r "%SCRIPT_DIR%requirements.txt"
)

:run
%PYTHON% "%SCRIPT_DIR%main.py" %*
if %errorlevel% neq 0 (
    pause
)
endlocal
