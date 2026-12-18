param([int]$Port = 8765, [switch]$Setup)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not (Test-Path .venv/Scripts/python.exe)) {
        python -m venv .venv
        if ($LASTEXITCODE) { throw 'Python 3.11+ is required.' }
        $Setup = $true
    }
    if ($Setup) {
        .venv/Scripts/python.exe -m pip install -r backend/requirements.txt
        if ($LASTEXITCODE) { throw 'Python dependency installation failed.' }
        npm.cmd --prefix frontend ci --ignore-scripts
        if ($LASTEXITCODE) { throw 'npm ci failed.' }
    }
    if ($Setup -or -not (Test-Path frontend/dist/index.html)) {
        npm.cmd --prefix frontend run build
        if ($LASTEXITCODE) { throw 'Frontend build failed.' }
    }
    .venv/Scripts/python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port $Port --no-access-log --no-proxy-headers
    if ($LASTEXITCODE) { throw 'SecLog failed to start.' }
} finally {
    Pop-Location
}
