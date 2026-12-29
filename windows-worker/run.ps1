# Started by the "KiCad Worker" task when you sign in. Keeps the Linux system running and points port 2222 at it.
. "$PSScriptRoot\common.ps1"
$last = ''
$keep = $null
while ($true) {
    # Windows stops a Linux system that nothing uses; this process keeps it up
    if (-not $keep -or $keep.HasExited) {
        $keep = Start-Process -FilePath 'wsl.exe' -ArgumentList '-d', $Distro, '-u', 'root', '--exec', 'sleep', 'infinity' -WindowStyle Hidden -PassThru
        Start-Sleep -Seconds 5
    }
    $ip = Get-WorkerIp           # it changes with every start
    if ($ip -and $ip -ne $last) {
        & netsh.exe interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=$Port | Out-Null
        & netsh.exe interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=$Port connectaddress=$ip connectport=$Port | Out-Null
        if ($LASTEXITCODE -eq 0) { $last = $ip }
    }
    Start-Sleep -Seconds 60
}
