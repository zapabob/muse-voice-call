#!/usr/bin/env python3
"""Voice-call server v0.2 (Windows). Stdlib only.

Latency design:
- STT: persistent whisper-server subprocess (model stays loaded, quantized
  ggml model by default), CLI fallback if the server is unavailable.
- First voice: a cached acknowledgment WAV (synthesized once at startup,
  no agent/token involved) is played by the page as soon as recording stops.
- Reply audio: synthesized sentence by sentence; the page polls every
  250 ms and plays each part as soon as it is ready.
- TTS: irodori-CPU-windows `say`, no --low-memory, threads configurable.
Token design: utterances are queued once (duplicate wakes are filtered by
the hook's seen-list), history is capped, and no per-utterance report is
sent to the main chat. Thinking should live in one persistent chat session
so the system prompt + history prefix can be reused (KV/prompt cache);
see README.
"""
import json, os, re, subprocess, threading, time, urllib.request, uuid, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"; DATA.mkdir(exist_ok=True)
STATE_FILE = DATA / "state.json"
PORT = int(os.environ.get("VOICE_CALL_PORT", "8791"))
HISTORY_CAP = int(os.environ.get("VOICE_CALL_HISTORY_CAP", "20"))
TTS_THREADS = os.environ.get("VOICE_CALL_TTS_THREADS", "12")
WHISPER_PORT = int(os.environ.get("VOICE_CALL_WHISPER_PORT", "8917"))
def _env_path(name, default):
    return Path(os.environ.get(name, str(default)))
WHISPER = _env_path("VOICE_CALL_WHISPER_EXE", ROOT / "whisper" / "Release" / "whisper-cli.exe")
WHISPER_SERVER = _env_path("VOICE_CALL_WHISPER_SERVER_EXE",
                           ROOT / "whisper" / "Release" / "whisper-server.exe")
WHISPER_MODEL = _env_path("VOICE_CALL_WHISPER_MODEL", ROOT / "ggml-small-q5_1.bin")
IRODORI_EXE = _env_path("VOICE_CALL_IRODORI_EXE", ROOT / "irodori" / "irodori-cpu-say.exe")
IRODORI_MODEL = _env_path("VOICE_CALL_IRODORI_MODEL",
                          ROOT / "irodori" / "Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf")
VOICE = _env_path("VOICE_CALL_VOICE", ROOT / "irodori" / "voice.gguf")
FILLER_TEXT = os.environ.get("VOICE_CALL_FILLER_TEXT", "うん、聞いてるよ。")
FILLER = DATA / "filler.wav"

lock = threading.Lock()
def load_state():
    if STATE_FILE.exists():
        try: return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception: pass
    return {"items": []}
def save_state(st):
    st["items"] = st["items"][-HISTORY_CAP:]
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_FILE)
def update_item(iid, **kw):
    with lock:
        st = load_state()
        for it in st["items"]:
            if it["id"] == iid: it.update(kw)
        save_state(st)

# --- STT: persistent whisper-server, CLI fallback ---
_whisper_proc = None
def ensure_whisper_server():
    global _whisper_proc
    if _whisper_proc and _whisper_proc.poll() is None:
        return True
    if not WHISPER_SERVER.exists():
        return False
    try:
        _whisper_proc = subprocess.Popen(
            [str(WHISPER_SERVER), "-m", str(WHISPER_MODEL), "-l", "ja",
             "-t", "8", "-bs", "1", "-bo", "1",
             "--host", "127.0.0.1", "--port", str(WHISPER_PORT)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        for _ in range(120):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{WHISPER_PORT}/", timeout=2)
                try:  # warm up: first GPU inference can compile for a long time
                    import io as _io
                    buf = _io.BytesIO()
                    with wave.open(buf, "wb") as w:
                        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
                        w.writeframes(b"\x00\x00" * 8000)
                    tmp = DATA / "warmup.wav"; tmp.write_bytes(buf.getvalue())
                    _transcribe_server(tmp)
                except Exception:
                    pass
                return True
            except Exception:
                if _whisper_proc.poll() is not None: return False
                time.sleep(0.5)
    except Exception:
        pass
    return False

def _transcribe_server(wav_path: Path) -> str:
            data = wav_path.read_bytes()
            b = "----b" + uuid.uuid4().hex
            body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; "
                    f"filename=\"a.wav\"\r\nContent-Type: audio/wav\r\n\r\n").encode() \
                + data + (f"\r\n--{b}\r\nContent-Disposition: form-data; "
                          f"name=\"response_format\"\r\n\r\njson\r\n--{b}--\r\n").encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{WHISPER_PORT}/inference", data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={b}"})
            r = urllib.request.urlopen(req, timeout=120).read()
            return json.loads(r).get("text", "").strip()

