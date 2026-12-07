@echo off
rem Used by the autostart task: starts Reachout without a console window and without opening the browser.
set "PYW=%~dp0..\..\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=C:\build\venv-sitecheck\Scripts\pythonw.exe"
start "" "%PYW%" -I "%~dp0run.py" --background
