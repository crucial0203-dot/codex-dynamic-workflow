param([switch]$Browser, [switch]$SkipBuild, [string]$RunDirectory)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

if (-not (Test-Path (Join-Path $root 'node_modules\vite\bin\vite.js'))) {
    throw 'Vite dependencies are missing. Run npm install in the V5.0 project folder when the package registry is available.'
}
if (-not $SkipBuild) {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw 'V5.0 renderer build failed.' }
}

$resuming = [bool]$RunDirectory
if ($resuming) {
    $runDir = (Resolve-Path -LiteralPath $RunDirectory).Path
    $relative = [IO.Path]::GetRelativePath($root, $runDir)
    if ($relative.StartsWith('..') -or [IO.Path]::IsPathRooted($relative)) { throw 'Run directory must be inside this isolated V5 project.' }
    if (-not (Test-Path -LiteralPath (Join-Path $runDir 'state.json')) -or -not (Test-Path -LiteralPath (Join-Path $runDir 'v5-run.json'))) { throw 'Run directory does not contain a registered V5 state.' }
} else {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $runDir = Join-Path $root "runs\daily-$stamp"
    New-Item -ItemType Directory -Path $runDir -ErrorAction Stop | Out-Null
}
$launchId = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$stdout = Join-Path $runDir "controller-$launchId.stdout.log"
$stderr = Join-Path $runDir "controller-$launchId.stderr.log"
$python = (Get-Command python -ErrorAction Stop).Source
$service = Join-Path $root 'controller\service.py'
$tokenFile = Join-Path $runDir 'controller-token.txt'
if (-not (Test-Path -LiteralPath $tokenFile)) {
    $tokenValue = (& $python -c 'import secrets; print(secrets.token_urlsafe(32))').Trim()
    if ($LASTEXITCODE -ne 0 -or -not $tokenValue) { throw 'Could not create a local Controller token.' }
    [IO.File]::WriteAllText($tokenFile, $tokenValue, [Text.UTF8Encoding]::new($false))
    $icacls = Get-Command icacls.exe -ErrorAction SilentlyContinue
    if ($icacls) {
        & $icacls.Source $tokenFile '/inheritance:r' '/grant:r' "$($env:USERNAME):(R,W)" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Could not restrict the isolated Controller token file ACL.' }
    }
    $tokenValue = $null
}
$process = $null
$recordPath = Join-Path $runDir 'controller-process.json'
if ($resuming -and (Test-Path -LiteralPath $recordPath)) {
    $oldRecord = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
    try {
        $oldProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $($oldRecord.pid)" -ErrorAction Stop
        if ($oldProcess -and $oldProcess.CommandLine -like '*controller\service.py*' -and $oldProcess.CommandLine -like ('*' + $runDir + '*')) {
            $stateOnDisk = Get-Content -LiteralPath (Join-Path $runDir 'state.json') -Raw | ConvertFrom-Json
            $probe = Invoke-WebRequest -Uri ($oldRecord.url.TrimEnd('/') + '/') -TimeoutSec 2 -UseBasicParsing
            if ($stateOnDisk.run_id -eq $oldRecord.run_id -and $probe.StatusCode -eq 200) { $process = Get-Process -Id $oldRecord.pid -ErrorAction Stop; $ready = [pscustomobject]@{url=$oldRecord.url;run_id=$oldRecord.run_id;pid=$oldRecord.pid} }
        }
    } catch { $process = $null; $ready = $null }
}
if (-not $ready) {
    $process = Start-Process -FilePath $python -ArgumentList @('-u', $service, '--run-dir', $runDir, '--port', '0', '--serve-ui', '--token-file', $tokenFile) -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
}

if (-not $ready) {
    for ($i = 0; $i -lt 100; $i++) {
        if ($process.HasExited) { throw "Controller exited; see $stderr" }
        if (Test-Path $stdout) {
            $line = Get-Content -LiteralPath $stdout -Tail 10 | Where-Object { $_ -match '"event"\s*:\s*"READY"' } | Select-Object -Last 1
            if ($line) { $ready = $line | ConvertFrom-Json; break }
        }
        Start-Sleep -Milliseconds 150
    }
}
if (-not $ready) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue; throw "Controller did not become ready; see $stderr" }
[pscustomobject]@{pid=$ready.pid; run_id=$ready.run_id; url=$ready.url; mode='edge-app'; token_file=$tokenFile; controller_log=$stdout; started_at=(Get-Date).ToUniversalTime().ToString('o')} | ConvertTo-Json | Set-Content -LiteralPath $recordPath -Encoding utf8
try {
    if ($Browser) { Start-Process $ready.url -ErrorAction Stop; $openStatus = 'browser-tab-requested' }
    else {
        $edge = Get-Command msedge.exe -ErrorAction SilentlyContinue
        if (-not $edge) {
            $edgePath = @((Join-Path $env:ProgramFiles 'Microsoft\Edge\Application\msedge.exe'),(Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'),(Join-Path $env:LOCALAPPDATA 'Microsoft\Edge\Application\msedge.exe')) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
            if (-not $edgePath) { throw 'Microsoft Edge executable was not found.' }
            $edgeExe = $edgePath
        } else { $edgeExe = $edge.Source }
        Start-Process -FilePath $edgeExe -ArgumentList @("--app=$($ready.url)") -ErrorAction Stop | Out-Null
        $openStatus = 'edge-app-window-requested'
    }
} catch {
    $openStatus = 'browser-open-blocked'
    $message = $_.Exception.Message
    $message | Set-Content -LiteralPath (Join-Path $runDir 'browser-open-error.txt') -Encoding utf8
    Write-Output "Browser could not be opened automatically: $message"
}
Write-Output "V5 isolated workflow URL: $($ready.url)"
Write-Output "Browser launch status: $openStatus"
Write-Output "run_id=$($ready.run_id)"
Write-Output "Controller PID=$($ready.pid). Close the Edge app window to leave the run available; reopen with Start-Workflow.ps1 -RunDirectory `"$runDir`". Stop only the Controller with Stop-Workflow.ps1 -RunDirectory `"$runDir`"."
