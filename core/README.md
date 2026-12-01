# Hikari core (Person B: Brain & Voice)

The local process the desktop app talks to over `ws://127.0.0.1:8765/ws`, using the protocol in
[`packages/protocol`](../packages/protocol/schema/protocol.schema.json). It replaces
`pnpm -F desktop fake-core`.

One turn:

```
push-to-talk audio ─► Whisper STT ─► stt.final
text.in ────────────────────────────┐
                                    ▼
             persona.md + history ─► LLM (streamed) ─► llm.token (tag-free text)
                                    │
             cue tags  [joy] <wave> ├─► avatar.emotion / avatar.gesture (tied to a tts.chunk seq)
             sentences              └─► Kokoro TTS ─► tts.chunk {pcm, phonemes with timings} … tts.end
```

Sentences are synthesised while the LLM is still writing, so audio starts after the first sentence.
`barge_in` (or pressing push-to-talk again, or a new `text.in`) stops the turn, and only what the
user actually heard is kept in the history.

## Setup (macOS, Apple silicon)

Needs [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com). uv installs Python 3.12 by itself.

```bash
cd core
uv sync --extra speech                       # Python deps + speech engines (MLX Whisper, Kokoro)
uv run python ../scripts/fetch_models.py     # Whisper (0.46 GB) + Kokoro (0.35 GB) + `ollama pull qwen3.5:4b` (4 GB)
uv run hikari-core                           # ws://127.0.0.1:8765/ws
```

Then run the app (`pnpm dev`) or the protocol console (`pnpm -F desktop console`). The core loads its models in the
background for 10–40 s after starting. Connections work during that time, but the first turn waits for the models.

Model weights are stored in the Hugging Face cache (`~/.cache/huggingface`, or `HF_HOME`) and in Ollama's store. They
are never put in the repo. Their licences are listed in [`docs/LICENSES.md`](../docs/LICENSES.md).

### Without the models

| Command | STT | LLM | TTS |
|---|---|---|---|
| `uv run hikari-core` (`--engines auto`) | Whisper | Ollama / cloud | Kokoro; falls back to macOS `say` if the speech extra is missing |
| `uv run hikari-core --engines say` | Whisper | Ollama / cloud | macOS `say` (lips follow loudness) |
| `uv run hikari-core --engines mock` | fake | canned reply | tone + fake phonemes: no models and no network (tests, CI, protocol work) |

### Choosing the LLM

```bash
uv run hikari-core --llm-model qwen3.5:9b                         # another Ollama model
HIKARI_KEY_GROQ=… uv run hikari-core --llm-provider groq          # Groq, Cerebras, OpenRouter, OpenAI
uv run hikari-core --llm-provider lmstudio --llm-base-url http://127.0.0.1:1234/v1 --llm-model <id>   # any OpenAI-compatible server
```

API keys are read from `HIKARI_KEY_<PROVIDER>`. The app's sidecar supervisor will pass Keychain keys this way
(DECISIONS 2026-11-26). Until then, a dev shell can read a saved key with
`security find-generic-password -s com.hikari.companion -a groq -w`.

### Other options

Each flag can also be set with an environment variable.

| Flag | Env | Default |
|---|---|---|
| `--port` | `HIKARI_PORT` | `8765` |
| `--stt-model` | `HIKARI_STT_MODEL` | `mlx-community/whisper-large-v3-turbo-q4` (`mlx-community/whisper-large-v3-turbo` is about 0.5 s faster per turn on an M2, but 1.6 GB) |
| `--voice-en` / `--voice-hi` | `HIKARI_VOICE_EN` / `HIKARI_VOICE_HI` | `af_heart` / `hf_alpha` ([Kokoro voices](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md)) |
| `--tts-device` | `HIKARI_TTS_DEVICE` | `cpu` (`mps` is faster on its own, but competes with Ollama for the GPU) |
| `--log-level` | `HIKARI_LOG_LEVEL` | `INFO` |

## Tests

```bash
cd core
uv sync                    # the tests don't need the speech extra
uv run pytest              # unit + WebSocket end-to-end (mock engines) + the real protocol console, if Node is installed
uv run ruff check .
uv run python ../scripts/gen_protocol.py --check   # generated Pydantic models match the schema
```

Every frame the core sends in the tests is validated against `protocol.schema.json` with `jsonschema`.

## Layout

| Path | What |
|---|---|
| `hikari_core/server.py` | FastAPI app, `/ws` and `/health`, clients, broadcast, turn start/cancel, history |
| `hikari_core/pipeline.py` | one turn: STT → LLM stream → tags + sentences → TTS → protocol events |
| `hikari_core/protocol.py` | **generated** Pydantic models (`scripts/gen_protocol.py`); do not edit |
| `hikari_core/prompt.py` | system prompt: spoken-reply rules, cue-tag syntax, `persona.md` |
| `hikari_core/text/` | streaming sentence splitter, cue-tag parser, language guess |
| `hikari_core/engines/` | STT / LLM / TTS behind small interfaces (`__init__.py`), plus mock engines |

## Protocol behaviour

- `hello` gets a `hello {role: "core"}` reply. A different major version gets `error {code: "protocol_mismatch"}`, and
  the core closes the connection.
- Replies are sent to every `ui` client and to the client that started the turn. This lets the console make the app
  speak, the same way the fake core does.
- Event order for a turn: `turn.start` → `state thinking` → (`stt.final`) → `llm.token`… → for each sentence: cues,
  then `tts.chunk` (`state speaking` before the first chunk) → `tts.end {complete}` → `state idle`. An interrupted
  turn ends with `tts.end {barge_in}` before the next turn starts. A failure sends `error {recoverable: true}` and
  then `tts.end {error}`.
- `latency.mark`: `eos`, `stt_final`, `llm_first_token`, `tts_first_chunk` (ms since end of speech).
- **Not implemented yet:**
  - always-listening audio (`pushToTalk: false`) is ignored until Silero VAD lands (M1);
  - `memory.query` returns an empty result, and `memory.upsert` / `memory.delete` return
    `error memory.*_failed` (M5);
  - Voice Lab returns `error voice_lab.not_implemented` (M6);
  - tools (M7).

## Measured (M2, 16 GB, warm models, local `qwen3.5:4b`)

| Stage | Time |
|---|---|
| Whisper STT, 2 s utterance | 2.3–2.8 s (Whisper always encodes a 30 s window) |
| Ollama first token | 0.6–2.2 s |
| Kokoro, one sentence (CPU, while the LLM generates) | 0.3–1.5 s |
| **First audio after end of speech** | **≈ 4–6 s (voice) · 3.5–4.5 s (text)** |

This is well above the 1.2 s M1 target. The M1 work is: Hima-ASR or streaming STT, smart-turn,
`scripts/bench_pipeline.py`, and a cloud LLM option for the Standard profile.
