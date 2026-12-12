# SPDX-License-Identifier: GPL-3.0-or-later
# Build the Windows installer and zip from this checkout -> packaging\windows\out\
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1 [-Python <python.exe>] [-NoInstaller]
# Needs Python 3.12 (python-rtmidi has no Windows wheels for newer versions) and Inno Setup 6
# (winget install JRSoftware.InnoSetup). Also used by the GitHub workflows.
param(
    [string]$Python = "",
    [switch]$NoInstaller
)
$ErrorActionPreference = "Stop"
$Here = $PSScriptRoot
$Root = (Resolve-Path "$Here\..\..").Path
$Build = "$Here\build"
$Out = "$Here\out"

function Invoke-Checked {
    $exe = $args[0]
    $rest = @($args | Select-Object -Skip 1)
    & $exe @rest
    if ($LASTEXITCODE -ne 0) { throw "$exe $rest failed with exit code $LASTEXITCODE" }
}

$Version = (Select-String -Path "$Root\smcmixer\__init__.py" -Pattern '^__version__ = "(.+)"').Matches[0].Groups[1].Value
Write-Host "SMC Mixer Control $Version"

# 1. Virtual environment with the runtime and build dependencies
$Venv = "$Build\venv"
if (-not (Test-Path "$Venv\Scripts\python.exe")) {
    if ($Python) { Invoke-Checked $Python -m venv $Venv }
    else { Invoke-Checked py -3.12 -m venv $Venv }
}
$Py = "$Venv\Scripts\python.exe"
Invoke-Checked $Py -m pip install --disable-pip-version-check -q --upgrade pip
Invoke-Checked $Py -m pip install --disable-pip-version-check -q -r "$Here\requirements-build.txt"

# 2. Icon, then the one-folder app
Invoke-Checked $Py "$Here\make_icon.py" "$Build\smc-mixer.ico"
Invoke-Checked $Py -m PyInstaller --noconfirm --clean --distpath "$Build\dist" --workpath "$Build\work" "$Here\smc-mixer.spec"
$App = "$Build\dist\smc-mixer"

# 3. Smoke test: the windowed exe has no console, so check its exit code (details in its log file)
$check = Start-Process -FilePath "$App\smc-mixer.exe" -ArgumentList "--check" -Wait -PassThru
if ($check.ExitCode -ne 0) {
    $log = "$env:LOCALAPPDATA\smc-mixer\smc-mixer.log"
    if (Test-Path $log) { Get-Content $log -Tail 40 }
    throw "smc-mixer.exe --check failed with exit code $($check.ExitCode)"
}
Write-Host "smc-mixer.exe --check: OK"

# 4. Zip and installer
New-Item -ItemType Directory -Force -Path $Out | Out-Null
$Zip = "$Out\SMC-Mixer-$Version-win64.zip"
if (Test-Path $Zip) { Remove-Item $Zip }
Compress-Archive -Path "$App\*" -DestinationPath $Zip
Write-Host "Wrote $Zip"

if (-not $NoInstaller) {
    $Iscc = (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source
    if (-not $Iscc) {
        foreach ($dir in @("${env:ProgramFiles(x86)}\Inno Setup 6", "$env:ProgramFiles\Inno Setup 6",
                           "$env:LOCALAPPDATA\Programs\Inno Setup 6")) {
            if (Test-Path "$dir\ISCC.exe") { $Iscc = "$dir\ISCC.exe"; break }
        }
    }
    if (-not $Iscc) { throw "Inno Setup 6 (ISCC.exe) not found: winget install JRSoftware.InnoSetup" }
    Invoke-Checked $Iscc /Q "/DAppVersion=$Version" "/DSourceDir=$App" "/O$Out" "$Here\smc-mixer.iss"
    Write-Host "Wrote $Out\SMC-Mixer-Setup-$Version.exe"
}
