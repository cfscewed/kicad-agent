# KiCad worker for the Windows PC: places and routes boards when LLM-Machine can't. A small Linux system (WSL 2) with Docker, only for this.
# Run in PowerShell as Administrator:
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Key "ssh-ed25519 AAAA... name" -Client <address of LLM-Machine>
# The key is the line that LLM-Machine shows with: bash ~/kicad-agent/setup_kicad_host.sh key
# Undo: powershell -ExecutionPolicy Bypass -File C:\kicad-worker\uninstall.ps1
param([Parameter(Mandatory = $true)][string]$Key, [Parameter(Mandatory = $true)][string]$Client, [string]$Root = 'C:\kicad-worker')
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $Here 'common.ps1')
$Base = 'https://cloud-images.ubuntu.com/wsl/releases/24.04/current'
$File = 'ubuntu-noble-wsl-amd64-wsl.rootfs.tar.gz'

function Say($t) { Write-Host "==> $t" -ForegroundColor Cyan }

Say 'Checks'
$Key = $Key.Trim()
if ($Key -notmatch '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[a-z0-9-]+) [A-Za-z0-9+/=]+( [A-Za-z0-9@._-]+)?$') { throw 'That is not a public key. Copy the whole line that LLM-Machine shows, in quotes.' }
if (-not [Environment]::Is64BitProcess) { throw 'This is the 32-bit PowerShell (x86). Open the normal "Windows PowerShell" as administrator and try again.' }
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Open PowerShell with "Run as administrator" and try again.' }
$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($busy -and -not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) { throw "Port $Port is already used by another program. Nothing was changed." }

Say 'Windows Subsystem for Linux'
if (-not (Test-Virtualization)) { throw 'Virtualization is off in the BIOS of this PC. Turn on "Intel Virtualization Technology" (VT-x) there, then run this again.' }
# Not with "wsl --install" alone: that starts dism.exe, which does not work on every PC
if ((Enable-WslFeatures) -eq 'restart') {
    Write-Host 'The Windows features for Linux are on. Restart the PC, then run this same command again.' -ForegroundColor Yellow
    exit 0
}
$ErrorActionPreference = 'Continue'      # wsl.exe writes notes to the error stream
& wsl.exe --status *> $null
if ($LASTEXITCODE -ne 0) {
    & wsl.exe --install --no-distribution
    $rc = $LASTEXITCODE
    & wsl.exe --status *> $null
    if ($LASTEXITCODE -ne 0) {
        if ($rc -ne 0) { throw "WSL could not be installed (exit code $rc). Its own message is above." }
        Write-Host 'WSL is installed. Restart the PC, then run this same command again.' -ForegroundColor Yellow
        exit 0
    }
}
& wsl.exe --update
$have = Test-Distro
$ErrorActionPreference = 'Stop'
if (-not $have -and (Get-PSDrive -Name $Root.Substring(0, 1)).Free -lt 25GB) { throw "Not enough free space on $($Root.Substring(0, 2)) (about 25 GB needed)." }

New-Item -ItemType Directory -Force -Path $Root | Out-Null
if ((Resolve-Path $Here).Path -ne (Resolve-Path $Root).Path) {
    foreach ($f in 'common.ps1', 'run.ps1', 'uninstall.ps1', 'setup-wsl.sh') { Copy-Item -Force (Join-Path $Here $f) $Root }
}

