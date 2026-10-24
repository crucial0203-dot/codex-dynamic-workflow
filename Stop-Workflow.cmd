@echo off
setlocal
cd /d "%~dp0"
if "%~1"=="" (
  echo Usage: Stop-Workflow.cmd --run-dir "<run directory reported by the launcher>"
  if "%V5_NO_PAUSE%"=="" pause
  exit /b 2
)
python scripts\workflow_launcher.py stop %*
if errorlevel 1 (
  echo.
  echo The Controller was not force-killed. Inspect the error and retry only for this recorded run.
  if "%V5_NO_PAUSE%"=="" pause
  exit /b 1
)
if "%V5_NO_PAUSE%"=="" pause
