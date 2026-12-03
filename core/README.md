# Hikari core (Person B: Brain & Voice)

The local process the desktop app talks to over `ws://127.0.0.1:8765/ws`, using the protocol in
[`packages/protocol`](../packages/protocol/schema/protocol.schema.json). It replaces
`pnpm -F desktop fake-core`.

One turn:

```
push-to-talk audio ─► Hima-ASR ─► stt.final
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
uv sync --extra speech                       # Python deps + speech engines (Hima-ASR, MLX Whisper, Kokoro)
uv run python ../scripts/fetch_models.py     # Hima-ASR (0.38 GB) + Whisper (0.46 GB) + Kokoro (0.35 GB) + `ollama pull qwen3.5:4b` (4 GB)
uv run hikari-core                           # ws://127.0.0.1:8765/ws
```

Then run the app (`pnpm dev`) or the protocol console (`pnpm -F desktop console`). The core loads its models in the
background for 10–40 s after starting. Connections work during that time, but the first turn waits for the models.

Model weights are stored in the Hugging Face cache (`~/.cache/huggingface`, or `HF_HOME`) and in Ollama's store. They
are never put in the repo. Their licences are listed in [`docs/LICENSES.md`](../docs/LICENSES.md).

### Without the models

| Command | STT | LLM | TTS |
|---|---|---|---|
| `uv run hikari-core` (`--engines auto`) | Hima-ASR (`--stt whisper` for Whisper) | Ollama / cloud | Kokoro; falls back to macOS `say` if the speech extra is missing |
| `uv run hikari-core --engines say` | Hima-ASR | Ollama / cloud | macOS `say` (lips follow loudness) |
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
| `--stt` | `HIKARI_STT` | `hima`: Hima-ASR, ~0.15 s, 11 Indic languages + English, Hindi words in Devanagari with English kept in Latin. `whisper`: mlx-whisper, ~1.4 s, any language. `hima` falls back to Whisper if `mlx-lm` is missing. Without `--stt`, a Whisper `--stt-model` (or an older `HIKARI_STT_MODEL`) selects `whisper` |
| `--stt-model` | `HIKARI_STT_MODEL` | the chosen engine's repo: `Prahaladha/hima-asr-mlx-4bit` (pinned revision) or `mlx-community/whisper-large-v3-turbo-q4` |
| `--voice-en` / `--voice-hi` | `HIKARI_VOICE_EN` / `HIKARI_VOICE_HI` | `af_heart` / `hf_alpha` ([Kokoro voices](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md)) |
| `--tts-device` | `HIKARI_TTS_DEVICE` | `cpu` (`mps` is faster on its own, but competes with Ollama for the GPU) |
| `--log-level` | `HIKARI_LOG_LEVEL` | `INFO` |

## Tests

