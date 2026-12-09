# Starts JARVIS when you sign in to Windows (Task Scheduler, current user, no admin needed).
#   Add:     powershell -ExecutionPolicy Bypass -File scripts\windows\autostart.ps1
#   Remove:  powershell -ExecutionPolicy Bypass -File scripts\windows\autostart.ps1 -Remove
param([switch]$Remove)
$ErrorActionPreference = "Stop"
$name = "JARVIS"
if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Autostart removed."
    return
}
$pyw = Join-Path $env:LOCALAPPDATA "JARVIS-env\Scripts\pythonw.exe"
if (-not (Test-Path $pyw)) { throw "Run scripts\windows\install.ps1 first." }
$action  = New-ScheduledTaskAction -Execute $pyw -Argument "-m jarvis run"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "JARVIS will start when you sign in. Open the window any time with: jarvis ui"
