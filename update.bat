@echo off
rem Double-click to import the newest FitNotes backup and watch files, then open the dashboard.
rem "update.bat quiet" skips the browser and the pause (for Task Scheduler).
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo The .venv folder is missing. See "Setup" in README.md.
  if /i not "%~1"=="quiet" pause
  exit /b 1
)
if /i "%~1"=="quiet" (
  ".venv\Scripts\python.exe" -m garmindash update --no-open
) else (
  ".venv\Scripts\python.exe" -m garmindash update
  pause
)
