$ErrorActionPreference = "Stop"

if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment..."
    python -m venv .venv
}

Write-Host "Activating virtual environment..."
. .\.venv\Scripts\Activate.ps1

Write-Host "Updating pip..."
python -m pip install -U pip

Write-Host "Installing dependencies..."
python -m pip install -r requirements.txt

Write-Host "Launching app..."
python src/main.py
