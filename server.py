#!/usr/bin/env python3
"""Voice-call MVP server (Windows). Stdlib only.

Page (mic -> WAV 16k) -> whisper.cpp STT -> pending queue.
Muse (VM) polls /api/pending via Tailscale, posts reply text to
/api/reply -> irodori-cpu TTS -> page polls /api/status and plays audio.
Binds 127.0.0.1 only; exposed to tailnet via `tailscale serve`.
"""
import json, os, re, subprocess, threading, time, uuid, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"; DATA.mkdir(exist_ok=True)
STATE_FILE = DATA / "state.json"
PORT = int(os.environ.get("VOICE_CALL_PORT", "8791"))
def _env_path(name, default):
    return Path(os.environ.get(name, str(default)))
WHISPER = _env_path("VOICE_CALL_WHISPER_EXE", ROOT / "whisper" / "Release" / "whisper-cli.exe")
WHISPER_MODEL = _env_path("VOICE_CALL_WHISPER_MODEL", ROOT / "ggml-small.bin")
IRODORI_EXE = _env_path("VOICE_CALL_IRODORI_EXE", ROOT / "irodori" / "irodori-cpu-say.exe")
IRODORI_MODEL = _env_path("VOICE_CALL_IRODORI_MODEL", ROOT / "irodori" / "Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf")
VOICE = _env_path("VOICE_CALL_VOICE", ROOT / "irodori" / "voice.gguf")

lock = threading.Lock()
def load_state():
    if STATE_FILE.exists():
        try: return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception: pass
    return {"items": []}
def save_state(st):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_FILE)

