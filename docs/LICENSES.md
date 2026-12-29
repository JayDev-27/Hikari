# Third-party models & assets

Nothing in this table is committed to git unless marked "committed".

| Asset | Source | Licence / terms | Obligations | Status |
|---|---|---|---|---|
| Live2D Cubism Core for Web | Cubism SDK for Web 5-r.5 zip (user downloads from live2d.com) | Live2D Proprietary Software License | Ship only files in `RedistributableFiles.txt`, inside the app; pass PSLA-equivalent terms to end users (EULA/About); never in repo; SDK Release License needed if publisher ≥ ¥10M/yr | fetched by `pnpm fetch:assets --sdk …` |
| Hiyori (Live2D sample) | github.com/Live2D/CubismWebSamples | Free Material License (Original Character) | Credit "This content uses sample data owned and copyrighted by Live2D Inc."; no design changes; commercial only < ¥10M; no sexual/violent/political content; no sample sounds | fetched |
| Haru (Live2D sample) | same | Free Material License | Credit; < ¥10M; no sample sounds | fetched |
| VRM1_Constraint_Twist_Sample | github.com/vrm-c/vrm-specification | VRM Public License 1.0 (redistribution + corporate OK) | Credit "(c) 2022 pixiv Inc." | M3 |
| Seed-san | github.com/vrm-c/vrm-specification | VRM Public License 1.0 | Credit required: "Seed-san model by VirtualCast, Inc." | M3 |
| three-vrm-girl (VRM 0.0 sample) | github.com/pixiv/three-vrm (tag v0.6.11, `packages/three-vrm/examples/models/`) | VRoid Hub conditions in the file: everyone may use, redistribute and modify; commercial use allowed; credit not required | None. Used only for local testing of the VRM renderer, never committed | local test only |
| three.js 0.187.0, @pixiv/three-vrm 3.5.5 | npm | MIT | Keep the licence notices (bundled in the app) | dependency |
| Hima TTS Nano (`Prahaladha/hima-tts-nano-hi`) | Hugging Face | **`other`, no licence text — all rights reserved** | Do not ship until the author grants a licence | B, prototype only |
| Hima-ASR (`Prahaladha/hima-asr-mlx-4bit`, revision `d29cb7b`) | Hugging Face | Apache-2.0 (Hima's code and changes, Qwen3-ASR-derived encoder) + **Gemma Terms of Use** (the text decoder is a Gemma Model Derivative) | Pass the Gemma Terms of Use and Prohibited Use Policy (§3.2) on to users: the app's About/EULA must do this before any release (M8). Keep `LICENSE`/`NOTICE` | B, core default STT since M1. Weights fetched into the HF cache. **Inference code vendored, trimmed:** `core/hikari_core/engines/vendor/hima_mlx.py` with `LICENSE-hima`/`NOTICE-hima` |
| Whisper large-v3-turbo, MLX 4-bit (`mlx-community/whisper-large-v3-turbo-q4`) | Hugging Face (OpenAI weights, converted by mlx-community) | MIT | Keep the licence notice if bundled | B, core STT fallback (`--stt whisper`); fetched by `scripts/fetch_models.py` into the HF cache |
| Kokoro-82M (`hexgrad/Kokoro-82M`) + voices `af_heart`, `hf_alpha` | Hugging Face | Apache-2.0 | Keep the licence notice if bundled | B, core M0 TTS; fetched into the HF cache |
| espeak-ng (via `espeakng-loader`, Kokoro's Hindi G2P) | PyPI wheel | GPL-3.0 | Used as a separate library in the dev core; check before bundling it in the signed app (M8) | B, dependency |
| Silero VAD v5 ONNX (`onnx-community/silero-vad`, revision `e71cae9`, `onnx/model.onnx`) | Hugging Face (snakers4/silero-vad weights) | MIT | Keep the licence notice if bundled | B, core always-listening VAD; fetched into the HF cache |
| Smart Turn v3.2 CPU (`pipecat-ai/smart-turn-v3`, revision `f766f81`, `smart-turn-v3.2-cpu.onnx`) | Hugging Face | BSD-2-Clause | Keep the copyright notice and licence if bundled | B, core always-listening end-of-turn model; fetched into the HF cache |
| Qwen3.5 4B (`qwen3.5:4b`, Ollama) | Ollama library | Apache-2.0 | None for local use | B, core M0 default LLM; `ollama pull`, Ollama's store |
| EmbeddingGemma 300M (`embeddinggemma`, Ollama; 307.58M params, BF16, 621 MB) | Ollama library (Google weights) | **Gemma Terms of Use** (last modified 2025-03-24) | Pass the Gemma Terms of Use and Prohibited Use Policy (§3.2) on to users (About/EULA) if redistributed; local `ollama pull` use only; never commit weights | B, core default semantic memory embeddings (`HIKARI_EMBED_MODEL`); fetched via `ollama pull` into Ollama's store |
| Character packs (`characters/*/character.json`, persona.md) | this repo | project licence | — | committed |
| Authored Cubism rigs, textures and motions (`characters/{makima,reze,rize,lu-guang,cheng-xiaoshi}/model/`) | Hikari rigs and illustrations based on official character sheets | Underlying franchise designs belong to their respective rights holders | See each pack’s source | committed |
| Hikari logo / app icon (`assets/brand/`) | artwork supplied for Hikari | — | — | committed |

Makima, Reze, Rize Kamishiro, Lu Guang and Cheng Xiaoshi use AI-generated fan illustrations with separately edited blink and speech frames. The franchise character designs belong to their respective rights holders. Each pack records its visual reference. [Link Click character sheets](https://link-click.jp/1st/character/) · [Chainsaw Man character sheets](https://chainsawman.dog/movie_reze/character/) · [Rize Kamishiro character sheet](https://www.marv.jp/special/tokyoghoul/first/chara_03.html)

The authored runtime models were exported with the MIT-licensed Stretchy Studio MOC3 writer at revision `24a83a2`. [Stretchy Studio exporter](https://github.com/MangoLion/stretchystudio/tree/24a83a27ba43e43e9d2e3de5e33994594e6199c2/src/io/live2d)