```bash
cd core
uv sync                    # the tests don't need the speech extra
uv run pytest              # unit + WebSocket end-to-end (mock engines) + the real protocol console, if Node is installed
uv run ruff check .
uv run ruff format .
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
- `latency.mark`: `eos`, `stt_final`, `llm_first_token`, `tts_first_chunk`, in ms since the end of speech. For
  always-listening turns, that includes the silence the core waited for.
- **Always-listening** (`audio.in.chunk {pushToTalk: false}`, the app's open-mic mode) is in `hikari_core/turns.py`:
  - **Detection:** Silero VAD finds speech and sends `state listening`. After 200 ms of silence, Smart Turn v3.2
    scores the last ≤ 8 s of audio. Above 0.5 the turn ends (`turn.start {reason: "vad"}`); otherwise the turn ends
    after 1.5 s of silence. Blips under 250 ms are dropped. Without the models (mock engines, missing extra), a
    loudness VAD with a 700 ms silence endpoint stands in.
  - **Her own voice:** speech that starts while her voice is audible becomes a turn only if the app also sent
    `barge_in`. Otherwise it's treated as echo of her voice and ignored. When she's audible is estimated from
    `tts.chunk` durations, plus the app's 30 ms scheduling lead and the output latency (`--output-latency-ms` /
    `HIKARI_OUTPUT_LATENCY_MS`, default 160 ms for Bluetooth; set your own for speakers).
  - **Pauses mid-sentence:** if the user goes on talking while she's still thinking, the early reply is dropped
    without being remembered, and its audio is joined to the rest of the sentence. Only a turn that ended on a pause
    is joined. A text turn, or a turn cut off by the 60 s cap, never is, and joined audio is capped at 60 s.
  - **Not tested with a real voice yet.** With Smart Turn's own preprocessing (8 s window, silence padded at the
    start), the `say` test clips score 0.91–0.99 when complete and mostly 0.01–0.41 when cut mid-sentence. The
    complete Hinglish clip scored 0.11, though, so it would wait for the 1.5 s forced end. It needs testing with a
    person in the app.
- **Not implemented yet:**
  - `memory.query` returns an empty result, and `memory.upsert` / `memory.delete` return
    `error memory.*_failed` (M5);
  - Voice Lab returns `error voice_lab.not_implemented` (M6);
  - tools (M7).

## Latency

Measure it on your Mac. The script runs the real pipeline with the same engines and flags as `hikari-core`, and makes
its own voice clips with `say`:

```bash
cd core && uv run python ../scripts/bench_pipeline.py [--runs 3] [--only voice-en text-en] [--llm-provider groq …]
```

Two columns matter, both counted from the end of speech (or the end of typing):
- **in core:** when her voice would start if playback were instant.
- **audible:** in core plus the app's audio output latency (`--output-latency-ms`, default 160 ms). This is what the
  1.2 s target is checked against. 160 ms is the output latency measured with Bluetooth headphones on an M2
  (`pnpm -F desktop avsync`, docs/PLAN.md). Built-in speakers are usually much lower, so pass your own measurement.
  WebSocket delivery and WebAudio scheduling (a few ms) are not included.

Each turn uses a production-sized prompt: a real persona (`--character`, default `hiyori`) and a full conversation
history (`--history`, default 12 exchanges, the core's maximum). Each call adds one new exchange, and the oldest
falls out of the capped window, as in a long real conversation. So only the system prompt stays a fixed prefix that
Ollama's prompt cache can reuse.

M2 16 GB, warm models, Hima-ASR + local `qwen3.5:4b` + Kokoro, persona hiyori with a full 12-exchange window, median
of 3 runs (2026-12-03):

| Case | STT | LLM first token | first sentence | in core | **audible (+160 ms)** |
|---|---:|---:|---:|---:|---:|
| voice, English | 0.37 s | 2.54 s | 2.73 s | 3.31 s | **3.47 s** |
| voice, Hindi | 0.21 s | 2.34 s | 2.55 s | 3.16 s | **3.32 s** |
| voice, Hinglish | 0.22 s | 2.53 s | 2.78 s | 3.34 s | **3.50 s** |
| text, English | — | 2.18 s | 2.77 s | 3.83 s | **3.99 s** |
| text, Hinglish | — | 2.17 s | 2.57 s | 3.35 s | **3.51 s** |

**The 1.2 s target is not met.** The LLM's prompt processing decides it:
- **Full window:** once the window is full, the history right after the system prompt changes every turn. Ollama
  then processes the whole ~1,400-token history again, taking ~2.0–2.5 s, and 5.5–5.9 s on full cache misses.
- **Shorter conversations:** while the window is still filling up, the old history stays a stable prefix and that
  step takes ~0.3–0.5 s.
- **Fix to try:** keep history append-only between summaries instead of sliding it every turn, so the prefix stays
  stable.
- **Earlier figures were optimistic:** the 1.0–1.4 s figures from 2026-12-02 came from runs that replayed identical
  prompts. DECISIONS 2026-12-03 has the details.

At the end of M0 the in-core times were 4.5–6.5 s for voice and 3.5–4.5 s for text. DECISIONS 2026-12-02 lists each
change. With `--stt whisper`, voice turns take about 1.3 s longer.

These are push-to-talk turns measured from key release. Always-listening turns will add the VAD and turn-detection
wait (~200–300 ms, research 03).
