# Stop voice-call server and remove the Tailscale Serve path
tailscale serve --set-path=/voice-call off
$conn = Get-NetTCPConnection -LocalPort 8791 -State Listen -ErrorAction SilentlyContinue
foreach ($c in $conn) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }
Write-Host 'voice-call stopped'
