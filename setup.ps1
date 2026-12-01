<#
.SYNOPSIS
    Sets MCC Hub up on this machine: a virtual environment with its packages, ffmpeg, a login shortcut, and a first start.

.DESCRIPTION
    Safe to run again: it reuses the environment, updates the packages, and leaves an existing login shortcut alone
    unless -Force is given. See README.md for what the app needs.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\setup.ps1
#>
[CmdletBinding()]
param(
    [string]$VenvDir = (Join-Path $PSScriptRoot ".venv"),                                         # Where to create the virtual environment
    [string]$ShortcutPath = (Join-Path ([Environment]::GetFolderPath("Startup")) "mcc-hub.lnk"),  # The login shortcut
    [switch]$NoStartup,                                                                           # Don't add the login shortcut
    [switch]$Force,                                                                               # Replace an existing login shortcut
    [switch]$NoStart                                                                              # Don't start the app at the end
)

# Native commands' exit codes are checked as they run (Windows PowerShell can turn their stderr into errors)
$ErrorActionPreference = "Continue"
$MinPython = [version]"3.12"
$Port = 11200
$Url = "http://localhost:$Port"
$ClipsDir = Join-Path $env:USERPROFILE "Videos\NVIDIA\Halo  The Master Chief Collection"
$ReportsDir = Join-Path $env:USERPROFILE "AppData\LocalLow\MCC\Temporary"
$VidCoderDb = Join-Path $env:APPDATA "VidCoder\VidCoder.sqlite"

function Write-Step([string]$Text) { Write-Host "`n== $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text) { Write-Host "   $Text" -ForegroundColor Green }
function Write-Note([string]$Text) { Write-Host "   $Text" -ForegroundColor Yellow }

function Confirm-Choice([string]$Question) {
    $answer = Read-Host "   $Question [Y/n]"
    return ($answer -eq "" -or $answer -match "^(y|yes)$")
}

# The version of a Python command, or $null if it isn't a working Python (e.g. the Microsoft Store stub)
function Get-PythonVersion([string[]]$Command) {
    try {
        $exe, $rest = $Command
        $out = & $exe @rest -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out -match "^\d+\.\d+\.\d+$") { return [version]$out }
    } catch {}
    return $null
}

# Refreshes PATH from the registry, so tools installed by winget in this run can be found
function Update-Path {
    $env:Path = @(
        [Environment]::GetEnvironmentVariable("Path", "Machine"),
        [Environment]::GetEnvironmentVariable("Path", "User")
    ) -join ";"
}

# ffmpeg from PATH or winget's install folder (the same places the app looks)
function Find-FFmpeg {
    $onPath = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    if ($onPath) { return $onPath.Source }
    $packages = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    $found = Get-ChildItem -Path $packages -Filter ffmpeg.exe -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match "\\Gyan\.FFmpeg[^\\]*\\[^\\]+\\bin\\ffmpeg\.exe$" } |
        Sort-Object FullName -Descending | Select-Object -First 1
    if ($found) { return $found.FullName }
    return $null
}

function Test-AppRunning {
    try { $null = Invoke-RestMethod "$Url/api/jobs" -TimeoutSec 2; return $true } catch { return $false }
}

Set-Location $PSScriptRoot
Write-Host "MCC Hub setup in $PSScriptRoot"


Write-Step "Python $MinPython+"
$python = $null
foreach ($candidate in @(@("py", "-3"), @("python"), @("python3"))) {
    if (-not (Get-Command $candidate[0] -ErrorAction SilentlyContinue)) { continue }
    $version = Get-PythonVersion $candidate
    if ($version -and $version -ge $MinPython) { $python = $candidate; break }
    if ($version) { Write-Note "$($candidate -join ' ') is Python $version, too old" }
}
if (-not $python) {
    Write-Note "No Python $MinPython or newer found."
    if ((Get-Command winget -ErrorAction SilentlyContinue) -and (Confirm-Choice "Install Python 3.13 with winget?")) {
        winget install --id Python.Python.3.13 --exact --source winget
        Update-Path
        foreach ($candidate in @(@("py", "-3"), @("python"))) {
            $version = Get-PythonVersion $candidate
            if ($version -and $version -ge $MinPython) { $python = $candidate; break }
        }
    }
    if (-not $python) { throw "Install Python $MinPython+ from https://www.python.org/downloads/windows/, then run this again." }
}
Write-Ok "Using $($python -join ' ') (Python $(Get-PythonVersion $python))"


