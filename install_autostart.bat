@echo off
rem Creates a Task Scheduler entry "Reachout" that starts the app in the background when you log in to Windows.
rem It sends only inside the send window, only approved messages, and only while "Start sending" is on.
schtasks /Create /F /SC ONLOGON /TN "Reachout" /TR "\"%~dp0run_background.bat\"" /RL LIMITED
if %ERRORLEVEL% neq 0 (
  echo Could not create the task.
  pause
  exit /b 1
)
echo Done. Reachout will start in the background at your next login. Open it with run_reachout.bat.
pause
