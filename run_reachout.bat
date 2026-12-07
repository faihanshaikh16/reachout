@echo off
rem Starts Reachout (or, when it is already running, just opens it in the browser).
rem Uses the app folder's own Python environment (C:\Reachout\.venv); the development copy falls back to
rem C:\build\venv-sitecheck.
set "PY=%~dp0..\..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=C:\build\venv-sitecheck\Scripts\python.exe"
if not exist "%PY%" (
  echo The Python environment is missing. Run setup.bat in C:\Reachout first.
  pause
  exit /b 2
)
"%PY%" -I "%~dp0run.py" %*
if errorlevel 1 pause
