@echo off
rem Re-creates Reachout's protected key from your saved recovery key (needed only when Reachout says it cannot read its key).
set "PY=%~dp0..\..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=C:\build\venv-sitecheck\Scripts\python.exe"
if not exist "%PY%" (
  echo The Python environment is missing. Run setup.bat in C:\Reachout first.
  pause
  exit /b 2
)
"%PY%" -I "%~dp0run.py" --recover
pause
