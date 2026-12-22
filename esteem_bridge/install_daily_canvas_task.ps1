# Installs a current-user-only, interactive Windows Task Scheduler task.
# It launches on Windows sign-in or workstation unlock. The runner limits it
# to one automatic attempt per local calendar day.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$runner = Join-Path $root 'daily_canvas_sync.ps1'
$bridge = Join-Path $root 'canvas_epub_sync.py'
$config = Join-Path $root 'canvas_config.json'
$taskName = 'ICL Canvas Daily Sync'

foreach ($item in @($runner, $bridge, $config)) {
    if (-not (Test-Path -LiteralPath $item -PathType Leaf)) {
        throw "Missing required file: $item`nCopy the scheduler files into the EXISTING esteem_bridge folder before installing."
    }
}

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$service = New-Object -ComObject 'Schedule.Service'
$service.Connect()
$folder = $service.GetFolder('\')
$task = $service.NewTask(0)

$task.RegistrationInfo.Description = 'Runs the local Canvas-to-Obsidian sync once per day after this user signs in or unlocks Windows. Requires manual Imperial SSO when prompted.'
$task.Principal.UserId = $user
$task.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN: no Windows password stored
$task.Principal.RunLevel = 0  # TASK_RUNLEVEL_LUA: no administrator privileges
$task.Settings.Enabled = $true
$task.Settings.AllowDemandStart = $true
$task.Settings.MultipleInstances = 2  # TASK_INSTANCES_IGNORE_NEW
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.StartWhenAvailable = $false
$task.Settings.ExecutionTimeLimit = 'PT2H'
$task.Settings.Hidden = $false

$logon = $task.Triggers.Create(9)  # TASK_TRIGGER_LOGON
$logon.Enabled = $true
$logon.UserId = $user

$unlock = $task.Triggers.Create(11) # TASK_TRIGGER_SESSION_STATE_CHANGE
$unlock.StateChange = 8            # TASK_SESSION_UNLOCK
$unlock.Enabled = $true
$unlock.UserId = $user

$action = $task.Actions.Create(0)  # TASK_ACTION_EXEC
$action.Path = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$action.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $runner + '"'
$action.WorkingDirectory = $root

# TASK_CREATE_OR_UPDATE = 6; TASK_LOGON_INTERACTIVE_TOKEN = 3
# Registers only for the user running this installer, with no password.
$null = $folder.RegisterTaskDefinition($taskName, $task, 6, $user, $null, 3, $null)
Write-Host ''
Write-Host 'Installed scheduled task successfully:' -ForegroundColor Green
Write-Host "  Name: $taskName"
Write-Host "  User: $user"
Write-Host '  Triggers: Windows logon AND workstation unlock'
Write-Host '  Limit: once per local calendar day'
Write-Host "  Bridge: $bridge"
Write-Host '  No admin privileges or stored password required.'
Write-Host ''
Write-Host 'Optional test: Open Task Scheduler, select this task, then click Run.'
Write-Host 'Your existing sync_canvas_windows.bat remains available for manual syncs.'
