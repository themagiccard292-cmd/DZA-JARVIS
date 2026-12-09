# Installs JARVIS for the current Windows user. No administrator rights needed.
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\install.ps1
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$envDir = Join-Path $env:LOCALAPPDATA "JARVIS-env"

function Find-Python {
    foreach ($v in "3.13", "3.12") {
        try {
            $exe = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
        } catch { }
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    Write-Host "Python 3.12/3.13 not found. Installing Python 3.13 with winget..."
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget is not available. Install Python 3.13 from https://www.python.org/downloads/ (tick 'Add to PATH'), then run this script again."
    }
    winget install -e --id Python.Python.3.13 --scope user --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
    $python = Find-Python
    if (-not $python) { throw "Python was installed but is not visible yet. Open a NEW PowerShell window and run this script again." }
}
Write-Host "Using Python: $python"

if (-not (Test-Path (Join-Path $envDir "Scripts\python.exe"))) {
    & $python -m venv $envDir
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
}
$venvPy = Join-Path $envDir "Scripts\python.exe"
& $venvPy -m pip install --upgrade pip
& $venvPy -m pip install -e "$repo[voice,control]"
if ($LASTEXITCODE -ne 0) { throw "pip could not install JARVIS (see the messages above)." }

# put `jarvis` on the user's PATH
$scripts = Join-Path $envDir "Scripts"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($userPath -split ";") -notcontains $scripts) {
    [Environment]::SetEnvironmentVariable("Path", "$userPath;$scripts", "User")
    Write-Host "Added $scripts to your PATH. Open a NEW PowerShell window to use the 'jarvis' command."
}

& $venvPy -m jarvis init
Write-Host ""
Write-Host "Installed. Next:  jarvis doctor   then   jarvis run"
if (-not (Get-Command codex -ErrorAction SilentlyContinue)) {
    Write-Host "Optional: ChatGPT brain. Install Node.js, run 'npm install -g @openai/codex', then 'codex login' (choose ChatGPT)."
}
