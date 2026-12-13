# Builds dist\Tarab.exe (one portable file, no installer needed).
# Requires Python 3.12+ from python.org. Run from this folder:  powershell -ExecutionPolicy Bypass -File build.ps1
#
# The virtual environment is created in a SHORT path (%LOCALAPPDATA%\mlt-venv): Qt cannot load its
# plugins when the full path to them is longer than Windows' 260-character limit.
$ErrorActionPreference = "Stop"
$venv = Join-Path $env:LOCALAPPDATA "mlt-venv"
if (-not (Test-Path "$venv\Scripts\python.exe")) {
    py -3 -m venv $venv
}
& "$venv\Scripts\python.exe" -m pip install --upgrade pip
& "$venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller
$work = Join-Path $env:TEMP "mlt-build"
& "$venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name Tarab --icon "$PSScriptRoot\musiclib\assets\icon.ico" --add-data "$PSScriptRoot\musiclib\assets;musiclib\assets" --workpath $work --specpath $work --distpath "$PSScriptRoot\dist" `
    --paths "$PSScriptRoot" "$PSScriptRoot\app.py"
Write-Host "Built: $PSScriptRoot\dist\Tarab.exe"
