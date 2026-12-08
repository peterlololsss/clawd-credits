@echo off
rem Entry point on Windows: run.py with any Python 3.9 or newer. Standard library only, nothing to install.
setlocal
rem UTF-8 for every file and pipe, whatever the system code page
set PYTHONUTF8=1
if defined CONSOLE_MODELS_PYTHON (
  "%CONSOLE_MODELS_PYTHON%" "%~dp0run.py" %*
  exit /b %ERRORLEVEL%
)
where py >nul 2>nul && (
  py -3 "%~dp0run.py" %*
  exit /b %ERRORLEVEL%
)
python "%~dp0run.py" %*
