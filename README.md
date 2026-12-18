# muse-voice-call（Irodori TTS + whisper.cpp STT / Tailscale）

公式音声通話ではなく、メインチャットと同じ Muse が発話内容を考え、
声だけ Irodori-TTS、耳は whisper.cpp という構成の音声通話ブリッジ。
キャラ同一性への違和感が少なく、発言規制もチャットと同じになる。

## 使い方

1. ローカルPC（Windows）が起動していてサーバーが動いていることを確認（下記「起動」）。
2. tailnet 内のブラウザ（PC / スマホ等）で開く:
   **https://<this-host>.<your-tailnet>.ts.net/voice-call/**
3. 「🎙 録音開始」→ 話す →「■ 停止して送信」。マイク許可を求められたら許可。
4. 文字起こしが表示され、Muse の返答が音声で再生される。
   テキスト入力でも送れる。

## アーキテクチャ

```
ブラウザ(マイク, WAV 16kHz化)
  -> https://<this-host>.<your-tailnet>.ts.net/voice-call/  (Tailscale Serve, tailnet限定)
  -> PC 127.0.0.1:8791 server.py (Python stdlibのみ)
       POST /api/utterance : whisper.cpp (ggml-small, ja) で文字起こし -> pendingキュー
       GET  /api/pending   : 未返答の発話一覧
       POST /api/reply     : 返答テキスト -> irodori-CPU-windows (irodori-cpu-say.exe, PDD 4step) -> WAV
       GET  /api/status?id= / GET /api/audio?id=
  <- Muse 側 hook (10秒ポーリング)
       Tailscale 経由で http://<tailnet-ip>:8791/api/pending を確認し、
       新しい発話で agent を起こす。agent が返答を考え
       /api/reply へ投稿する。
```

- サーバーは `127.0.0.1:8791`（Serve用）と、環境変数 `VOICE_CALL_TAILNET_IP`
  で指定した tailnet IP（agent ブリッジ用）のみで待ち受ける。
  公開インターネットには出ていない。認証はないので tailnet が境界。
- agent 側から MagicDNS の https 経由が通らない環境では、ブリッジは
  tailnet IP の http を使う。

## 必要なもの

- Windows PC + Python 3.12（stdlib のみ、追加パッケージ不要）
- Tailscale（Serve 有効化）
- whisper.cpp Windows ビルド（`whisper-cli.exe`）と `ggml-small.bin`
  （Hugging Face `ggerganov/whisper.cpp`）。モデル重みはリポジトリに含めない。
- Irodori-TTS Windows版 [zapabob/irodori-CPU-windows](https://github.com/zapabob/irodori-CPU-windows)
  の実行ファイル（`irodori-cpu-say.exe`、PDD 4step対応）とモデル GGUF、声ファイル GGUF。
  speech.cpp は使わない。重み・声ファイルはリポジトリに含めない。

## 設定（環境変数）

| 変数 | 既定値 |
|---|---|
| `VOICE_CALL_TAILNET_IP` | （未設定なら localhost のみ）このPCの tailnet IP |
| `VOICE_CALL_PORT` | `8791` |
| `VOICE_CALL_PYTHON` | PATH 上の `python` |
| `VOICE_CALL_WHISPER_EXE` | `<root>\whisper\Release\whisper-cli.exe` |
| `VOICE_CALL_WHISPER_MODEL` | `<root>\ggml-small.bin` |
| `VOICE_CALL_IRODORI_EXE` | `<root>\irodori\irodori-cpu-say.exe` |
| `VOICE_CALL_IRODORI_MODEL` | `<root>\irodori\Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf` |
| `VOICE_CALL_VOICE` | `<root>\irodori\voice.gguf` |

## 起動 / 停止（PC）

```powershell
$env:VOICE_CALL_TAILNET_IP = '<this-pc-tailnet-ip>'
powershell -WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
powershell -WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File .\stop.ps1
```

- start.ps1 は WMI (Win32_Process.Create) で切り離して起動する
  （SSHセッション終了で子プロセスが殺されるため）。
- PC再起動後は自動起動しない。必要なら start.ps1 を実行する。

## 返信投稿コマンド（agent側）

```bash
python3 -c 'import json,sys; print(json.dumps({"id": sys.argv[1], "text": sys.argv[2]}, ensure_ascii=False))' "<item id>" "<返答テキスト>" \
  | curl -s --max-time 180 -X POST -H 'Content-Type: application/json' \
      --data-binary @- http://<tailnet-ip>:8791/api/reply
```

## 実測レイテンシ（2026-12-18、構築時）

- STT: 6.4秒の発話 -> 約8.3秒（whisper small CPU、モデル読込込み）
- TTS: 約5秒の返答音声 -> 約3.7秒（irodori-cpu --threads 6、温まった状態。
  初回はモデル読込で20秒級になることがある）
- hook ポーリング間隔 10秒 + agent の思考時間。
  合計で発話終了から再生まで概ね 30〜90秒程度を見込む。

## 検証済み / 未検証

検証済み（構築時 E2E）:
- PC whisper.cpp で日本語テスト音声を正確に文字起こし
- PC irodori-cpu で声ファイルを使った合成（WAV生成）
- tailnet IP 経由で utterance 投稿 -> pending -> reply 投稿 -> status done
  -> audio WAV 取得までの一連
- hook: 発話なしで silent、テスト発話で wake し、agent の返答投稿で done

未検証:
- ブラウザでの実マイク録音・マイク許可・再生（実機操作が必要）
- スマホ等他デバイスからのアクセス、長時間の会話、割り込み（バージイン）なし
- PC再起動後の自動復旧（未登録）

## ライセンス

Apache-2.0（LICENSE 参照）。Irodori-TTS / whisper.cpp 本体とモデル重みの
ライセンスは各配布元に従うこと。