def transcribe(wav_path: Path) -> str:
    if ensure_whisper_server():
        try:
            return _transcribe_server(wav_path)
        except Exception:
            pass  # fall through to CLI
    prefix = wav_path.with_suffix("")
    subprocess.run([str(WHISPER), "-m", str(WHISPER_MODEL), "-l", "ja",
                    "-t", "8", "-bs", "1", "-bo", "1", "-nt", "-np",
                    "-otxt", "-of", str(prefix), "-f", str(wav_path)],
                   check=True, timeout=300, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    txt = Path(str(prefix) + ".txt")
    return txt.read_text(encoding="utf-8").strip() if txt.exists() else ""

# --- TTS: sentence by sentence, first part served immediately ---
def split_sentences(text: str):
    parts = [p.strip() for p in re.split(r"(?<=[。！？\n])", text.strip()) if p.strip()]
    out = []
    for p in parts:
        while len(p) > 120:
            ends = [m.end() for m in re.finditer(r"[、]", p[:120])]
            cut = max(ends) if ends else 120
            out.append(p[:cut]); p = p[cut:].lstrip()
        if p: out.append(p)
    return out or [text.strip()]

def synthesize_one(text: str, out_path: Path):
    subprocess.run([str(IRODORI_EXE), "say", str(IRODORI_MODEL),
                    "--voice", str(VOICE), "--steps", "4",
                    "--threads", TTS_THREADS, "--precision", "int8",
                    "--seed", "0", "--text", text, "-o", str(out_path)],
                   check=True, timeout=300, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def ensure_filler():
    if FILLER.exists() or not IRODORI_EXE.exists():
        return
    try: synthesize_one(FILLER_TEXT, FILLER)
    except Exception: pass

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
const player=document.getElementById('player');
let queue=[],playing=false;
function enqueue(src){queue.push(src);playNext();}
function playNext(){if(playing||!queue.length)return;playing=true;
  player.src=queue.shift();player.play().catch(()=>{playing=false;playNext();});}
player.onended=()=>{playing=false;playNext();};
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
  let played=0;
  const t=setInterval(async()=>{
    const s=await (await fetch('api/status?id='+j.id)).json();
    while(played<(s.parts||0)){enqueue('api/audio?id='+j.id+'&part='+played);played++;}
    if(s.status==='done'){clearInterval(t);log('はくあ: '+s.reply);}
    if(s.status==='error'){clearInterval(t);log('エラー: '+(s.error||''));}
  },250);
}
document.getElementById('rec').onclick=async()=>{
  stream=await navigator.mediaDevices.getUserMedia({audio:true});
  chunks=[];recorder=new MediaRecorder(stream);
  recorder.ondataavailable=e=>chunks.push(e.data);
  recorder.onstop=async()=>{stream.getTracks().forEach(t=>t.stop());
    enqueue('api/filler');  // cached acknowledgment: first voice, no agent
    log('文字起こし中…');
    const wav=await wav16k(new Blob(chunks,{type:recorder.mimeType}));
    submit(await fetch('api/utterance',{method:'POST',body:wav}));};
  recorder.start();rec.disabled=true;stop.disabled=false;log('録音中…');
};
document.getElementById('stop').onclick=()=>{recorder.stop();rec.disabled=false;stop.disabled=true};
document.getElementById('send').onclick=async()=>{
  const t=document.getElementById('txt').value.trim();if(!t)return;
  enqueue('api/filler');
  submit(await fetch('api/text',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:t})}));
};
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def send_wav(self, f: Path):
        if not f.exists(): self.send_json({"error": "not ready"}, 404); return
        body = f.read_bytes()
        self.send_response(200); self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def read_body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))
    def add_item(self, transcript, stt_ms=None):
        item = {"id": uuid.uuid4().hex[:12], "ts": time.time(),
                "transcript": transcript[:500], "status": "pending",
                "reply": None, "parts": 0, "stt_ms": stt_ms}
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
                            "whisper_server": WHISPER_SERVER.exists(),
                            "whisper_model": WHISPER_MODEL.exists(),
                            "whisper_model_name": WHISPER_MODEL.name,
                            "irodori": IRODORI_EXE.exists(),
                            "model": IRODORI_MODEL.exists(),
                            "filler": FILLER.exists()})
        elif path.endswith("/api/filler"):
            self.send_wav(FILLER)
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
            part = re.sub(r"[^0-9]", "", (q.get("part") or ["0"])[0]) or "0"
            self.send_wav(DATA / f"reply-{iid}-{part}.wav")
        else:
            self.send_json({"error": "not found"}, 404)
    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        try:
            if path.endswith("/api/utterance"):
                wav = DATA / f"utt-{uuid.uuid4().hex}.wav"
                wav.write_bytes(self.read_body())
                t0 = time.time(); transcript = transcribe(wav)
                stt_ms = int((time.time() - t0) * 1000)
                wav.unlink(missing_ok=True)
                if not transcript: self.send_json({"error": "empty transcript"}, 422); return
                self.send_json(self.add_item(transcript, stt_ms))
            elif path.endswith("/api/text"):
                text = json.loads(self.read_body() or b"{}").get("text", "").strip()
                if not text: self.send_json({"error": "empty"}, 422); return
                self.send_json(self.add_item(text))
            elif path.endswith("/api/reply"):
                req = json.loads(self.read_body() or b"{}")
                iid, text = req.get("id", ""), (req.get("text") or "").strip()
                if not iid or not text: self.send_json({"error": "id/text required"}, 422); return
                safe = re.sub(r"[^a-z0-9]", "", iid)
                sentences = split_sentences(text)
                t0 = time.time(); first_ms = None
                for n, sentence in enumerate(sentences):
                    synthesize_one(sentence, DATA / f"reply-{safe}-{n}.wav")
                    if first_ms is None:
                        first_ms = int((time.time() - t0) * 1000)
                    update_item(iid, status="speaking", reply=text, parts=n + 1,
                                tts_first_ms=first_ms)
                update_item(iid, status="done", reply=text, parts=len(sentences), done_ts=time.time(),
                            tts_first_ms=first_ms,
                            tts_total_ms=int((time.time() - t0) * 1000))
                self.send_json({"ok": True, "id": iid, "parts": len(sentences),
                                "tts_first_ms": first_ms})
            else:
                self.send_json({"error": "not found"}, 404)
        except Exception as e:
            self.send_json({"error": str(e)}, 500)

if __name__ == "__main__":
    threading.Thread(target=ensure_whisper_server, daemon=True).start()
    threading.Thread(target=ensure_filler, daemon=True).start()
    servers = [ThreadingHTTPServer(("127.0.0.1", PORT), H)]
    tailnet_ip = os.environ.get("VOICE_CALL_TAILNET_IP", "").strip()
    if tailnet_ip:
        try:
            servers.append(ThreadingHTTPServer((tailnet_ip, PORT), H))
        except OSError as e:
            print(f"tailnet bind failed ({tailnet_ip}): {e}", flush=True)
    for s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    print(f"voice-call server on 127.0.0.1:{PORT}" +
          (f" and {tailnet_ip}:{PORT}" if tailnet_ip else ""), flush=True)
    servers[0].serve_forever()
