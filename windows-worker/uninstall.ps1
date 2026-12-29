# Run as Administrator. Removes the KiCad worker: the task, the port, the firewall rule and its Linux system. Nothing else in WSL is touched.
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\common.ps1"
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
& netsh.exe interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=$Port | Out-Null
Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
if (Test-Distro) { & wsl.exe --unregister $Distro }
Write-Host 'Removed. You can delete the folder C:\kicad-worker now.'
