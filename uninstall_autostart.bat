@echo off
rem Removes the "Reachout" autostart task.
schtasks /Delete /F /TN "Reachout"
pause
