# One-command open-source setup script for Mivi (Windows PowerShell)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
Set-Location $Root

Write-Host "Setting up Mivi in $Root" -ForegroundColor Cyan

# 1. Verify Python 3.10+
$PyExe = $null
foreach ($candidate in @("python", "py")) {
    if (Get-Command $candidate -ErrorAction SilentlyContinue) {
        if ($candidate -eq "py") {
            $ver = & py -3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $ver) {
                $parts = $ver.Trim().Split(".")
                if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 10)) {
                    $PyExe = @("py", "-3")
                    break
                }
            }
        } else {
            $ver = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $ver) {
                $parts = $ver.Trim().Split(".")
                if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 10)) {
                    $PyExe = @("python")
                    break
                }
            }
        }
    }
}

if (-not $PyExe) {
    Write-Host "[FAIL] Python 3.10+ was not found. Install Python 3.10+ from python.org and re-run setup.ps1." -ForegroundColor Red
    exit 1
}

# 2. Create .venv if missing
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
$VenvPythonW = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating virtual environment (.venv)..."
    if ($PyExe.Length -eq 2) {
        & $PyExe[0] $PyExe[1] -m venv (Join-Path $Root ".venv")
    } else {
        & $PyExe[0] -m venv (Join-Path $Root ".venv")
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[FAIL] Failed to create .venv." -ForegroundColor Red
        exit 1
    }
}

# 3. Install requirements
Write-Host "Installing Python dependencies..."
& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install -r (Join-Path $Root "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Host "[FAIL] Dependency installation failed." -ForegroundColor Red
    exit 1
}

# 4. Copy template config files only if missing
$Copies = @(
    @{ Src = ".env.example"; Dst = ".env" },
    @{ Src = "config.example.yaml"; Dst = "config.yaml" },
    @{ Src = "macros.example.yaml"; Dst = "macros.yaml" }
)
foreach ($pair in $Copies) {
    $srcPath = Join-Path $Root $pair.Src
    $dstPath = Join-Path $Root $pair.Dst
    if ((Test-Path $srcPath) -and -not (Test-Path $dstPath)) {
        Copy-Item $srcPath $dstPath
        Write-Host "Created $($pair.Dst) from $($pair.Src)"
    }
}

# 5. Generate local launch_mivi.vbs dynamically (zero hardcoded paths)
$VbsPath = Join-Path $Root "launch_mivi.vbs"
$MainPy = Join-Path $Root "main.py"
$VbsContent = 'CreateObject("Wscript.Shell").Run """' + $VenvPythonW + '"" ""' + $MainPy + '""", 0, False'
Set-Content -Path $VbsPath -Value $VbsContent -Encoding ASCII
Write-Host "Generated launch_mivi.vbs"

# 6. Optional Desktop shortcut for pinning to the Windows taskbar
$Answer = Read-Host "Create a Desktop shortcut for Mivi (for pinning to taskbar)? (Y/N)"
if ($Answer -match "^[Yy]") {
    $Desktop = [Environment]::GetFolderPath("Desktop")
    $ShortcutPath = Join-Path $Desktop "Mivi.lnk"
    $Shell = New-Object -ComObject WScript.Shell
    $Shortcut = $Shell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = "wscript.exe"
    $Shortcut.Arguments = "`"$VbsPath`""
    $Shortcut.WorkingDirectory = $Root
    $Shortcut.Description = "Launch Mivi Desktop Voice Assistant"
    $Shortcut.Save()
    Write-Host "Created Desktop shortcut: $ShortcutPath"
}

# 7. Run offline diagnostics
Write-Host "`nRunning Mivi diagnostics (offline)..." -ForegroundColor Cyan
& $VenvPython (Join-Path $Root "doctor.py") --no-network
Write-Host "`nSetup complete! Add your API keys to .env, then run:" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\python.exe main.py"
Write-Host "Optional: load chrome_extension/ in chrome://extensions (Developer Mode -> Load unpacked)."
