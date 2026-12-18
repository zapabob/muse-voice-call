# Stop voice-call server and remove the Tailscale Serve path
tailscale serve --set-path=/voice-call off
$conn = Get-NetTCPConnection -LocalPort 8791 -State Listen -ErrorAction SilentlyContinue
foreach ($c in $conn) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }
# Kill resident STT children (whisper-server / haas-gguf) so no orphan
# process keeps the GPU (old CUDA build) or RAM after the server stops.
Get-Process -Name 'whisper-server','haas-gguf','speech' -ErrorAction SilentlyContinue |
  Where-Object { $_.Path -like '*voice-call*' -or $_.Path -like '*speechcpp*' } |
  Stop-Process -Force -ErrorAction SilentlyContinue
Write-Host 'voice-call stopped'