Write-Step "Virtual environment"
$venvPython = Join-Path $VenvDir "Scripts\python.exe"
$venvPythonw = Join-Path $VenvDir "Scripts\pythonw.exe"
if (Test-Path $venvPython) {
    Write-Ok "Reusing $VenvDir"
} else {
    $exe, $rest = $python
    & $exe @rest -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Couldn't create the virtual environment in $VenvDir" }
    Write-Ok "Created $VenvDir"
}


Write-Step "Packages"
& $venvPython -m pip install --disable-pip-version-check --quiet --upgrade pip
& $venvPython -m pip install --disable-pip-version-check --quiet --upgrade -r (Join-Path $PSScriptRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip couldn't install requirements.txt" }
Write-Ok "Installed requirements.txt"


Write-Step "ffmpeg"
$ffmpeg = Find-FFmpeg
if (-not $ffmpeg) {
    Write-Note "ffmpeg isn't installed, and the app won't start without it."
    if ((Get-Command winget -ErrorAction SilentlyContinue) -and (Confirm-Choice "Install ffmpeg (Gyan.FFmpeg) with winget?")) {
        winget install --id Gyan.FFmpeg --exact --source winget
        Update-Path
        $ffmpeg = Find-FFmpeg
    }
}
if ($ffmpeg) {
    Write-Ok "Found $ffmpeg"
    $filters = & $ffmpeg -hide_banner -filters 2>$null | Out-String
    if ($filters -notmatch "\blibvmaf\b") { Write-Note "This ffmpeg has no libvmaf, so the Compare page can't score encodes." }
} else {
    Write-Note "Install ffmpeg (winget install Gyan.FFmpeg, or put ffmpeg.exe and ffprobe.exe on PATH) before starting the app."
}


Write-Step "Other things the app uses"
if (Test-Path $VidCoderDb) {
    Write-Ok "Found VidCoder's presets"
} else {
    Write-Note "VidCoder's presets aren't there ($VidCoderDb). Encoding needs VidCoder with a preset named MCC (see README.md)."
}
if (Test-Path $ClipsDir) { Write-Ok "Found the clips folder" } else { Write-Note "No clips yet in $ClipsDir" }
if (Test-Path $ReportsDir) { Write-Ok "Found MCC's carnage report folder" } else { Write-Note "No MCC carnage reports yet in $ReportsDir" }


Write-Step "Login shortcut"
if ($NoStartup) {
    Write-Ok "Skipped (-NoStartup)"
} elseif ((Test-Path $ShortcutPath) -and -not $Force) {
    Write-Ok "Leaving the existing $ShortcutPath alone (-Force replaces it)"
} else {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($ShortcutPath)
    $link.TargetPath = $venvPythonw
    $link.Arguments = "-m mcc_hub"
    $link.WorkingDirectory = $PSScriptRoot
    $link.Description = "MCC Hub ($Url)"
    $link.Save()
    Write-Ok "Created $ShortcutPath"
}


Write-Step "Start"
if ($NoStart) {
    Write-Ok "Skipped (-NoStart)"
} elseif (Test-AppRunning) {
    Write-Ok "Already running at $Url (restart it to pick up changes: see README.md)"
} elseif (-not $ffmpeg) {
    Write-Note "Not started: install ffmpeg first."
} else {
    Start-Process -FilePath $venvPythonw -ArgumentList "-m", "mcc_hub" -WorkingDirectory $PSScriptRoot
    $up = $false
    foreach ($i in 1..30) {
        Start-Sleep -Seconds 1
        if (Test-AppRunning) { $up = $true; break }
    }
    if ($up) {
        Write-Ok "Running at $Url"
        Start-Process "$Url/stats"
    } else {
        Write-Note "It didn't answer within 30 s. See data\logs\mcc_hub.log, or run it with a console: $venvPython -m mcc_hub"
    }
}

Write-Host "`nDone." -ForegroundColor Green
