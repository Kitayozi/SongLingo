# Builds dist\SongLingo.exe (portable) and dist\SongLingo-Setup.exe (installer).
# Needs Python 3.11+ and, for the installer, Inno Setup 6: winget install JRSoftware.InnoSetup
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$work = Join-Path $env:TEMP 'songlingo-build'   # short path: Windows still limits long ones
$dist = Join-Path $root 'dist'
$python = Join-Path $work 'venv\Scripts\python.exe'

New-Item -ItemType Directory -Force $work, $dist | Out-Null
if (-not (Test-Path $python)) { python -m venv (Join-Path $work 'venv') }
& $python -m pip install -q --disable-pip-version-check -r "$root\requirements.txt" pyinstaller
if ($LASTEXITCODE) { throw 'pip failed' }

$jobs = foreach ($mode in 'onedir', 'onefile') {
    Start-Job -ArgumentList $python, $root, $work, $mode -ScriptBlock {
        param($python, $root, $work, $mode)
        $out = & $python -m PyInstaller --noconfirm --windowed "--$mode" --name SongLingo --log-level WARN `
            --icon "$root\assets\logo.ico" --version-file "$root\tools\version.txt" --add-data "$root\assets;assets" `
            --collect-submodules winrt --collect-binaries winrt --collect-binaries ctranslate2 --exclude-module tkinter `
            --distpath "$work\$mode\dist" --workpath "$work\$mode\work" --specpath "$work\$mode" "$root\main.py" 2>&1 |
            ForEach-Object { "$_" }
        if ($LASTEXITCODE) { throw "$mode failed: $($out | Select-Object -Last 5)" }
    }
}
$jobs | Wait-Job | Receive-Job
Copy-Item "$work\onefile\dist\SongLingo.exe" "$dist\SongLingo.exe" -Force

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
    & $iscc /Q "/DSource=$work\onedir\dist\SongLingo" "/DOut=$dist" "$root\tools\installer.iss"
    if ($LASTEXITCODE) { throw 'Inno Setup failed' }
} else { Write-Warning 'Inno Setup 6 not found: only the portable exe was built' }
Get-ChildItem $dist -Filter *.exe | Select-Object Name, @{ n = 'MB'; e = { [math]::Round($_.Length / 1MB, 1) } }
