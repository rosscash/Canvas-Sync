# ICL Daily Sync - installer-free Canvas -> Obsidian -> Google Drive chain.
# Replace the prior daily_canvas_sync.ps1 at the path already used by Task Scheduler.
# Python Canvas bridge and mirror scripts remain unchanged.
param(
    [switch]$Force,
    [switch]$MirrorOnly
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$canvasScript = Join-Path $root 'canvas_epub_sync.py'
$canvasConfig = Join-Path $root 'canvas_config.json'
$hookFile = Join-Path $root 'drive_mirror_hook.json'
$stateFolder = Join-Path $env:LOCALAPPDATA 'ICLCanvasScheduler'
$logFolder = Join-Path $stateFolder 'logs'
$lastAttemptFile = Join-Path $stateFolder 'last-automatic-attempt.txt'
$today = Get-Date -Format 'yyyy-MM-dd'

New-Item -ItemType Directory -Path $logFolder -Force | Out-Null
if (-not $Force -and -not $MirrorOnly) {
    if (Test-Path -LiteralPath $lastAttemptFile -PathType Leaf) {
        $previous = (Get-Content -LiteralPath $lastAttemptFile -Raw -ErrorAction Stop).Trim()
        if ($previous -eq $today) {
            Write-Host "The daily Canvas check was already attempted on $today."
            Write-Host 'For a manual retry, use sync_canvas_and_drive_now.bat.'
            exit 0
        }
    }
    # Mark before launching so repeated unlocks do not open more login windows.
    Set-Content -LiteralPath $lastAttemptFile -Value $today -Encoding ASCII
}

$logFile = Join-Path $logFolder ('icl-chain-' + $today + '.log')
$transcriptStarted = $false
$canvasResult = 0
$mirrorResult = 0
$python = Get-Command 'python.exe' -ErrorAction SilentlyContinue

try {
    try {
        Start-Transcript -LiteralPath $logFile -Append -ErrorAction Stop | Out-Null
        $transcriptStarted = $true
    } catch {
        Write-Host "Warning: could not start log: $($_.Exception.Message)" -ForegroundColor Yellow
    }

    Write-Host "ICL sync started: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
    Write-Host "Bridge folder: $root"
    Write-Host "Log: $logFile"
    if ($null -eq $python) {
        throw 'Python is unavailable in PATH. Open Command Prompt and run: python --version'
    }

    if (-not $MirrorOnly) {
        Write-Host ''
        Write-Host 'STEP 1/2 - Canvas to Obsidian' -ForegroundColor Cyan
        if (-not (Test-Path -LiteralPath $canvasScript -PathType Leaf)) {
            Write-Host "Missing Canvas Python script: $canvasScript" -ForegroundColor Red
            $canvasResult = 1
        } elseif (-not (Test-Path -LiteralPath $canvasConfig -PathType Leaf)) {
            Write-Host "Missing Canvas config: $canvasConfig" -ForegroundColor Red
            $canvasResult = 1
        } else {
            Write-Host 'Complete Imperial sign-in in Chromium if requested.'
            try {
                & $python.Source -u $canvasScript --sync
                $canvasResult = [int]$LASTEXITCODE
            } catch {
                $canvasResult = 1
                Write-Host "Canvas failed: $($_.Exception.Message)" -ForegroundColor Red
            }
        }
        Write-Host "Canvas exit code: $canvasResult"
    } else {
        Write-Host 'Mirror-only mode: Canvas will NOT download anything.' -ForegroundColor Cyan
    }

    Write-Host ''
    Write-Host 'STEP 2/2 - Obsidian notes to personal Google Drive' -ForegroundColor Cyan
    try {
        if (-not (Test-Path -LiteralPath $hookFile -PathType Leaf)) {
            throw 'Missing drive_mirror_hook.json. Run configure_mirror_link.bat once.'
        }
        $hook = Get-Content -LiteralPath $hookFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $mirrorScript = [string]$hook.mirror_script
        if ([string]::IsNullOrWhiteSpace($mirrorScript) -or
            -not (Test-Path -LiteralPath $mirrorScript -PathType Leaf)) {
            throw 'Mirror script path is invalid. Run configure_mirror_link.bat again.'
        }
        $mirrorConfig = Join-Path (Split-Path -Parent $mirrorScript) 'drive_mirror_config.json'
        if (-not (Test-Path -LiteralPath $mirrorConfig -PathType Leaf)) {
            throw 'drive_mirror_config.json is missing alongside obsidian_drive_mirror.py.'
        }
        & $python.Source -u $mirrorScript --sync
        $mirrorResult = [int]$LASTEXITCODE
    } catch {
        $mirrorResult = 1
        Write-Host "Mirror failed: $($_.Exception.Message)" -ForegroundColor Red
    }
    Write-Host "Mirror exit code: $mirrorResult"
} catch {
    Write-Host "Sync launcher failed: $($_.Exception.Message)" -ForegroundColor Red
    $mirrorResult = 1
} finally {
    if ($transcriptStarted) { Stop-Transcript | Out-Null }
}

Write-Host ''
if ($canvasResult -eq 0 -and $mirrorResult -eq 0) {
    Write-Host 'SUCCESS: local Canvas/Obsidian and Drive mirror steps completed.' -ForegroundColor Green
    Write-Host 'Google Drive for desktop may take additional time to upload changes.'
    exit 0
}
Write-Host "INCOMPLETE: Canvas=$canvasResult, Drive mirror=$mirrorResult" -ForegroundColor Yellow
Write-Host "Review the log: $logFile"
exit 1
