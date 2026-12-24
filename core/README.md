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

### In the bundled app (no repo, no uv)

`pnpm build` runs `scripts/build_core_runtime.sh` first. It installs python-build-standalone CPython 3.12 (through uv)
plus every locked dependency of `uv sync --extra speech` into `build/core-runtime/hikari-core/` (~1.6 GB, no venv, so
the folder works from anywhere). Tauri copies it to `Hikari.app/Contents/Resources/hikari-core/`, and the app's core
supervisor runs `bin/hikari-core`, a launcher that sets `PYTHONHOME`. Re-runs are skipped while `uv.lock`,
`pyproject.toml` and `hikari_core/` are unchanged (`--force` rebuilds).

No weights ship. On first start the core downloads Hima-ASR, Kokoro and the turn-taking models into the Hugging Face
cache (~0.7 GB, about a minute), and `ollama pull`s the model when Ollama is the main LLM. When Ollama is missing or
not running, the log, `GET /health` → `setup` (shown in the app's onboarding) and the error of a failed turn say how
to fix it. `core/hikari_core/first_run.py` has the details.

### Run at login

On macOS, `scripts/hikari-service.sh` installs the core and the phone bridge as LaunchAgents
(`com.hikari.core` and `com.hikari.bridge`), so both start at login and come back after a logout or reboot.
The script needs [`uv`](https://docs.astral.sh/uv/) on your `PATH`.

```bash
./scripts/hikari-service.sh install    # write both plists and start them now
./scripts/hikari-service.sh status     # show whether each service is running
./scripts/hikari-service.sh logs       # follow both stdout and stderr logs
./scripts/hikari-service.sh restart    # restart both services
./scripts/hikari-service.sh uninstall  # stop both and remove the plists
```

The plists live in `~/Library/LaunchAgents/` and logs in `~/Library/Logs/Hikari/`. The script records the
absolute paths of `uv` and this checkout at install time; re-run `install` after moving the repo or changing
your `uv` install. `install` is safe to run again. Tokens are never copied into a plist: set up `core/.env`
(see `core/env.example`) and the bridge reads it from the checkout at start-up.

### Without the models

| Command | STT | LLM | TTS |
|---|---|---|---|
| `uv run hikari-core` (`--engines auto`) | Hima-ASR (`--stt whisper` for Whisper) | Ollama / cloud | Kokoro; falls back to macOS `say` if the speech extra is missing |
| `uv run hikari-core --engines say` | Hima-ASR | Ollama / cloud | macOS `say` (estimated phone timing, loudness fallback) |
| `uv run hikari-core --engines mock` | fake | canned reply | tone + fake phonemes: no models and no network (tests, CI, protocol work) |

### Replay a recorded turn

With the live core already running, capture a text or push-to-talk turn from the repo root:

```bash
uv --directory core run python ../scripts/record_turn.py ../fixtures/turns/demo.jsonl --text "Aaj ka plan kya hai?"
# For voice input, use --wav /path/to/input.wav (PCM16) instead of --text.
```

Stop the live core, then start the replay core on the usual port:

```bash
uv --directory core run hikari-core --replay-turn ../fixtures/turns/demo.jsonl
```

Each text or mic turn delivers the recording's reply with the original event spacing, PCM, phoneme timings, emotions,
and gestures. A mic trigger also replays the recorded transcript. The core assigns a new turn ID each time and handles
barge-in as usual. Replay loads no models. The protocol console or desktop app connects as it would to the live core.
Latency marks describe the captured turn. Use the live pipeline benchmark to measure model latency.
See [fixture format](../fixtures/turns/README.md) for what the file contains.

### Choosing the LLM

```bash
uv run hikari-core --llm-model qwen3.5:9b                         # another Ollama model
HIKARI_KEY_NVIDIA=… uv run hikari-core --llm-provider nvidia      # NVIDIA NIM
HIKARI_KEY_GROQ=… uv run hikari-core --llm-provider groq          # Groq, Cerebras, OpenRouter, OpenAI
uv run hikari-core --llm-provider lmstudio --llm-base-url http://127.0.0.1:1234/v1 --llm-model <id>   # any OpenAI-compatible server
HIKARI_KEY_GROQ=… HIKARI_KEY_CEREBRAS=… uv run hikari-core --llm-provider groq --llm-fallback cerebras,ollama
```

**Failover** (`engines/router.py`): when the main provider fails, the next one in `--llm-fallback` answers. The
default `auto` falls back to local Ollama when the main provider is a cloud one, and to nothing when it's already
local, so a local conversation never goes to the cloud unless you list a cloud provider. `none` turns it off.
- Down, erroring, or no first token within 8 s (32 s for a local model that may be loading): the next provider
  answers the same request.
- Cut off mid-reply: the next provider finishes the same sentence. Ollama continues her partial reply as its own
  turn; cloud providers are asked to continue, and any words they repeat are trimmed.
- A failed provider rests and is skipped: rate limit = its Retry-After or 60 s, rejected key = 10 min, anything else
  20 s, doubling up to 5 min. With every provider resting, they are tried anyway.
- The Settings window's provider badges follow it (`provider.status`: active, failover, benched with the reason, ok).

API keys are read from `HIKARI_KEY_<PROVIDER>`. The app starts the core itself (`core_supervisor.rs`, DECISIONS
2026-12-10) and passes the Keychain keys this way, with the Conversation provider/model from Settings as
`HIKARI_LLM_PROVIDER` / `HIKARI_LLM_MODEL`; a core already running on port 8765 (`pnpm core`) is used instead. A dev
shell can read a saved key with `security find-generic-password -s com.hikari.companion -a groq -w`.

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

## Mood

She has a mood (`mood.py`): valence × arousal per character, moved by the emotions she shows and, a little, by
what you say (English, Hindi and Hinglish words, negation-aware, sad news counting double). It fades back to her
baseline with a 20-minute half-life and is sleepier from 23:00 to 06:00.
- When it has clearly moved from her baseline, a one-line mood note goes with your message (never into the cached
  prompt).
- `avatar.emotion` carries the mood's `valence`/`arousal`. After a reply has played, the app gets a soft resting
  expression that matches the mood, refreshed while she's idle, so her face between replies follows the
  conversation. There's no happy resting face right after sad news.
- When the model forgets the cue tags, her face still reacts: an emotion is inferred from the sentence (and from
  your message, so "Arre nahi!" to "I'm so tired" reads as sympathy).

## Agent tools (M7)

`hikari_core/tools.py` recognises requests in what the user says (English and Hinglish), not in what the model
writes, and sends them to the app as `tool.request` with a safety tier:

| Tool | Tier | What happens |
|---|---|---|
| `open_app` ("open VS Code", "Chrome kholo") | act | The app's confirm dialog asks; `open -a` runs only on `tool.confirm {approved: true}` |
| `timer.set` ("set a 25-min timer", "remind me in 5 minutes to…") | read | Runs at once; when it rings she tells the user in a turn of her own |
| `timer.cancel` ("cancel the timer") | read | Runs at once |

Every call ends with `tool.result`. The panic hotkey's `tool.confirm {callId: "*"}` refuses everything still
waiting. Her reply gets a note saying what is done and what is still waiting, so she never claims an app is open
before it is (DECISIONS 2026-12-10).

## Speaking first (M7)

`hikari_core/proactive.py` lets her start the conversation now and then, as a turn of her own (like a timer ringing):

- **Welcome back** when you return to the Mac after 20+ minutes without keyboard or mouse input (a locked screen
  counts as away).
- **Check-in** when you're at the Mac but haven't talked for 2.5+ hours: something she remembers, how work is going, or
  a break.

Presence is macOS's own idle time (`ioreg`'s `HIDIdleTime`), so she never talks to an empty room. She only speaks while
the app's stage is connected and quiet, never twice within 20 minutes, no welcome between midnight and 7:00 and no
check-in outside 9:00–22:00. These lines stay in the conversation but are never turned into memories. Turn it off with
`--no-proactive` or `HIKARI_PROACTIVE=0`.

## Long-term memory

The core remembers things about the user between conversations, per character, in
`~/Library/Application Support/Hikari/memory.sqlite3` (`--memory-db PATH`; `--no-memory` turns it off).

- **Recall:** each user message gets that character's 6 best-matching memories, attached to the message itself (like
  the language hint), never to the system prompt or the history, so the LLM's cached prompt prefix is unchanged.
  Search is SQLite FTS5 words (Devanagari-safe) plus trigrams (romanised Hinglish spelled different ways), fused with
  reciprocal-rank fusion and weighted by importance and recency. With sqlite-vec from the speech extra and
  [local Ollama embeddings](../docs/CONNECTIONS.md#speech-and-local-memory), semantic matches join the results.
  Indexing runs in idle batches. Edits and deletes invalidate vectors. Important facts and character information
  can be recalled independently of exact wording. Recap requests include a summary of recent memories.
- **Writing:** after 45 s without a turn, one LLM pass reads the new exchanges and the related memories and adds or
  updates facts about the user (and things she said about herself), mem0-style. Replaced facts are kept but hidden.
  Waiting matters: Ollama keeps one prompt cache, so extracting right after a reply would evict the next turn's
  primed prefix. A turn that starts meanwhile cancels the pass; the exchanges wait for the next pause. The core
  primes the LLM again afterwards.
- **Memories window:** `memory.query` (list or search, paging, kind and character filters, `total`),
  `memory.upsert` (edit or add) and `memory.delete` work; failures come back as `error memory.<op>_failed`.

## Messaging bridge (WhatsApp, Telegram)

`hikari-bridge` lets you chat with her from your phone. It is a separate process and a protocol client of the
running core, like the protocol console: a phone message becomes a `text.in` on `ws://127.0.0.1:8765/ws`, a voice note
becomes push-to-talk audio, and the sentences she says go back to the chat as text (and, for a voice note, as a voice
note). Only the numbers / chat ids on the allowlist get an answer; everyone else is ignored and logged.

```bash
pnpm core                                # the core, as usual (any engines)
cp core/env.example core/.env           # fill in the tokens (core/.env is git-ignored)
pnpm bridge                              # = cd core && uv run hikari-bridge
```

A platform starts when its token is set. Tokens and the app secret are read only from the environment (or
`core/.env`, which the bridge loads without overriding your shell; `HIKARI_ENV_FILE` picks another file), so they
never appear in `ps`. Voice notes need `ffmpeg` (`brew install ffmpeg`). Without it the bridge still chats in text.

Good to know:

- **One conversation.** The bridge shares the core's history (one per character, DECISIONS 2026-12-09). She
  remembers on WhatsApp what you told her at the desk, and the other way round. Turns are answered one at a time,
  in order. A phone turn interrupts a reply she is speaking in the app, and pressing push-to-talk interrupts a phone
  turn. The phone then gets what she said up to that point.
- **The app speaks phone replies.** The core sends every turn to the desktop app too, so if the app is open she
  also says the reply out loud on the Mac. For separate, silent phone chats, run a second core and point the bridge at
  it: `uv --directory core run hikari-core --port 8766 --engines say` and `HIKARI_CORE_URL=ws://127.0.0.1:8766/ws`.
- The Mac has to be awake and online. Telegram keeps messages until the bridge polls again. Meta retries a webhook
  for a while, and a retry is answered only once.
- Voice notes over a minute are cut to their last 60 s (the core's push-to-talk limit).

**Chat commands** (answered by the bridge, never sent to her):

| Command | Does |
|---|---|
| `/help` | lists the commands (Telegram's `/start` shows it too) |
| `/status` | whether the core answers, the character the bridge last picked, this chat's voice replies |
| `/persona` · `/persona <id or name>` | lists the character packs in `characters/` · switches to one (`character.select`; it switches the desktop app's character too, since the core has one active character) |
| `/voice on` · `off` · `mirror` | voice notes back always, never, or only for a voice note (per chat; the default is `--voice-replies`) |
| `/memories` · `/memories <words>` | what she remembers about the current character, newest first (or the best matches for the words), numbered, at most 10; long lists arrive as several messages |
| `/forget <number>` | deletes that entry of this chat's last `/memories` list (`memory.delete`), by the memory's id. The list is kept per platform and chat, so one chat can't forget what another chat listed |

Any other `/text` goes to her as a normal message. Switching the LLM from the phone isn't supported: the core picks its
provider at start-up (`--llm-provider`) and the protocol has no message to change it.

The core uses the active character, including switches made on the desktop. After a switch, run `/memories` again
before deleting anything. Numbers stay fixed until the next list. Repeating `/forget 1` cannot delete entry 2.
If the core runs with `--no-memory`, the commands report that memory is turned off.

### Telegram (easiest: no public URL)

1. In Telegram, open **@BotFather**, send `/newbot`, pick a name and a username ending in `bot`. Put the token it
   gives you in `HIKARI_TELEGRAM_TOKEN`.
2. Start `pnpm bridge` and send your bot any message. The bridge logs
   `ignored a message from chat 123456789 … not in HIKARI_TELEGRAM_ALLOW`. Put that id in `HIKARI_TELEGRAM_ALLOW`
   and restart the bridge.
3. Talk to her. Optional: in BotFather, `/setjoingroups` → Disable, so no one can add the bot to a group.

The bridge long-polls `getUpdates`, so nothing on the Mac is exposed to the internet.

### WhatsApp (official Cloud API)

The bridge uses Meta's [WhatsApp Business Cloud API](https://developers.facebook.com/docs/whatsapp/cloud-api), not
an unofficial WhatsApp Web client. Meta delivers messages to a webhook, so the Mac needs a public HTTPS URL (a
tunnel).

1. **Meta app and test number.** Go to [developers.facebook.com](https://developers.facebook.com/apps) → Create
   app, choose the WhatsApp use case ("Connect with customers through WhatsApp"), and create or pick a business
   portfolio. Under **WhatsApp → API Setup** Meta gives you a free test number:
   - copy the **Phone number ID** → `HIKARI_WHATSAPP_PHONE_NUMBER_ID`;
   - **Generate access token** (valid 24 h) → `HIKARI_WHATSAPP_TOKEN`;
   - under "To", add your own WhatsApp number and confirm it with the code Meta sends. A test number can only
     message up to 5 verified numbers. Your number, digits only with country code, goes in `HIKARI_WHATSAPP_ALLOW`.
2. **App secret.** App settings → Basic → App secret → `HIKARI_WHATSAPP_APP_SECRET`. The bridge rejects any
   webhook call whose `X-Hub-Signature-256` isn't signed with it.
3. **Verify token.** Make up a random string (`openssl rand -hex 16`) → `HIKARI_WHATSAPP_VERIFY_TOKEN`.
4. **Start the bridge and a tunnel** to `http://127.0.0.1:8780` (`HIKARI_WHATSAPP_PORT`):

   ```bash
   pnpm bridge
   brew install cloudflared && cloudflared tunnel --url http://127.0.0.1:8780   # prints https://<random>.trycloudflare.com
   # or: brew install ngrok && ngrok http 8780
   ```

   A quick tunnel gets a new URL on every start. For a URL that stays the same, use a
   [named Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) on
   your own domain, or an ngrok static domain. Only `/whatsapp/webhook` does anything. Every POST must carry Meta's
   signature, and only allowlisted senders get a reply.
5. **Webhook.** WhatsApp → Configuration → Webhook → Edit. Set the callback URL to
   `https://<tunnel>/whatsapp/webhook` and the verify token to the one from step 3, then Verify and save. Under
   Webhook fields, **subscribe to `messages`**.
6. Message the test number from your phone. She answers with text, and with a voice note for a voice note. You have
   to write first: WhatsApp only allows free-form replies within 24 h of your last message, and the bridge only ever
   replies.

**Her profile picture.** Put the app's id (App settings → Basic → App ID) in `HIKARI_WHATSAPP_APP_ID` and run
`pnpm bridge --set-whatsapp-photo` once. It uploads `characters/reze/avatar.webp` as a 640×640 JPEG (needs
ffmpeg); pass another image path to use that instead. For Telegram, send the picture to @BotFather with `/setuserpic`.

**A token that doesn't expire:** Business settings → Users → System users → Add (Admin). Assign the app and the
WhatsApp account to it, then Generate token with `whatsapp_business_messaging` and `whatsapp_business_management`,
set to never expire. Put it in `HIKARI_WHATSAPP_TOKEN`. To use your own number instead of the test number, add it
under WhatsApp → API Setup. A personal number moved to the Cloud API generally can't be used in the regular
WhatsApp app any more, so give her a spare number.

**Not used: unofficial WhatsApp Web libraries** (Baileys, whatsapp-web.js). They pair with your personal account by
QR code and need no tunnel, but they break WhatsApp's terms of service and the account can be banned. If you accept
that risk, they could run as a separate opt-in bridge that speaks the same protocol. This repo doesn't ship one.

| Flag | Env | Default |
|---|---|---|
| `--core-url` | `HIKARI_CORE_URL` | `ws://127.0.0.1:8765/ws` |
| `--voice-replies` | `HIKARI_BRIDGE_VOICE_REPLIES` | `mirror` (a voice note gets a voice note back, plus the text); `always`; `off` |
| — | `HIKARI_TELEGRAM_TOKEN` | Telegram off |
| `--telegram-allow` | `HIKARI_TELEGRAM_ALLOW` | required: allowed chat ids, comma separated |
| — | `HIKARI_WHATSAPP_TOKEN`, `HIKARI_WHATSAPP_APP_SECRET`, `HIKARI_WHATSAPP_VERIFY_TOKEN` | WhatsApp off |
| `--whatsapp-phone-number-id` | `HIKARI_WHATSAPP_PHONE_NUMBER_ID` | required with WhatsApp |
| `--whatsapp-allow` | `HIKARI_WHATSAPP_ALLOW` | required: allowed numbers with country code (`+`, spaces and dashes are ignored) |
| `--whatsapp-port` | `HIKARI_WHATSAPP_PORT` | `8780` (the webhook listens on 127.0.0.1 only) |
| `--set-whatsapp-photo [IMAGE]` / `--whatsapp-app-id` | — / `HIKARI_WHATSAPP_APP_ID` | set the WhatsApp profile picture and exit; default image `characters/reze/avatar.webp` |
| `--whatsapp-graph-version` | `HIKARI_WHATSAPP_GRAPH_VERSION` | `v23.0` |
| `--no-whatsapp` / `--no-telegram` | — | start only one platform while both tokens are set |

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
| `hikari_core/memory/` | long-term memory: SQLite store with word + trigram search (`store.py`), fact extraction in quiet moments (`extract.py`) |
| `hikari_core/text/` | streaming sentence splitter, cue-tag parser, language guess, TTS text normaliser (money, phone numbers, Indian digit grouping, units, fractions, decimals, clock times; English and Hindi readings) |
| `hikari_core/engines/` | STT / LLM / TTS behind small interfaces (`__init__.py`), plus mock engines |
| `hikari_core/bridges/` | `hikari-bridge`: core client, WhatsApp Cloud API webhook, Telegram long polling, ffmpeg voice notes |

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

## Profiles, Voice Lab and tools

The stage sends `settings.update` for language and hardware profile on connection and on change. The managed
core also receives the initial profile before warmup. For standalone use set `HIKARI_PROFILE` to `auto`, `lite`,
`standard` or `max`. Light loads local speech on demand and releases it after 90 seconds idle. Balanced warms
speech and releases it after ten minutes. Max keeps it resident. Actual release is checked every 15 seconds.
Model selections, endpoints and credentials come from the launch environment.

[Voice Lab](../voices/README.md) uses `voice_lab.event` for consent, recording, training, evaluation and selection.
Mock and replay sessions use transient voice and memory databases unless explicitly configured. Use
`HIKARI_VOICE_DB` and `HIKARI_MEMORY_DB` to choose separate persistent test files.

Built-in timers and app launches use the core tool flow. [External agents and MCP](../docs/CONNECTIONS.md)
use explicit requests in desktop Chat with native approval.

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
history (`--history`, default 12 exchanges, the core's maximum). Each call adds one new exchange, and the window is
picked exactly as the hub picks it, so Ollama's prompt cache hits and misses as it would in the app. Between turns,
untimed, the next prompt is primed, as the hub does while her reply plays (`--no-prime` skips that).

**History and the prompt cache.** Ollama keeps the previous prompt's KV cache and reuses the longest matching prefix.
The window is append-only from its first message and, once it passes 12 exchanges, jumps forward to the newest 6
(`prompt.cache_window`). After every turn the hub primes the LLM with exactly the next turn's prefix
(`Hub.prime_llm`), so the next reply only has to read the new user message, and a jump (up to ~8 s of prompt work on
an M2) is paid while her reply plays. A turn that starts while priming is still running waits for it. Before this
(2026-12-03), the window slid by one exchange every turn, so only the system prompt was ever cached.

M2 16 GB, warm models, Hima-ASR + local `qwen3.5:4b` + Kokoro, persona hiyori, a conversation past the full window,
median of 6 runs, old and new back to back on the same machine (2026-12-07):

| Case | STT | LLM first token | first sentence | in core | **audible (+160 ms)** | before (sliding window) |
|---|---:|---:|---:|---:|---:|---:|
| voice, English | 0.28 s | 0.76 s | 1.19 s | 1.90 s | **2.06 s** | 4.32 s |
| text, English | — | 0.56 s | 1.19 s | 2.05 s | **2.21 s** | 4.26 s |
| text, Hinglish | — | 0.72 s | 1.02 s | 1.65 s | **1.81 s** | 4.08 s |

**Short-chunk TTS cache.** Short chunks (≤ 32 characters, usually her opening reaction) are synthesised once and
replayed (`engines/tts_cache.py`; `--no-tts-cache` turns it off). In the bench, 40% of first chunks were hits,
saving ~0.55 s each and ~130 ms per turn on average (DECISIONS 2026-12-08). Kokoro stays on the CPU: on MPS it
competes with Ollama for the GPU and gets slower in a real turn.

**The 1.2 s target is still not met**, but the LLM is no longer most of it:
- **LLM first token** is now ~0.6–0.8 s (was ~3.1–3.3 s). Generating the first sentence adds ~0.3–0.6 s.
- **TTS** of the first chunk takes ~0.6–0.8 s, now the biggest single stage left.
- **Spread:** most turns land at 1.1–2.5 s; a few took 3.5–5.2 s, so some prompts still miss the cache.
- These numbers swing a lot with load on the Mac: with other heavy work running (load average 12–17) the same runs
  took 2.5–6 s new and 8–14 s old.

At the end of M0 the in-core times were 4.5–6.5 s for voice and 3.5–4.5 s for text. DECISIONS 2026-12-02 lists each
change. With `--stt whisper`, voice turns take about 1.3 s longer.

These are push-to-talk turns measured from key release. Always-listening turns will add the VAD and turn-detection
wait (~200–300 ms, research 03).


## MCP and agent clients

With the core running, `uv run hikari-mcp` or `uv run hikari-core --mcp` starts the local stdio MCP server. Set `HIKARI_PORT` for another loopback port. See the [connections guide](../docs/CONNECTIONS.md) for client registration and the separate desktop commands for external agents.
