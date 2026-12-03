# Builds dist_installer\EmailVerifierUltimatorSetup.exe
# Needs: Python, "pip install pyinstaller pillow", and Inno Setup 6.
Set-Location $PSScriptRoot

$iscc = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { Write-Host "Inno Setup 6 not found: https://jrsoftware.org/isinfo.php"; exit 1 }

python make_icon.py
if ($LASTEXITCODE) { exit 1 }

python -m PyInstaller --noconfirm --clean --onedir --windowed --noupx --log-level WARN `
    --name EmailVerifierUltimator --icon assets\icon.ico --version-file version_info.txt `
    --add-data "assets\icon.ico;assets" --add-data "assets\icon.png;assets" email_verifier_gui.py
if ($LASTEXITCODE) { exit 1 }

& $iscc /Q installer.iss
if ($LASTEXITCODE) { exit 1 }
Write-Host "Built dist_installer\EmailVerifierUltimatorSetup.exe"
