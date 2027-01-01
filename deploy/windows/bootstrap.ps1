# One-command bootstrap for HongMai Studio on Windows:
# installs Python deps, downloads Clip Lab models, runs DB migrations, and builds frontend.
param(
    [ValidateSet('core', 'all')]
    [string]$Profile = 'all',
    [string]$ModelsFromDir = '',
    [switch]$SkipMigrate,
    [switch]$SkipFrontend
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not $UvExe) { throw 'uv.exe not found. Please install uv first: https://docs.astral.sh/uv/' }

$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
if (-not $env:UV_INDEX_URL) {
    $env:UV_INDEX_URL = 'https://mirrors.aliyun.com/pypi/simple/'
}

Write-Host '==> [1/4] Syncing Python backend dependencies (uv sync)...' -ForegroundColor Cyan
Set-Location $BackendDir
& $UvExe sync --python 3.12
if ($LASTEXITCODE -ne 0) { throw "uv sync failed (exit $LASTEXITCODE)" }

Write-Host "==> [2/4] Setting up Clip Lab local models (profile: $Profile)..." -ForegroundColor Cyan
$modelArgs = @('run', '--no-sync', '--python', '3.12', 'python', 'scripts/setup_models.py', '--profile', $Profile, '--mirror')
if ($ModelsFromDir) {
    $modelArgs += @('--from-dir', $ModelsFromDir)
}
& $UvExe @modelArgs
if ($LASTEXITCODE -ne 0) { throw "setup_models.py failed (exit $LASTEXITCODE)" }

if (-not $SkipMigrate) {
    Write-Host '==> [3/4] Running database migrations (alembic upgrade head)...' -ForegroundColor Cyan
    & $UvExe run --no-sync --python 3.12 alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "alembic upgrade head failed (exit $LASTEXITCODE)" }
} else {
    Write-Host '==> [3/4] Skipping database migrations.' -ForegroundColor Yellow
}

if (-not $SkipFrontend) {
    Write-Host '==> [4/4] Installing frontend dependencies & building dist...' -ForegroundColor Cyan
    if ($NodeDir -and (Test-Path $NodeDir)) {
        $env:PATH = $NodeDir + ';' + $env:PATH
    }
    Set-Location $FrontendDir
    & npm.cmd ci
    if ($LASTEXITCODE -ne 0) { throw "npm ci failed (exit $LASTEXITCODE)" }
    & npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw "npm run build failed (exit $LASTEXITCODE)" }
} else {
    Write-Host '==> [4/4] Skipping frontend build.' -ForegroundColor Yellow
}

Write-Host "`nBootstrap complete! Next steps:" -ForegroundColor Green
Write-Host "  1. Edit .env (FERNET_KEY, JWT_SECRET_KEY, DATABASE_URL, ARK_API_KEY, ARK_ENDPOINT_ID)."
Write-Host "  2. Run deploy\windows\install-tasks.ps1 (prod) or start_local.ps1 (dev)."
