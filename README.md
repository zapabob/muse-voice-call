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
       POST /api/utterance : whisper-server常駐 (ggml-small-q5_1, GPU推奨, ja) で文字起こし -> pendingキュー
       GET  /api/pending   : 未返答の発話一覧
       POST /api/reply     : 返答テキスト -> 文ごとに irodori-CPU-windows (PDD 4step) -> WAV parts
       GET  /api/status?id= / GET /api/audio?id=&part=n / GET /api/filler (相づちキャッシュ)
  <- Muse 側 hook (5秒ポーリング、プラットフォーム最小値)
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
- whisper.cpp Windows ビルド（CUDA版推奨。`whisper-server.exe` を常駐させ
  モデルを読込済みに保つ）と量子化モデル `ggml-small-q5_1.bin`（190MB、
  Hugging Face `ggerganov/whisper.cpp`）。モデル重みはリポジトリに含めない。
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
| `VOICE_CALL_WHISPER_SERVER_EXE` | `<root>\whisper\Release\whisper-server.exe` |
| `VOICE_CALL_WHISPER_MODEL` | `<root>\ggml-small-q5_1.bin` |
| `VOICE_CALL_TTS_THREADS` | `12` |
| `VOICE_CALL_FILLER_TEXT` | `うん、聞いてるよ。`（起動時に1回だけ合成しキャッシュ） |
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

## 実測レイテンシ（2026-12-18、Ryzen 5 4500 / RTX 5060 Ti、6.4秒テスト発話、各5回中央値）

STT（常駐 whisper-server、テスト文は small 系で完全一致）:
- small f16 CPU: 4.53秒 / small-q5_1 (190MB) CPU: 4.07秒
- **small-q5_1 GPU (CUDA): 0.32秒**（初回のみウォームアップ要、起動時に無音で実施）
- base-q5_1 (60MB) GPU: 0.19秒だが「ボブニャン→ぼぶんやん」「音声通話→音声2話」と誤認識
- kotoba-whisper-v2.0-q5_0 (538MB、日本語蒸留) CPU: 19.96秒・完全一致、GPU: 空文字で使用不可
- Haas-ja-v1.5 GGUF（third-intelligence、Apache-2.0、2026-12-18夜に変換・計測）:
  q8_0 (634MiB) CPU 12スレッドで推論中央値 約0.76秒、q4_k (344MiB) 約0.65〜0.81秒。
  テスト文3件（6.40/3.64/5.88秒）とも句読点付きで正確（「午後3時」表記）。
  ただし CLI 毎回起動はモデル読込込みで q8_0 約2.18秒 / q4_k 約1.52秒。
  CUDA/Vulkan ビルドはこのPCでは不可（CUDA 13.3 のコンパイラ判定失敗、Vulkan SDKなし）。
  常駐 whisper GPU 0.32秒より遅いため既定 STT は whisper のまま。Haas は
  GPUなし環境や句読点精度を優先する場合の代替候補。
- 旧構成（small f16 CLI、毎回モデル読込）: 8.3〜11.38秒

TTS（irodori-cpu-say、--low-memory なし）:
- 全文（4.36秒音声）: threads 6 で3.40秒、threads 12 で2.73〜3.08秒
- 最初の1文（1.48秒音声）: threads 12 で1.73秒。文ごとに合成し出来た順に再生する
- 相づち（filler）はキャッシュ済みWAVを録音停止直後に再生するので、
  最初の声までの遅延はほぼページ側の再生開始のみ（agent/トークン不使用）

残る支配項は agent の wake + 思考時間（hook 5秒ポーリング + 新規worker起動）。
ここが数秒〜十数秒かかるため、意味のある返答の開始は STT/TTS を詰めても
その分だけ残る。

## トークン / KVキャッシュ節約の設計

- 発話ごとに新規 worker agent を起こすと、システムプロンプトと文脈を
  毎回読み直す。節約の本命は返答を短くすることではなく、思考を
  **1つの常駐チャットセッションに統合**し、システムプロンプト＋履歴の
  prefix を再利用（KV/プロンプトキャッシュ）すること。
- ただし現行の hook は wake のたびに worker agent を起動し、delivery 先は
  報告先であって思考先ではない。hook スクリプトには資格情報がなく、
  常駐チャットへ直接発話を投げる経路は現状ない。worker から
  `chat.send_message` で常駐チャットへ転送する案は worker 起動分が
  残るうえ二重のターンになるため、キャッシュ効果は未観測・未採用。
  常駐セッションへ直接届く経路が用意できたらそちらへ切り替える。
- サーバー/ページ側の節約（実装済み）: 相づちはローカル生成キャッシュで
  agent を起こさない、履歴は直近20件に制限、transcript は500字で切り捨て、
  hook の seen リストで同一 item の二重 wake を防止、成功時の
  メインチャット報告なし。返答の長さは自然な1〜3文のまま。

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
