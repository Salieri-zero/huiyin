# Keep the public tunnel alive: reconnect whenever ssh drops.
$ErrorActionPreference = 'SilentlyContinue'
Set-Location $PSScriptRoot
$key = Join-Path $PSScriptRoot 'id_ed25519'
while ($true) {
    Write-Host ("[{0}] connecting tunnel..." -f (Get-Date -Format 'HH:mm:ss'))
    & ssh -T -i $key -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL -o ServerAliveInterval=20 -o ServerAliveCountMax=3 -o TCPKeepAlive=yes -R 1:127.0.0.1:8765 srv.us
    Write-Host ("[{0}] tunnel closed, retry in 5s" -f (Get-Date -Format 'HH:mm:ss'))
    Start-Sleep -Seconds 5
}
