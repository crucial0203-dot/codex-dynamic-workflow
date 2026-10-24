param([Parameter(Mandatory=$true)][string]$RunDirectory)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath (Split-Path -Parent $MyInvocation.MyCommand.Path)).Path
$run=(Resolve-Path -LiteralPath $RunDirectory).Path
 $relative=[IO.Path]::GetRelativePath($root,$run)
if($relative.StartsWith('..') -or [IO.Path]::IsPathRooted($relative)){throw 'Refusing to stop a process record outside the V5 isolated project.'}
$recordPath=Join-Path $run 'controller-process.json'
if(-not (Test-Path -LiteralPath $recordPath)){throw 'No V5.0 controller process record was found.'}
$record=Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
$proc=Get-CimInstance Win32_Process -Filter "ProcessId = $($record.pid)" -ErrorAction Stop
if(-not $proc -or $proc.CommandLine -notlike '*controller\service.py*' -or $proc.CommandLine -notlike ('*' + $run + '*')){throw 'PID identity does not match the recorded V5 controller; refusing termination.'}
Stop-Process -Id $record.pid -ErrorAction Stop
Write-Output "Stopped isolated Controller PID $($record.pid) for run $($record.run_id). Edge windows were not terminated."
