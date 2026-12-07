@echo off
rem Entry point on Windows: run.py with its own Python, from the venv that install.py made.
setlocal
rem UTF-8 for every file and pipe, whatever the system code page
set PYTHONUTF8=1
if defined CONSOLE_MODELS_VENV (
  set "V=%CONSOLE_MODELS_VENV%"
) else if defined CONSOLE_MODELS_HOME (
  set "V=%CONSOLE_MODELS_HOME%\venv"
) else (
  set "V=%LOCALAPPDATA%\console-models\venv"
)
if not exist "%V%\Scripts\python.exe" (
  echo console-models is not set up. Run once: py -3 "%~dp0install.py" 1>&2
  exit /b 1
)
"%V%\Scripts\python.exe" "%~dp0run.py" %*