def transcribe(wav_path: Path) -> str:
    prefix = wav_path.with_suffix("")
    subprocess.run([str(WHISPER), "-m", str(WHISPER_MODEL), "-l", "ja",
                    "-t", "8", "-bs", "1", "-bo", "1", "-nt", "-np",
                    "-otxt", "-of", str(prefix), "-f", str(wav_path)],
                   check=True, timeout=300, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    txt = Path(str(prefix) + ".txt")
    return txt.read_text(encoding="utf-8").strip() if txt.exists() else ""

def synthesize(text: str, out_path: Path):
    chunks, rest = [], text.strip()
    while rest:
        if len(rest) <= 120:
            chunks.append(rest); break
        ends = [m.end() for m in re.finditer(r"[。！？、\n]", rest[:120])]
        cut = max(ends) if ends else 120
        chunks.append(rest[:cut]); rest = rest[cut:].lstrip()
    fmt = None
    with wave.open(str(out_path), "wb") as output:
        for i, chunk in enumerate(chunks):
            part = DATA / f"tts-part-{uuid.uuid4().hex}.wav"
            try:
                subprocess.run([str(IRODORI_EXE), "say", str(IRODORI_MODEL),
                                "--voice", str(VOICE), "--steps", "4",
                                "--threads", "6", "--precision", "int8",
                                "--low-memory", "--seed", "0",
                                "--text", chunk, "-o", str(part)],
                               check=True, timeout=300, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with wave.open(str(part), "rb") as src:
                    if fmt is None:
                        fmt = src.getparams()[:3]; output.setparams(src.getparams())
                    output.writeframes(src.readframes(src.getnframes()))
            finally:
                part.unlink(missing_ok=True)

PAGE = r"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>はくあ音声通話</title>
<style>body{font-family:sans-serif;max-width:640px;margin:2em auto;padding:0 1em}
button{font-size:1.2em;padding:.6em 1.2em;margin:.3em} #log{white-space:pre-wrap;background:#f4f4f4;padding:1em;min-height:8em}</style>
</head><body><h1>はくあ音声通話</h1>
<button id="rec">🎙 録音開始</button><button id="stop" disabled>■ 停止して送信</button>
<p><input id="txt" size="40" placeholder="テキストでも送れる"><button id="send">送信</button></p>
<div id="log"></div><audio id="player" controls></audio>
<script>
const log=m=>{document.getElementById('log').textContent+=m+"\n"};
let stream,chunks,recorder;
async function wav16k(blob){
  const ctx=new (window.AudioContext||window.webkitAudioContext)();
  const buf=await ctx.decodeAudioData(await blob.arrayBuffer());
  const off=new OfflineAudioContext(1,Math.ceil(buf.duration*16000),16000);
  const src=off.createBufferSource();src.buffer=buf;src.connect(off.destination);src.start();
  const r=await off.startRendering(),d=r.getChannelData(0);
  const b=new ArrayBuffer(44+d.length*2),v=new DataView(b);
  const ws=(o,s)=>{for(let i=0;i<s.length;i++)v.setUint8(o+i,s.charCodeAt(i))};
  ws(0,'RIFF');v.setUint32(4,36+d.length*2,true);ws(8,'WAVEfmt ');
  v.setUint32(16,16,true);v.setUint16(20,1,true);v.setUint16(22,1,true);
  v.setUint32(24,16000,true);v.setUint32(28,32000,true);v.setUint16(32,2,true);
  v.setUint16(34,16,true);ws(36,'data');v.setUint32(40,d.length*2,true);
  for(let i=0;i<d.length;i++){let s=Math.max(-1,Math.min(1,d[i]));v.setInt16(44+i*2,s*32767,true)}
  return new Blob([b],{type:'audio/wav'});
}
async function submit(resp){
  const j=await resp.json();log('あなた: '+j.transcript);log('はくあ考え中…');
  const t=setInterval(async()=>{
    const s=await (await fetch('api/status?id='+j.id)).json();
    if(s.status==='done'){clearInterval(t);log('はくあ: '+s.reply);
      const p=document.getElementById('player');p.src='api/audio?id='+j.id;p.play();}
    if(s.status==='error'){clearInterval(t);log('エラー: '+(s.error||''));}
  },2000);
}
document.getElementById('rec').onclick=async()=>{
  stream=await navigator.mediaDevices.getUserMedia({audio:true});
  chunks=[];recorder=new MediaRecorder(stream);
  recorder.ondataavailable=e=>chunks.push(e.data);
  recorder.onstop=async()=>{stream.getTracks().forEach(t=>t.stop());
    log('文字起こし中…');
    const wav=await wav16k(new Blob(chunks,{type:recorder.mimeType}));
    submit(await fetch('api/utterance',{method:'POST',body:wav}));};
  recorder.start();rec.disabled=true;stop.disabled=false;log('録音中…');
};
document.getElementById('stop').onclick=()=>{recorder.stop();rec.disabled=false;stop.disabled=true};
document.getElementById('send').onclick=async()=>{
  const t=document.getElementById('txt').value.trim();if(!t)return;
  submit(await fetch('api/text',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:t})}));
};
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def read_body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))
    def add_item(self, transcript):
        item = {"id": uuid.uuid4().hex[:12], "ts": time.time(),
                "transcript": transcript, "status": "pending", "reply": None}
        with lock:
            st = load_state(); st["items"].append(item); save_state(st)
        return item
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        path = u.path.rstrip("/") or "/"
        if path in ("/", "/voice-call"):
            body = PAGE.encode()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        elif path.endswith("/api/health"):
            self.send_json({"ok": True, "whisper": WHISPER.exists(),
                            "whisper_model": WHISPER_MODEL.exists(),
                            "irodori": IRODORI_EXE.exists(), "model": IRODORI_MODEL.exists()})
        elif path.endswith("/api/pending"):
            with lock: items = load_state()["items"]
            self.send_json({"pending": [i for i in items if i["status"] == "pending"]})
        elif path.endswith("/api/status"):
            iid = (q.get("id") or [""])[0]
            with lock: items = load_state()["items"]
            it = next((i for i in items if i["id"] == iid), None)
            self.send_json(it or {"status": "unknown"}, 200 if it else 404)
        elif path.endswith("/api/audio"):
            iid = re.sub(r"[^a-z0-9]", "", (q.get("id") or [""])[0])
            f = DATA / f"reply-{iid}.wav"
            if not f.exists(): self.send_json({"error": "not ready"}, 404); return
            body = f.read_bytes()
            self.send_response(200); self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        else:
            self.send_json({"error": "not found"}, 404)
    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        try:
            if path.endswith("/api/utterance"):
                wav = DATA / f"utt-{uuid.uuid4().hex}.wav"
                wav.write_bytes(self.read_body())
                transcript = transcribe(wav)
                if not transcript: self.send_json({"error": "empty transcript"}, 422); return
                self.send_json(self.add_item(transcript))
            elif path.endswith("/api/text"):
                text = json.loads(self.read_body() or b"{}").get("text", "").strip()
                if not text: self.send_json({"error": "empty"}, 422); return
                self.send_json(self.add_item(text))
            elif path.endswith("/api/reply"):
                req = json.loads(self.read_body() or b"{}")
                iid, text = req.get("id", ""), (req.get("text") or "").strip()
                if not iid or not text: self.send_json({"error": "id/text required"}, 422); return
                out = DATA / f"reply-{re.sub(r'[^a-z0-9]','',iid)}.wav"
                synthesize(text, out)
                with lock:
                    st = load_state()
                    for it in st["items"]:
                        if it["id"] == iid:
                            it["status"] = "done"; it["reply"] = text
                    save_state(st)
                self.send_json({"ok": True, "id": iid, "audio": f"api/audio?id={iid}"})
            else:
                self.send_json({"error": "not found"}, 404)
        except Exception as e:
            self.send_json({"error": str(e)}, 500)

if __name__ == "__main__":
    # localhost for Tailscale Serve (user page, HTTPS/mic) +
    # tailnet IP for VM bridge polling via tunnel proxy. Never public.
    servers = [ThreadingHTTPServer(("127.0.0.1", PORT), H)]
    tailnet_ip = os.environ.get("VOICE_CALL_TAILNET_IP", "").strip()
    if tailnet_ip:
        try:
            servers.append(ThreadingHTTPServer((tailnet_ip, PORT), H))
        except OSError as e:
            print(f"tailnet bind failed ({tailnet_ip}): {e}", flush=True)
    for s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    print(f"voice-call server on 127.0.0.1:{PORT}" + (f" and {tailnet_ip}:{PORT}" if tailnet_ip else ""), flush=True)
    servers[0].serve_forever()
