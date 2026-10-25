param([Parameter(Mandatory=$true)][string]$RunDirectory)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Split-Path -Parent $MyInvocation.MyCommand.Path)).Path
$run = (Resolve-Path -LiteralPath $RunDirectory).Path

# Use Python's existing run-bound, authenticated shutdown path. This avoids
# unavailable .NET GetRelativePath on Windows PowerShell and never kills a PID.
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw 'Python was not found on PATH; cannot perform safe Controller shutdown.' }
$launcher = Join-Path $root 'scripts\workflow_launcher.py'
if (-not (Test-Path -LiteralPath $launcher)) { throw 'V5 workflow launcher is missing.' }
& $python.Source $launcher stop --run-dir $run
if ($LASTEXITCODE -ne 0) { throw "V5 Controller shutdown failed (exit code $LASTEXITCODE)." }
