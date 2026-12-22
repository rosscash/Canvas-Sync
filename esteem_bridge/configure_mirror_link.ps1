# One-time link between the Canvas scheduler folder and your EXISTING working Drive mirror.
# Does not change Windows Task Scheduler, the Obsidian vault, or cloud permissions.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$hookFile = Join-Path $root 'drive_mirror_hook.json'
try {
    Add-Type -AssemblyName System.Windows.Forms
    $pick = New-Object System.Windows.Forms.OpenFileDialog
    $pick.Title = 'Select your existing obsidian_drive_mirror.py file'
    $pick.Filter = 'Python files (*.py)|*.py'
    $pick.FileName = 'obsidian_drive_mirror.py'
    if (Test-Path -LiteralPath (Join-Path $env:USERPROFILE 'Downloads') -PathType Container) {
        $pick.InitialDirectory = Join-Path $env:USERPROFILE 'Downloads'
    }
    if ($pick.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
        Write-Host 'Cancelled; no changes made.'
        exit 1
    }
    $scriptPath = $pick.FileName
    if ((Split-Path -Leaf $scriptPath) -ne 'obsidian_drive_mirror.py') {
        throw 'Select obsidian_drive_mirror.py (not canvas_epub_sync.py).'
    }
    $mirrorCfgFile = Join-Path (Split-Path -Parent $scriptPath) 'drive_mirror_config.json'
    if (-not (Test-Path -LiteralPath $mirrorCfgFile -PathType Leaf)) {
        throw 'The mirror configuration must be next to obsidian_drive_mirror.py. Choose the already configured mirror script.'
    }
    $cfg = Get-Content -LiteralPath $mirrorCfgFile -Raw -Encoding UTF8 | ConvertFrom-Json
    $dest = [string]$cfg.drive_mirror_root
    $source = [string]$cfg.obsidian_vault
    if (-not (Test-Path -LiteralPath $dest -PathType Container)) {
        throw "Google Drive target is not accessible: $dest. Start Google Drive for desktop and retry."
    }
    if (-not (Test-Path -LiteralPath $source -PathType Container)) {
        throw "Obsidian vault is not accessible: $source"
    }
    Write-Host ''
    Write-Host "Obsidian source: $source"
    Write-Host "Drive destination: $dest"
    Write-Host "Mirror script: $scriptPath"
    Write-Host ''
    $confirm = Read-Host 'Is this your intended PERSONAL Google Drive mirror? Type YES'
    if ($confirm -ne 'YES') {
        Write-Host 'Cancelled; no changes made.'
        exit 1
    }
    @{ mirror_script = $scriptPath } | ConvertTo-Json -Depth 2 |
        Set-Content -LiteralPath $hookFile -Encoding UTF8
    Write-Host "SUCCESS: created $hookFile" -ForegroundColor Green
    Write-Host 'Next: run test_drive_mirror_now.bat.'
} catch {
    Write-Host "SETUP FAILED: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
