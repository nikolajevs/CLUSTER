# Starts / stops the PC side of the cluster. Startup shortcut runs it; -Stop kills everything.
param([switch]$Stop)
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$loop = Join-Path $root 'cluster-pc-loop.cmd'

function Get-ClusterProcs {
    Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -eq 'cmd.exe' -and $_.CommandLine -like '*cluster-pc-loop.cmd*') -or
        ($_.Name -eq 'ggml-rpc-server.exe' -and $_.CommandLine -match '-p 5011[01]') -or
        ($_.Name -eq 'ssh.exe' -and $_.CommandLine -match '-R 127\.0\.0\.1:(5011[01]|9091|8081):') -or
        ($_.Name -eq 'llama-server.exe' -and $_.ExecutablePath -like "$root\*") -or
        ($_.Name -in 'python.exe', 'pythonw.exe' -and $_.CommandLine -like '*monitor-pc.py*')
    }
}

if ($Stop) {
    Get-ClusterProcs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    'stopped'
    return
}

$running = Get-ClusterProcs | Where-Object { $_.Name -eq 'cmd.exe' }
# roles\<role>.off disables a role, roles\llm.on enables llama-server (managed by monitor-pc.py)
New-Item -ItemType Directory -Force -Path (Join-Path $root 'roles') | Out-Null
foreach ($role in 'rpc-cpu', 'rpc-cuda', 'tun-cpu', 'tun-cuda', 'mon', 'tun-mon', 'llm', 'tun-llm', 'usb') {
    if ($running | Where-Object { $_.CommandLine -match "cluster-pc-loop\.cmd`"? $role\s*$" }) { "$role already running"; continue }
    Start-Process -FilePath $env:ComSpec -ArgumentList '/c', "`"$loop`" $role" -WindowStyle Hidden -WorkingDirectory $root
    "$role started"
    if ($role -like 'rpc-*') { Start-Sleep -Seconds 2 }
}
