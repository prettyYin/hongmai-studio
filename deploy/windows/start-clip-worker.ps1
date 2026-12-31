# Starts the Clip Lab background worker and auto-restarts it if it crashes.
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not $UvExe) { throw 'uv.exe not found' }
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:UV_INDEX_URL = 'https://mirrors.aliyun.com/pypi/simple/'
Set-Location $BackendDir
$log = Join-Path $LogDir 'clip-worker.log'
while ($true) {
    Add-Content -Path $log -Value ("[{0}] starting clip_worker" -f (Get-Date -Format s)) -Encoding utf8
    & $UvExe run --no-sync --python 3.12 python -u -m app.clip_worker *>> $log
    Add-Content -Path $log -Value ("[{0}] clip_worker exited (code {1}), restarting in 5s" -f (Get-Date -Format s), $LASTEXITCODE) -Encoding utf8
    Start-Sleep -Seconds 5
}
