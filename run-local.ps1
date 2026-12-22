# Runs the app on this PC only, for debugging. Add -Demo for made-up data in its own database.
param([switch]$Demo)
Set-Location $PSScriptRoot
$python = '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { py -m venv .venv; & $python -m pip install -r requirements.txt }
if ($Demo) {
    $env:DB_PATH = 'demo.db'; $env:DEMO = '1'; $env:NO_LOGIN = '1'
    & $python demo.py
} else { $env:DB_PATH = 'finance.db'; $env:DEMO = ''; $env:NO_LOGIN = '' }
& $python -m uvicorn app:app --host 127.0.0.1 --port $(if ($Demo) { 28419 } else { 28418 })
