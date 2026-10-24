[CmdletBinding()]
param(
    [switch]$Browser,
    [switch]$SkipBuild,
    [string]$RunDirectory,
    [string]$Plan
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root

# Keep this entry point on the same Controller/health-check path as Start-Workflow.cmd.
if (-not $SkipBuild) {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw 'V5.4 renderer build failed; Controller was not started.' }
}
$python = (Get-Command python -ErrorAction Stop).Source
$launcherArgs = @('scripts\workflow_launcher.py', 'start')
if ($RunDirectory) { $launcherArgs += @('--run-dir', $RunDirectory) }
if ($Plan) { $launcherArgs += @('--plan', $Plan) }
if ($Browser) { $launcherArgs += '--browser' }
& $python @launcherArgs
if ($LASTEXITCODE -ne 0) { throw "V5 workflow launcher failed with exit code $LASTEXITCODE." }
