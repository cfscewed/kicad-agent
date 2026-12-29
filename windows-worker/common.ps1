# Shared by the other scripts.
$Distro   = 'KiCadWorker'
$Port     = 2222
$TaskName = 'KiCad Worker'
$RuleName = 'KiCad Worker 2222'
$env:WSL_UTF8 = '1'      # wsl.exe prints UTF-16 otherwise

function Test-Distro {
    $names = & wsl.exe --list --quiet 2>$null
    return [bool]($names | Where-Object { "$_".Trim() -eq $Distro })
}
function Get-WorkerIp {
    $line = & wsl.exe -d $Distro -u root --exec hostname -I 2>$null | Select-Object -First 1
    return ("$line".Trim() -split '\s+') | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1
}

function Test-Program($path) {
    # does Windows still start it? A damaged file gives "not a valid Win32 application"
    try { & $path '/?' *> $null; return $true } catch { return $false }
}
function Enable-WslFeatures {
    # Turns the two Windows features on through PowerShell. Returns 'ready', or 'restart' when Windows has to restart first.
    $restart = $false
    foreach ($name in 'Microsoft-Windows-Subsystem-Linux', 'VirtualMachinePlatform') {
        $state = "$((Get-WindowsOptionalFeature -Online -FeatureName $name -ErrorAction Stop).State)"
        if ($state -eq 'Enabled') { continue }
        $restart = $true
        if ($state -eq 'EnablePending') { continue }
        Write-Host "    turning on $name"
        try { Enable-WindowsOptionalFeature -Online -FeatureName $name -All -NoRestart -ErrorAction Stop -WarningAction SilentlyContinue | Out-Null }
        catch {
            $why = $_.Exception.Message
            if (-not (Test-Program "$env:windir\System32\Dism.exe")) {
                throw "Windows could not turn on $name ($why). Its own file System32\Dism.exe is damaged. Repair Windows with: sfc /scannow   Then restart and run this again."
            }
            throw "Windows could not turn on $name ($why)"
        }
    }
    if ($restart) { return 'restart' }
    return 'ready'
}
function Test-Virtualization {
    if ((Get-CimInstance Win32_ComputerSystem).HypervisorPresent) { return $true }      # a running hypervisor hides the BIOS setting
    return [bool](Get-CimInstance Win32_Processor | Select-Object -First 1).VirtualizationFirmwareEnabled
}