if (-not $have) {
    Say 'Getting a small Ubuntu 24.04 (about 350 MB)'
    $tar = Join-Path $Root $File
    $sums = (Invoke-WebRequest -UseBasicParsing "$Base/SHA256SUMS").Content
    if ($sums -is [byte[]]) { $sums = [Text.Encoding]::ASCII.GetString($sums) }
    $line = $sums -split "`n" | Where-Object { $_ -match ('[ *]' + [regex]::Escape($File) + '\s*$') } | Select-Object -First 1
    if (-not $line) { throw "No checksum found for $File" }
    $sha = ($line.Trim() -split '\s+')[0]
    if (-not ((Test-Path $tar) -and (Get-FileHash -Algorithm SHA256 -LiteralPath $tar).Hash -eq $sha)) {
        & curl.exe -L --fail --retry 5 -o $tar "$Base/$File"
        if ($LASTEXITCODE -ne 0) { throw 'The download failed. Run the installer again.' }
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $tar).Hash -ne $sha) { Remove-Item -Force $tar; throw 'Checksum mismatch, the file was removed. Run the installer again.' }
    }
    & wsl.exe --import $Distro (Join-Path $Root 'linux') $tar --version 2
    if ($LASTEXITCODE -ne 0) { throw 'The Linux system could not be created. Is virtualization (Intel VT-x) on in the BIOS?' }
    Remove-Item -Force $tar
}

Say 'Setting it up (10 to 20 minutes the first time)'
# No double quotes inside these commands: Windows PowerShell 5.1 drops them on the way to a program. Files go in as base64 text,
# because the Windows drives are not visible inside.
function Send-Text($text, $to) {
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($text -replace "`r", '')))
    & wsl.exe -d $Distro -u root --exec bash -c "echo $b64 | base64 -d > $to"
    if ($LASTEXITCODE -ne 0) { throw 'The Linux system does not start.' }
}
# services on; no access to the Windows drives or programs from inside
Send-Text "[boot]`nsystemd=true`n[automount]`nenabled=false`n[interop]`nenabled=false`nappendWindowsPath=false`n" '/etc/wsl.conf'
& wsl.exe --terminate $Distro | Out-Null
Start-Sleep -Seconds 3
Send-Text ([IO.File]::ReadAllText((Join-Path $Root 'setup-wsl.sh'))) '/root/setup-wsl.sh'
Send-Text "$Key`n" '/root/llm-machine.pub'
$ErrorActionPreference = 'Continue'
& wsl.exe -d $Distro -u root --exec bash -c 'systemctl is-system-running --wait >/dev/null 2>&1; bash /root/setup-wsl.sh'
$rc = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($rc -ne 0) { throw 'The setup inside the Linux system failed; the reason is above. Run the installer again to continue.' }

Say "Port $Port, open for $Client only"
Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress $Client -Profile Any | Out-Null
Set-Service -Name iphlpsvc -StartupType Automatic; Start-Service -Name iphlpsvc      # passes the port on

# starts hidden when you sign in; with admin rights, because passing the port on needs them. So only admins may change the scripts.
foreach ($f in 'common.ps1', 'run.ps1', 'uninstall.ps1', 'setup-wsl.sh') {
    & icacls.exe (Join-Path $Root $f) /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F' '*S-1-5-32-545:RX' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not protect $f" }
}
& icacls.exe $Root /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not protect $Root" }
$act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Root\run.ps1`""
$trg = New-ScheduledTaskTrigger -AtLogOn -User $id.Name
$prn = New-ScheduledTaskPrincipal -UserId $id.Name -LogonType Interactive -RunLevel Highest
$set = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $TaskName }
Register-ScheduledTask -TaskName $TaskName -Action $act -Trigger $trg -Principal $prn -Settings $set -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

$ok = $false
foreach ($i in 1..30) {
    Start-Sleep -Seconds 2
    $c = New-Object Net.Sockets.TcpClient
    $c.ReceiveTimeout = 3000
    try { $c.Connect('127.0.0.1', $Port); $r = New-Object IO.StreamReader($c.GetStream()); if ($r.ReadLine() -like 'SSH-*') { $ok = $true; break } } catch { } finally { $c.Close() }
}
if (-not $ok) { throw "The worker is installed but does not answer on port $Port yet. Sign out and in again, then try the last step on LLM-Machine." }
Write-Host ''
Write-Host 'Done. Last step, on LLM-Machine: bash ~/kicad-agent/setup_kicad_host.sh pc <address of this PC>' -ForegroundColor Green
