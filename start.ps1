# Start voice-call server (detached via WMI so SSH session end does not kill it)
# + Tailscale Serve path /voice-call (tailnet only)
# Set VOICE_CALL_TAILNET_IP to this machine's tailnet IP (100.x.y.z) so the
# agent-side bridge can poll /api/pending. Without it, only localhost binds.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = if ($env:VOICE_CALL_PYTHON) { $env:VOICE_CALL_PYTHON } else { (Get-Command python).Source }
New-Item -ItemType Directory -Force -Path "$root\logs" | Out-Null
$listening = netstat -ano | Select-String '127.0.0.1:8791.*LISTENING'
if (-not $listening) {
  $envs = ''
  foreach ($n in 'VOICE_CALL_TAILNET_IP','VOICE_CALL_PORT','VOICE_CALL_STT','VOICE_CALL_HAAS_EXE','VOICE_CALL_HAAS_MODEL','VOICE_CALL_HAAS_THREADS','VOICE_CALL_WHISPER_EXE','VOICE_CALL_WHISPER_SERVER_EXE','VOICE_CALL_WHISPER_MODEL','VOICE_CALL_WHISPER_PORT','VOICE_CALL_TTS_THREADS','VOICE_CALL_FILLER_TEXT','VOICE_CALL_SPEECH_EXE','VOICE_CALL_SPEECH_MODEL','VOICE_CALL_SPEECH_THREADS','VOICE_CALL_IRODORI_EXE','VOICE_CALL_IRODORI_MODEL','VOICE_CALL_VOICE') {
    $v = [Environment]::GetEnvironmentVariable($n)
    if ($v) { $envs += "set $n=$v&& " }
  }
  $cmd = "cmd.exe /c `"$envs`"$py`" `"$root\server.py`" >> `"$root\logs\server.out.log`" 2>> `"$root\logs\server.err.log`"`""
  $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $root }
  Write-Host "started pid=$($r.ProcessId) return=$($r.ReturnValue)"
  Start-Sleep -Seconds 3
}
tailscale serve --bg --set-path=/voice-call http://127.0.0.1:8791 | Out-Null
Invoke-RestMethod http://127.0.0.1:8791/api/health | ConvertTo-Json
Write-Host 'URL: https://<this-host>.<your-tailnet>.ts.net/voice-call/'
