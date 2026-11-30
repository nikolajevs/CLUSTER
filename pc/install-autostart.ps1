# Adds "Cluster PC" to Windows Startup: at logon it runs cluster-pc.ps1 hidden (every role of cluster-pc-loop.cmd).
# Run once from the folder that holds cluster-pc.ps1:  powershell -ExecutionPolicy Bypass -File install-autostart.ps1
# Remove: delete "Cluster PC.lnk" from shell:startup.
$root = $PSScriptRoot
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Cluster PC.lnk'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$s.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$root\cluster-pc.ps1`""
$s.WorkingDirectory = $root
$s.WindowStyle = 7
$s.Save()
"Created: $lnk"
