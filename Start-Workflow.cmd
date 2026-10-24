@echo off
setlocal
cd /d "%~dp0"
python scripts\workflow_launcher.py start %*
if errorlevel 1 (
  echo.
  echo Workflow launch failed. See the message above; no unrelated Edge windows were changed.
  if "%V5_NO_PAUSE%"=="" pause
  exit /b 1
)
echo.
echo Close the Edge app window to leave the Controller and run active.
echo Reopen the same run with: Start-Workflow.cmd --run-dir "<run directory from output>"
if "%V5_NO_PAUSE%"=="" pause
