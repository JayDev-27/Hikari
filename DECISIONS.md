# Decisions & assumptions

Newest first. "A" = Person A (Body & Desktop), "B" = Person B (Brain & Voice).

## 2026-12-29 — Semantic memory embeddings: EmbeddingGemma via loopback Ollama (B)

- **Model chosen:** `embeddinggemma` (Google EmbeddingGemma, `gemma3` architecture, 307.58M parameters, BF16,
  768-dim embeddings, 2048 context length, **621 MB** on disk via `ollama pull embeddinggemma`), configured as
  the default `HIKARI_EMBED_MODEL` over loopback Ollama (`127.0.0.1:11434`) with `sqlite-vec` cosine search
  fused into RRF (`store.py`). Falls back cleanly to FTS-only search when Ollama or the model is absent.
- **Licence:** **Gemma Terms of Use** (last modified 2025-03-24), recorded in `docs/LICENSES.md`. Weights are
  fetched locally by Ollama and never committed.
- **Multilingual paraphrase verification:** `test_paraphrase_recall_multilingual` in `core/tests/test_memory.py`
  confirms FTS-only misses and `embeddinggemma` retrieves top-1 paraphrases in English, Devanagari Hindi, and
  romanised Hinglish (cosine similarity 0.593 EN, 0.456 HI, 0.523 Hinglish), and skips cleanly when the model
  or `sqlite_vec` is unavailable.
- **Measured on Apple M5 (16 GB RAM):**
  - Semantic memory (`MemoryStore` + `embeddinggemma`): cold `index_pending(6 rows)` = **1,230 ms** (includes
    model load; runs off the hot path after extraction); warm `recall()` median = **18.0 ms** (min 12.1 ms,
    max 24.3 ms over 10 runs, within the 40 ms retrieval budget in `docs/research/04-llm-memory.md` §3.4).
  - Turn pipeline (`uv --directory core run python ../scripts/bench_pipeline.py --engines mock --runs 3`,
    persona `hiyori`, 12 earlier exchanges, 160 ms output latency): median `first_chunk` **18–19 ms**,
    `in_core` **21–22 ms**, `audible` **181–182 ms**, `total` **133–134 ms** across `voice-en`, `voice-hi`,
    `voice-hinglish`, `text-en`, and `text-hinglish` (all ≤ 1.2 s; baseline for the mock pipeline without a
    `recall` callback—`bench_pipeline.py` constructs `Turn` with `recall=None`, so an integrated turn-path
    latency claim requires a benchmark wired with memory recall).

## 2026-12-27 — TypeScript 7 for `tsc`, TypeScript 6 for ESLint

- `typescript-eslint` needs the TypeScript 6 compiler API and exits on 7.x (stable support is tracked in
  typescript-eslint/typescript-eslint#13457). `apps/desktop` installs both, as the TypeScript 7 announcement suggests:
  `@typescript/native` is TypeScript 7 and provides `tsc`; `typescript` is an alias of `@typescript/typescript6`,
  which only tools that import the API use.
- **Undo it** (one plain `typescript` dependency) once `typescript-eslint`'s peer range includes 7.x.

## 2026-12-14 — English turns stay English; the opening reaction is its own chunk (B)

- **Language:** a character's `defaultLanguage` became an unconditional "Reply in Hinglish" in the system prompt, right
  after "reply in the language the user just used", and English turns had no per-turn reminder, so Hiyori answered
  English in Hinglish ("Arre haan! I'll set a reminder"). The default now only decides unclear turns, and an English
  turn gets an English-only reminder when the character's default is Hindi or Hinglish. The prompt's example
  reactions are labelled by language.
- **Latency:** the first chunk could only end at a comma after 10 characters, so "Oh, let's make something
  delicious!" went to Kokoro whole (0.6–1.0 s on an M2 CPU while Ollama streams; up to ~3 s with other apps busy).
  A one- or two-word reaction before a comma ("Oh," · "Arre haan," · "अरे,") is now a chunk of its own when the
  sentence clearly goes on, and those words are warmed in the TTS cache. "Oh, nice!" stays whole.
- **Measured** (`scripts/bench_pipeline.py --runs 3`, M2 with Spotify and Chrome running, Hiyori, 0 ms output
  latency): first chunk 1.5–1.8 s in every case, against 1.2–4.4 s before; sentence → first chunk went from 0.3–3.3 s
  to ~0 s. The bench now passes the character's `defaultLanguage` like the app does.
- **Still open for 1.2 s:** the LLM, 1.0–1.3 s to the first token plus ~0.4 s to the first sentence end.

## 2026-12-13 — Live settings, voice adaptation and full-body movement

Protocol 0.3.0 adds `settings.update` for profile and language. Provider and key changes restart the managed
core. The desktop keeps keys in Keychain. Older preview selections cannot authorize remote speech. Explicit
agent and MCP calls use separate desktop helpers, each requiring native confirmation. See [Connections](docs/CONNECTIONS.md).

Semantic memory uses only loopback Ollama and falls back to text search. [Voice Lab](voices/README.md)
fits a local style offset against frozen Kokoro weights. Audio, consent and derived data share one deletion
boundary. Compare the held-out samples by ear. Spectral distance and speed cannot establish speaker identity.

Full-body tracking separates eye, neck and shoulder response times. When Cubism Core is installed, all
nine built-ins use Cubism by default. Five have independent Iki exports with different signature gestures.
The Studio selector stores a rig preference per character. The five layered Cubism models project the face
and hair together with a smooth transition at the collar. See [validation results](docs/PLAN.md).

- Reuse HTTP clients across turns, drain the HTTP boundary after the final token with a bounded wait, and buffer overlapping words only for a continuation. Skip application discovery on ordinary chat.
- Check both Iki and Live2D packs. Use capped texture mipmaps for thin Iki outlines, phrase-level motion, gaze-driven lids and the available speech channels on each rig. The artwork remains stylized. The additional Iki mip levels trade GPU memory for smoother sampling.

## 2026-12-10 — The stage recovers when WebKit drops its WebGL context (A's folder, found in B's whole-app test)

In the whole-app test the stage turned into an opaque white box: the caption bubble still showed, but there was no
character and no transparency, until relaunch. The app log had the cause: an uncaught `null is not an object
(evaluating 'this._lastColorMask[0]')` in the Live2D renderer, which happens when the WebGL context is lost (WebGL
getters return null). WebKit drops WebGL contexts under GPU memory pressure, and with Ollama, Kokoro and Hima-ASR all
on Metal sharing unified memory, that pressure is normal for Hikari. No renderer handled `webglcontextlost`.

`src/stage/glRecovery.ts` now watches the stage host for a canvas losing its context. It calls `preventDefault()` so
WebKit may restore the context, then reloads the character on a fresh canvas: when the context comes back, or after
1.5 s if it doesn't. Losses within a minute of each other back off (2, 4, 8 … 60 s). This covers all three renderers,
because it reloads through the same path as a character switch. Checked in a browser with `WEBGL_lose_context`: the old
canvas goes, a working one replaces it, and she's back within 2 s.

Follow-up the same day: in the real app, a loss that WebKit restored straight away started the in-place reload, which
then never finished, so she vanished and only her caption bubble was left. So the stage now also starts an 8 s
watchdog: if she isn't attached again by then, it reloads the whole stage page (fresh JS heap and contexts), which
reconnects to the core within about a second. The same test showed the 4B model filling a name slot with a placeholder
("at 3 a.m., [name].", read as "3 a.m., .") or, when told to just say "you", with "you, you". The system prompt now
says not to address the user by name until they've given it, and the text pipeline drops a comma left dangling before
end punctuation.

## 2026-12-10 — She speaks first: welcome back and check-ins (B; M7 proactive scheduler)

`core/hikari_core/proactive.py`, all in the core, no protocol change. Every 15 s the core reads macOS's idle time (time
since the last keyboard/mouse input, from `ioreg`; it keeps growing while the screen is locked) and may start a turn of
her own (`start_turn(..., own=True)`, as the timer ring does, so it never triggers tools):

- **Welcome back:** after 20+ minutes away, within 30 s of the first input again, if nobody talked meanwhile (the phone
  bridge, say).
- **Check-in:** no conversation for 2.5 hours while you're at the Mac (input within the last minute).

Limits: a stage (role "ui") must be connected, with no reply generating or playing; at least 20 minutes between any two
lines she starts; no welcome from midnight to 7:00, no check-in outside 9:00–22:00. Without idle time (not macOS) she
never speaks first. The note she gets says how long it's been and the local time, and tells her never to write a name
placeholder: in the first live test the 4B model wrote "Welcome back, [name]!", and the dropped tag left "Welcome
back, !". Her own turns stay in the conversation history but are kept out of memory extraction, so a timer or a
check-in note never becomes a "fact" about the user. On by default from the CLI and the app; `--no-proactive` /
`HIKARI_PROACTIVE=0` turns it off. A Settings switch for it waits for the app side (the supervisor already passes env
at spawn).

We read presence from the core rather than the app's lock/display watcher (`presence.rs`) because that would need a
new protocol message, and idle time also covers "at the desk but not touching it".

## 2026-12-10 — The core exits when the app that started it dies (A + B)

The supervisor stops its core on a normal quit, but a killed app (force quit, `kill -9`, a crash) left the core
running with its models in memory. Now the supervisor passes its own pid as `HIKARI_PARENT_PID` (one line in
`core_supervisor.rs`, A's folder), and the core (`hikari_core/parent_watch.py`) checks every 2 s that the process
still exists. Once it's gone, the core stops itself the normal way, and exits hard if that takes over 10 s. A core
started by hand (`pnpm core`) gets no `HIKARI_PARENT_PID` and watches nothing. We poll the pid because the
alternatives don't work here: watching the parent changes nothing under `uv run` (uv is the parent, and it stays
alive), and a pipe on stdin would break `uv`.

## 2026-12-10 — Hikari.app carries its own core: python-build-standalone sidecar (B; M8)

A fresh Mac needs no repo checkout and no `uv`. `scripts/build_core_runtime.sh` (run by `pnpm build`) builds
`build/core-runtime/hikari-core/`, and Tauri copies it to `Hikari.app/Contents/Resources/hikari-core/` through
`bundle.resources` in `src-tauri/tauri.bundle.conf.json`. `core_supervisor.rs` already preferred that path.

- **python-build-standalone, installed by uv** (`uv python install --install-dir`), CPython 3.12.16. uv already
  manages these builds, so no second downloader or checksum list to keep.
- **No venv: packages go in the interpreter's own site-packages.** A venv hard-codes its build path in
  `pyvenv.cfg` and its scripts. A standalone CPython with its own site-packages works from any folder. Exact versions
  come from `uv export --frozen --extra speech --no-dev`, and the core itself is installed as a normal wheel.
- **Launcher `bin/hikari-core`** sets `PYTHONHOME`, `PYTHONNOUSERSITE`, `PYTHONDONTWRITEBYTECODE` and clears
  `PYTHONPATH`/`VIRTUAL_ENV`, then `exec`s `python3.12 -s -m hikari_core`. `exec` keeps the pid the supervisor
  SIGTERMs. Bytecode is compiled at build time with `--invalidation-mode unchecked-hash`. The bundler doesn't keep
  file times, so timestamp `.pyc`s would always look stale. Python must never write `__pycache__` into a signed
  `.app`, because that breaks its seal.
- **Trimmed:** stdlib tests, tkinter/Tcl/Tk, idlelib, headers, static libpython, torch/MLX headers and CMake files,
  onnxruntime's tools and datasets, `tests/` folders, and `bin/` scripts (their `#!` lines point at the build folder).
- **`pnpm dev` is unchanged.** The resources live in a separate config passed only by `pnpm build`, so dev builds
  don't need the 1.6 GB runtime and keep using `uv run` in the repo. `pnpm build:app-only` builds without it (the
  old behaviour). Re-runs are skipped while the lockfile, `pyproject.toml`, `hikari_core/` and the script are
  unchanged (~75 s from a warm uv cache when they're not).
- **First run downloads, nothing ships** (`core/hikari_core/first_run.py`). The speech engines already fell back
  to the Hub during warmup; now the log says so up front. When Ollama is the *main* provider and lacks the model,
  the core runs `POST /api/pull` alongside the speech warmup. It doesn't pull when Ollama is only the fallback
  behind a cloud provider: gigabytes for a fallback nobody asked for. Missing Ollama is told apart from Ollama not
  running (by its install paths). The state is in `GET /health` → `setup`, readable from the app's origins only
  (CORS), and the onboarding's "Her brain" step shows it with a "Get Ollama" link. A turn that fails because
  Ollama is unreachable or still pulling says why, instead of `connection refused`. This is HTTP, not the WebSocket
  protocol: the schema is unchanged.

- **espeak-ng's 160-byte data path.** libespeak-ng (Kokoro's Hindi front end) resolves symlinks in its data path,
  then ignores the path without a warning when it's 160 bytes or more. It falls back to the wheel's build path, and
  the first Hindi sentence kills the core. Inside an `.app` the path is 122 bytes from /Applications and more from
  anywhere deeper. Our test copy hit it at 163 bytes, and so did the build's temp folder, because /var resolves to
  /private/var. `engines/espeak_path.py` copies the data (19 MB, once per espeak build) to
  `~/Library/Caches/Hikari/` when the resolved path is over 140 bytes. A symlink was tried first: espeak resolves
  it. The build script now checks Hindi G2P in the built runtime.

Sizes (M2, this build): runtime **1.53 GB** on disk (28,595 files; torch 555 MB, MLX 241 MB, llvmlite 125 MB, transformers
120 MB, onnxruntime 78 MB, scipy 67 MB); Hikari.app **1.57 GB** (41 MB without the core); `.dmg` **519 MB**. `check:bundle` budgets the
core apart from the app: warns over 1.8 GB, fails over 2.5 GB, and fails on any model weights in the bundle.

Tested with the runtime copied out of the repo and started with an empty environment (`env -i`, no uv on PATH).
With an empty `HF_HOME` and an Ollama model not yet pulled, it downloaded 717 MB of speech models, pulled the model,
was ready in 74 s, and `console --say "hi"` got a spoken reply. With Ollama unreachable, `/health` said
`not_running` and the turn's error said to open Ollama or add a cloud key. The bundled copy inside the built `Hikari.app`, copied
out of the repo to a 163-byte-deep folder and started the same way, was ready in 12.5 s. It answered "hi" and a
Hindi sentence with speech, and wrote nothing into the bundle. The app itself, opened from that copy:
`core_supervisor` logged `started pid … (…/Hikari.app/Contents/Resources/hikari-core/bin/hikari-core …)`, port
8765 answered, the UI connected (`hello from ui`), models were ready in 12.7 s, and `console --say "hi"` got a
spoken reply. Quitting the app normally stopped the core (`core: stopping`, port freed). A SIGTERM to the app
doesn't stop it, because the supervisor stops the core on `RunEvent::Exit` only. That's the case for any build.

Not yet: Developer ID signing + notarisation. Signing will need `--deep`/per-file signing of the runtime's 246
Mach-O files, plus the hardened-runtime entitlements Python needs (`allow-unsigned-executable-memory` for
torch/numba JIT). Trimming torch further (it's only Kokoro's runtime) would cut a third of the size.

## 2026-12-10 — Agent tools, core side: open apps and timers behind the app's tiers (B)

The M7 demo ("Open VS Code and set a 25-min timer") now works end to end. The app already had the confirm dialog,
Activity log and panic hotkey; the core had no tools. `core/hikari_core/tools.py`:

- **Requests are recognised in the user's words, not left to the model.** English plus common Hinglish ("Chrome
  kholo", "25 minute ka timer"). A 4B local model calls tools unreliably, and here a made-up call is worse than a
  missed one. Phrasings that aren't requests ("don't open Safari", "did you open…", "I'm open to it") are skipped,
  and an app has to be installed to match. A cloud model's native tool calling can come later, behind the same
  tiers.
- **`open_app` is tier act.** The app's dialog asks first, and `open -a` runs only on `tool.confirm {approved}`. A
  refusal, the dialog's 60 s timeout or the panic hotkey (`callId: "*"`) ends it with `tool.result {ok: false}`.
- **`timer.set` / `timer.cancel` are tier read** (they only change her own state): they run at once and are logged.
  When a timer rings she says so in a turn of her own (`turn.start {reason: "text"}`), after any reply still being
  spoken. That turn's text is never checked for tool requests: in the live test it re-armed the timer forever until
  this was fixed.
- **Her reply is told what is true**, with a note on that message only: "already done" for a timer; "waiting for
  their OK, the dialog is only for Notes" for an app. Several calls get one numbered note, because the 4B model
  mentioned one call and forgot the other.

Live test (real app, real core, `qwen3.5:4b`): "open Notes and set a 20 second timer please" showed the app's
"Hikari wants to act: Open Notes" dialog. Notes opened only after Allow, and the timer rang once, 20 s later, with
a spoken line. Also fixed while testing: a dropped cue tag or emoji between two spaces left a double space in
captions.

Not yet: other tools (the Peekaboo / macos-mcp agent), proactive check-ins, and confirming by voice ("yes, open it").

## 2026-12-10 — The app starts the core itself (A + B)

Until now Hikari.app only connected to a core someone had started with `pnpm core`, so double-clicking it gave an
offline character. `src-tauri/src/core_supervisor.rs` (a B change in A's folder, for the integration) now:

- **Leaves a running core alone.** If `127.0.0.1:8765` already answers (a developer's `pnpm core`, the fake core) it
  starts nothing, and checks every 3 s so it can step in when that core goes away.
- **Finds the core:** a bundled `Resources/hikari-core/bin/hikari-core` (the M8 python-build-standalone sidecar, not
  built yet), else `uv run hikari-core` in the repo's `core/` (`HIKARI_CORE_DIR`, or found by walking up from the app
  binary; `uv` looked up in `~/.local/bin`, `~/.cargo/bin`, Homebrew). So today it works from a checkout, not on a
  fresh Mac.
- **Passes keys and choices at spawn,** as agreed on 2026-11-26: each Keychain key as `HIKARI_KEY_<PROVIDER>`, the
  Conversation provider/model from Settings as `HIKARI_LLM_PROVIDER` / `HIKARI_LLM_MODEL` ("local" = Ollama; "auto"
  = the core's default). A cloud provider with no saved key runs on the local model instead. Keys never cross the
  WebSocket, and Python never reads the Keychain.
- **Restarts it** when the LLM choice or the set of keys changes (`settings://changed`, or a key saved/removed in
  Settings), and after a crash with backoff (2, 5, 15, 30, then 60 s). Its output goes to
  `~/Library/Logs/com.hikari.companion/core.log`. Quitting the app stops the core it started. `HIKARI_NO_CORE=1`
  turns it off.

The core gained presets for the rest of the Settings catalogue (Gemini, Anthropic, DeepSeek, Mistral, through their
OpenAI-compatible endpoints), and a local model picked in Settings that isn't pulled falls back to an installed one
instead of failing every reply. `settings.update` over the WebSocket (DECISIONS 2026-11-26) is still not in the
protocol: a restart costs ~15 s of model loading, acceptable for a setting changed rarely.

## 2026-12-10 — Mood engine, and fixes from the first whole-app test (B)

The real Tauri app (`Hikari.app`, debug bundle) was run against the real core (Hima-ASR, `qwen3.5:4b`, Kokoro) on an
M2 and talked to through the protocol console, with screenshots of the stage. What it found:

- **She called the user "Hikari".** With Hiyori selected, "Hi Hikari! I'm …" made the 4B model take the app's name
  as the user's, and memory extraction then stored "The user's name is Hikari". The system prompt now says both
  names are hers and never the user's, and that she doesn't know the user's name until told. The extraction prompt
  says the same, and the core drops any fact that gives the user one of her names. Rerun: "Oh, Riya!", and memory
  stored "The user's name is Riya."
- **Replies without cue tags left her face blank,** and emoji reached captions and TTS. Emoji are stripped from the
  stream. When a reply carries no emotion, one is inferred from her sentence (or sympathy, when the user's message
  is unhappy and her sentence is neutral), at moderate intensity.
- **A reply right after a memory pass was ~4 s slower:** the pass evicts Ollama's single prompt cache and primes it
  again, and at 20 s of quiet that often collided with a normal pause. `memory_idle_s` is now 45 s.
- **`pnpm build` failed on main:** the Rust `tauri` crate is 2.13 but `@tauri-apps/api` was locked at 2.12.5, and
  `tauri build` refuses mismatched versions. `@tauri-apps/api` is now `^2.13.0` (lockfile only; A please check).
- **Mood (M3).** `mood.py` keeps valence × arousal per character, roughly Russell's circumplex:
  - Each emotion she shows pulls it towards that emotion (18% × intensity).
  - The user's words pull it a little; sad news pulls twice as hard. The word list covers English, romanised Hindi
    and Devanagari, handles simple negation ("khush nahi") and weighs unhappy words double.
  - It fades to her baseline (half-life 20 min), which is sleepier at night.
  - It reaches her as a mood note with the user's message, only when it has moved ≥ 0.25 from her baseline.
    Measuring from neutral instead noted "cheerful, quiet" on every message at 3 am.
  - It reaches the app as `valence`/`arousal` on `avatar.emotion`, plus a resting expression after each reply.
    The app holds an emotion 5 s, so the core refreshes the resting expression every 4.5 s while idle.
  - Resting faces come only from mood-like emotions (joy, fun, sorrow, angry, sleepy): a happy mood nearest to
    "teasing" rested as a frozen smirk. Nothing happy rests right after sad news.
  - No protocol change.
- **Seen in the app:** caption bubble, mouth moving with the words, blush and head tilt during a reply, a closed-eye
  smile resting face after happy news. Warm replies: first audio 1.3–1.7 s (Hinglish 1.5 s).
- **Not fixed: the 4B model's Hinglish is weak** ("Tere dimaag mein koi toh hai hi nahi aaj…"): muddled and too
  familiar. A bigger local model or a cloud provider (router failover) is the fix, not prompting.

## 2026-12-10 — LLM router with failover (B)

- **A chain, not a single provider:** `--llm-fallback` lists providers to fail over to, in order (presets, keys from
  `HIKARI_KEY_<NAME>`, a cloud fallback without a key is skipped with a warning). The default `auto` means local
  Ollama behind a cloud provider and nothing behind local Ollama. Falling back from local to the cloud would send a
  private conversation somewhere the user didn't choose, so that only happens when listed.
- **Before the first token** (refused connection, HTTP error, a garbled or cut stream, no first token in 8 s; ×4 for
  Ollama, which may be loading the model; never for the last provider left): the next provider gets the same request.
- **Mid-reply:** captions and TTS already have the text, so starting over isn't an option. Research 04 §2.4 suggested
  the instruction strategy: tested live with `qwen3.5:4b`, it ignored "continue exactly" and began a new sentence
  ("…with lots of I add a squeeze of lemon"). Ollama continues a trailing assistant message as the same turn, which
  was seamless in every run ("…with lots of sugar and milk."), so adapters that can (`continues_prefill`, Ollama) get
  the partial reply as a prefill. The others get the instruction, and a restated start is trimmed by matching the
  overlap (held until 24 characters or a sentence end).
- **Found on the way:** a stream cut off without `[DONE]` or a finish reason ended quietly, so she would have stopped
  mid-sentence with no error. The OpenAI-compatible adapter now raises unless the stream finished, and so does the
  Ollama adapter without its `done` line. `LLMError` carries the HTTP status and Retry-After for benching.
- **Benching:** 429 → Retry-After or 60 s; 401/403 → 10 min; else 20 s doubling to 5 min, reset on success. Every
  change is sent to UI clients as `provider.status` (`active`, `failover` with "Standing in for …", `benched` with the
  reason, `ok`), and the whole chain on `hello`, matching the Settings badges. No protocol change.
- **Only the provider answering is primed and warmed:** a local model in reserve would hold ~3 GB on an 8 GB Mac
  (the Light profile loads local models only when needed). Its first reply after a failover pays the load.
- **Measured** with a fake cloud provider on 127.0.0.1 and the real local Ollama on an M2: cut mid-reply → the local
  model went on with the same sentence ~0.8 s later; provider returning 503 → local first token after ~0.1–0.5 s.
- **Not yet:** the app choosing the chain (`settings.update`, needs a protocol change), latency-based ordering.

## 2026-12-10 — Bridge chat commands (B)

- **What:** the bridge answers `/help` (`/start`), `/status`, `/persona [id]` and `/voice on|off|mirror` itself
  (`core/hikari_core/bridges/commands.py`). These are Phase 2 of `docs/WHATSAPP-BOT-PLAN.md`. Any other `/…` text goes to
  her unchanged. **No protocol change.**
- **`/persona`** reads the packs from `characters/` (`HIKARI_CHARACTERS_DIR` overrides) and sends the same
  `character.select` the desktop app sends. The core has one active character, so this also switches the app's
  avatar's persona until the app selects again. It's acceptable because the owner is the only user.
- **`/status`** can't name the core's current character, because the protocol has no query for it. It reports the
  character the bridge itself last selected, or "whatever the desktop app picked".
- **`/voice`** is per chat and lives in the bridge's memory (resets on restart). The default is `--voice-replies`.
- **No `/model`:** the core picks its LLM provider at start-up, and the protocol has no message to switch it.
  Restarting the core from a chat would mean the bridge supervising the core process. That waits for the `launchd`
  phase (Phase 5).

## 2026-12-09 — Messaging bridge: WhatsApp (Cloud API) and Telegram (B)

- **What:** `hikari-bridge` (`core/hikari_core/bridges/`, `pnpm bridge`) lets the owner chat with her from a phone.
  It is a separate process and a plain protocol client of the core (`hello {role: "console"}`): text → `text.in`,
  a voice note → push-to-talk `audio.in.chunk`s + `turn.end`. The reply is the `tts.chunk.text` sentences (exactly what
  the core keeps in its history), with the `llm.token` text as a fallback if TTS produced nothing. For a voice note,
  her `tts.chunk` PCM also goes back as an OGG/Opus voice note (ffmpeg). **No protocol change.**
- **WhatsApp:** the official Business Cloud API only. The webhook (`127.0.0.1:8780/whatsapp/webhook`, exposed through
  a tunnel) answers Meta's `hub.verify_token` check. It rejects a POST without a valid `X-Hub-Signature-256` (HMAC
  of the raw body with the app secret) with 401. Messages for another phone number id, from numbers outside
  `HIKARI_WHATSAPP_ALLOW`, or already seen (Meta retries) are dropped after a 200, so Meta doesn't retry them.
  Unofficial WhatsApp Web libraries (Baileys, whatsapp-web.js) break
  WhatsApp's terms and risk a ban. They are documented as a possible opt-in, not shipped.
- **Telegram:** Bot API `getUpdates` long polling, so nothing is exposed. Only chat ids in `HIKARI_TELEGRAM_ALLOW`
  get an answer, and other chats' ids are logged so the owner can find their own.
- **Fail closed:** a platform with a token but an empty allowlist (or, for WhatsApp, no app secret or verify token)
  refuses to start. Secrets are read only from the environment or `core/.env` (git-ignored, never overriding the
  shell), never from flags. httpx's request logging is off because Telegram URLs contain the token, and Telegram
  errors are redacted.
- **History: shared, not per chat.** The core has one user and one history per character, and the bridge only
  allows the owner. So WhatsApp, Telegram and the desktop app are one conversation: she remembers across them, and
  no second history or store is needed. The cost: the core sends each turn to `ui` clients too, so an open desktop
  app also speaks phone replies aloud, and a phone turn interrupts a reply she is speaking at the desk (and the
  other way round; the phone then gets what she said up to there). Turns are serialised in the bridge (FIFO), so
  messages from both platforms never cut each other off. For separate, silent phone chats, run a second core
  (`--port 8766`) and set `HIKARI_CORE_URL`. Per-chat histories or a silent/"remote" client role would need a
  protocol change (`Hello.role`, a broadcast filter). Left for later, if the shared model turns out wrong in use.
- **One WebSocket per turn:** the bridge connects, says hello, runs one turn and closes. That needs no reconnect
  logic across core restarts, and costs about a millisecond on loopback.
- **Verification:** `tests/test_bridges.py` (28 tests) runs a real in-process core with mock engines on a loopback
  port; WhatsApp and Telegram are `httpx.MockTransport` fakes. It covers webhook verification, signature rejection
  (missing, forged, wrong secret), allowlist rejection on both platforms, text and voice-note round trips, retry
  dedup, ordering, core-down notice, token redaction and the ffmpeg codec (when ffmpeg is installed). **Not tested
  against the real Meta or Telegram services** (no accounts in the implementation session).

## 2026-12-08 — Acoustic A/V sync measurement (#28) (A)

- **What:** `pnpm -F desktop avsync --mic` runs the same calibrated 10-burst turn, but "heard" now comes from the microphone — or a loopback device, which is just another audio input. The probe opens a raw capture stream on the stage's own AudioContext with echo cancellation, noise suppression and AGC **off**: WebKit's canceller removes audio this WebView plays (see `src/audio/capture.ts` and the 2026-11-20 capture note), so leaving it on would erase the test signal.
- **Onsets and clock:** `src/dev/avSyncMicWorklet.ts` posts 512-sample chunks stamped with the AudioWorklet's `currentTime` (the processing clock, not the output-presentation clock). `src/lipsync/acoustic.ts` builds a ~5 ms RMS envelope, finds each burst's crossing at half the measured noise-to-peak height, and interpolates it. Detection is per expected burst, so a missed burst stays `null` instead of shifting every later one. `fitCtxClock` maps context seconds to `performance.now()` with a median offset (the spread is logged); the acoustic path never calls `getOutputTimestamp()`.
- **Mouth-open frame time stays honest:** a frame's mouth value is sampled for its displayed time (`audibleTime() + frameIntervalS`), the probe records the rAF timestamp, and `analyzeSync` adds one measured median frame interval (the next vsync). That is independent of the audio measurement. In mic mode the output timestamp is used only for the `reported` comparison number; the JSON puts the acoustic result at the top level and `acoustic.delayVsReportedMs` says how much later the mic heard each burst than WebAudio claimed.
- **Residual bias, stated rather than hidden:** WebAudio exposes no input timestamp. A mic-captured onset is stamped when its input block reaches the audio graph, so the measured offset reads slightly early (lips look earlier) relative to acoustic truth; the track's `latency` setting is logged as `acoustic.inputLatencyMs` when present but is not applied. For headphones use a loopback (`--mic-device=BlackHole`, matched by label); a Bluetooth headset's own mic forces macOS into HFP and changes the output path being measured, so keep the built-in input for a Bluetooth output where possible.
- **Verification:** `src/lipsync/acoustic.test.ts` covers envelope placement, onset detection (real latency, a missed burst, a loud room, silence), clock mapping and an acoustic-onsets → mouth-frames offset; typecheck, lint, tests and `vite build` pass. **Real-device runs were not done in the implementation session** (no Rust toolchain or synced model assets there), so no speaker/headphone numbers are recorded yet. Run `pnpm -F desktop avsync` and `pnpm -F desktop avsync --mic` once per output device (built-in speakers, wired, Bluetooth) and add the means here.

## 2026-12-10 — Long-term memory service, v1 (B)

- **Store:** one SQLite file per user (`~/Library/Application Support/Hikari/memory.sqlite3`, `--memory-db`,
  `--no-memory`) holding protocol MemoryItems namespaced by character id. Search follows research 04 §3.4 without the
  vector leg: FTS5 `unicode61` words (Indic vowel signs count as letters) plus FTS5 `trigram` for romanised Hinglish,
  fused with RRF (k=60, trigram weight 0.5), then × (1 + 0.3·importance) × recency (30-day half-life, refreshed on
  recall). Replaced facts are kept with `valid_to` and hidden. Timestamps are ms; seconds from the app are converted.
- **Recall goes with the user message,** like the language hint: the 6 best memories are appended to the request's
  last message only, never to the system prompt or the stored history, so the cached prefix from 2026-12-07 survives.
- **Extraction runs in quiet moments, not after each reply.** Ollama keeps a single prompt cache, so an extraction
  request right after a turn would evict the primed prefix for the next one, and each pass takes 2–10 s on an M2.
  The hub waits 20 s without a turn, extracts from the pending exchanges (at most the last 12 messages) for each
  character, then primes again. A new turn cancels the pass and keeps the exchanges for later.
- **Extraction prompt** (mem0's ADD/UPDATE/NOOP): the LLM gets the new exchanges and the related memories with ids
  and answers with JSON ops. `fact` is about the user and `self` is what she said about herself. Today's date is in
  the prompt so "tomorrow" is written as a date. The core skips an add that repeats a memory (trigram similarity
  ≥ 0.8, or every word already in one) and parses replies defensively (code fences, prose, bad elements).
- **Checked with the real `qwen3.5:4b`** on English, Hinglish and small-talk conversations: name, job, likes, a move
  (an update of "lives in Delhi"), and "my sister's wedding is tomorrow" became the real date. Small talk produced
  nothing. Earlier runs before the prompt and dedupe fixes missed the wedding and duplicated the move. The small model
  still varies from run to run.
- **Not yet:** embeddings (sqlite-vec + EmbeddingGemma, gated on HF), consolidation (summaries, decay, merging),
  Letta-style core blocks, episodes. Upsert and delete send nothing on success, as the app expects.

## 2026-12-08 — Hindi/English text normaliser before TTS (B)

- **Why:** probing Kokoro's two front ends (misaki for English and romanised Hinglish, espeak-ng for Devanagari)
  showed common Indian-conversation text read wrongly. "₹10,000" became "rupee ten, zero zero zero", the ₹ was
  dropped in "Mujhe ₹200 chahiye" and "₹500 दे दो", "9876543210" became "nine billion…", "5 km" was "five K M",
  "2.5 लाख" was "do . paanch" and "1/2 कप" was "ek slash do".
- **What:** `text/normalize.normalize_for_tts` runs on each chunk just before TTS. Captions, `tts.chunk.text` and
  history keep what she wrote. Devanagari chunks get Hindi readings, everything else English ones:
  - money after the amount ("500 rupees" / "500 रुपये");
  - phone numbers (10–13 digits) read digit by digit;
  - Indian grouping as lakh/crore ("1,50,000" → "1 lakh 50000");
  - clock times ("10 30 AM", "10 बजकर 30 मिनट");
  - common fractions ("half", "आधा"), units after a number ("kilometres", "किलोमीटर");
  - Hindi decimals ("ढाई", "डेढ़", "3 दशमलव 7 5"), and "#1" ("number 1", "नंबर 1").
- **Left alone:** plain integers, ordinals, percentages and "2.5 lakh" in Latin text, because both front ends already
  read them well (and numbers stay digits for them to read). Every rewrite was checked against the real front end.
- **Not done:** reading romanised Hindi words with Hindi pronunciation. misaki says "Mujhe" as an English word; that
  needs a Hinglish G2P or a Hindi-capable voice (Hima TTS, licence pending).

## 2026-12-08 — Short TTS chunks are cached; Kokoro stays on the CPU (B)

- **Cache:** `engines/tts_cache.CachedTTS` wraps the real TTS (Kokoro or `say`) and keeps the audio and phoneme timings
  of chunks up to 32 characters in a 256-entry LRU. Common opening reactions are synthesised at start-up. Kokoro and
  `say` give the same audio for the same text and voice, so a hit sounds identical. The prompt makes every reply open
  with a short reaction that the splitter sends on its own, so the chunk the user waits on is often one heard before.
  `--no-tts-cache` (or `HIKARI_TTS_CACHE=0`) turns it off.
- **Measured** (M2, all 5 bench cases × 8 runs, cache off then on): 40% of first chunks were hits. First-chunk TTS
  went from 557 to 363 ms on average (hits ~0 ms, misses ~0.59 s) and heard latency from 2.06 to 1.92 s on average.
  Medians stay noisy (~1.9 s either way) because LLM timing varies more than this saving. The most common first
  chunks were "Arre haan!", "अरे वाह!" and "नमस्ते!"; English openings vary more ("Oh, let's make something yummy!").
- **Kokoro on MPS rejected:** alone it is ~2× faster than the CPU (180–300 vs 380–540 ms for a first chunk), but in a
  real turn it competes with Ollama for the GPU, and sentence → first chunk went to 1.0–1.7 s (vs ~0.6 s on the
  CPU). Torch CPU thread count (2–8) made no real difference. `--tts-device cpu` stays the default.
- **Still open for 1.2 s:** the LLM (~0.5–0.8 s to first token, plus ~0.3–0.5 s to the first sentence) and
  first-chunk TTS on a cache miss (~0.6 s).

## 2026-12-07 — Cache-friendly history: append-only window + priming the next prefix (B)

- **Problem (2026-12-03):** the history window was `history[-24:]`, sliding by one exchange every turn once a
  conversation was long. The prompt right after the system prompt changed every time, so Ollama's prompt cache matched
  only the system prompt and re-read ~1,400 tokens of history on every reply.
- **Window:** `prompt.cache_window` keeps the window append-only from an anchor message (held by identity, so trims and
  barge-in edits don't move it). Past 2 × `history_turns` messages (12 exchanges) it jumps to the newest
  `history_turns` messages (6 exchanges), starting at a user message. Context now varies between 6 and 12 exchanges.
- **Priming:** a jump alone costs up to ~8 s of prompt work on an M2, worse than one slide. So after every turn (and
  after a barge-in rewrites history) the hub primes the LLM with exactly the next turn's system prompt + window, while
  her reply plays. Turns already wait for an in-flight prime (`PRIME_WAIT_S`), so a very fast follow-up is still
  correct, just not faster.
- **Measured** (M2, back to back, median of 6): LLM first token 3.1–3.3 s → 0.56–0.76 s; audible 4.1–4.3 s →
  1.8–2.2 s. Details in core/README.md. The 1.2 s target still needs TTS first-chunk time (~0.6–0.8 s) to come down
  and the remaining cache misses (a few turns at 3.5–5.2 s) to be found.
- **Not changed:** what is stored in history (spoken text without cue tags, user text without the language hint)
  differs a little from what the model saw, so the last exchange is always re-read (~100 tokens). Priming covers it.

## 2026-12-04 — Record and replay completed turns (B)

- A fixture is one complete turn's core WebSocket frames in JSONL, with PCM and phoneme timings intact. Capture
  with `scripts/record_turn.py` and replay with `hikari-core --replay-turn <file>`. Each trigger gets a new turn ID,
  with the recorded event timing and the core's normal cancellation path. Local captures can include conversation
  text and audio, so JSONL captures in `fixtures/turns/` are ignored by Git by default.

## 2026-12-03 — Honest latency benchmark, history trimmed to the context (B)

- **The benchmark no longer replays identical prompts** (Codex review of #67). Its unmeasured warm-up pass used to
  send the exact prompts the timed runs then reused, so the timed runs hit Ollama's prompt cache in a way a real
  conversation never does. Every call now adds one new exchange to a rolling history capped at 12 exchanges, as
  `Hub.start_turn` keeps it. So in a full conversation the oldest exchange falls out (Codex's second review of #67:
  only appending had kept all 12 exchanges as a fixed prefix).
- **Honest results with a full window** (M2 16 GB, median of 3 runs, persona plus 12 rolling exchanges, ~1,400
  tokens):
  - **3.3–4.0 s until the user hears her (Bluetooth). No case meets 1.2 s.**
  - Once the window slides, everything after the system prompt changes every turn. Ollama processes the whole history
    again: ~2.0–2.5 s, and 5.5–5.9 s on a full cache miss.
  - With a growing (not yet full) window, the old history stays a cacheable prefix, and that step took 0.28–0.48 s
    (1.5–2.3 s heard), still with ~5.8 s misses in about a third of calls.
  - The figures in the entry below (0.98–1.36 s heard) are optimistic: they came from replayed prompts.
  - **Design lead:** a history that only grows between summary checkpoints, instead of sliding every turn, would keep
    a stable prefix for the cache. This is for the Ollama prompt-cache investigation.
- **The context is configurable, and history is trimmed to fit** (Codex review of #67).
  - `--llm-num-ctx` / `HIKARI_LLM_NUM_CTX` sets the context, default 8192.
  - Before each request, the turn drops the oldest history until the estimated prompt fits `num_ctx − max_tokens`.
    The system prompt and the current message are always kept.
  - It drops two messages only for a verified user→assistant pair. A user message whose turn failed or was
    interrupted has no stored reply, so it goes alone, and no kept reply loses its question (Codex review).
  - The token estimate needs no tokenizer and runs high (~3.5 Latin characters per token, ~1.2 characters per token
    for Devanagari and other scripts).
  - Without this, Ollama would truncate an oversized prompt itself, keeping its start and end, without any error.

## 2026-12-03 — Always-listening turns in the core; Ollama prompt-cache misses found (B)

- **Always-listening (`pushToTalk: false`) now produces turns.** It follows research 03 §2: Silero VAD, then Smart
  Turn v3.2 after 200 ms of silence (above 0.5 = the user is done), and a forced end after 1.5 s of silence.
  - Both are small ONNX models, run with onnxruntime and our own code:
    - `onnx-community/silero-vad`, MIT, 2.2 MB;
    - `pipecat-ai/smart-turn-v3` → `smart-turn-v3.2-cpu.onnx`, BSD-2, 8.7 MB.
  - Both are pinned and downloaded by `fetch_models.py`. The `silero-vad` PyPI package wasn't used, because it
    requires torch even in ONNX mode.
  - Smart Turn takes ~50 ms per check on this M2, not the ~12 ms its blog quotes, so detection runs off the event
    loop.
  - With mock engines or without the models, a loudness VAD with a 700 ms silence endpoint stands in.
- **Her own voice through the mic:** the core estimates when her queued audio stops playing (from `tts.chunk`
  `durationMs`, reset on barge-in or a new turn). Speech that started while she was playing becomes a turn only if
  the app sent `barge_in` during it. In open-mic mode the app's local VAD does that when the user really talks over
  her (DECISIONS M1, A). Otherwise the speech is dropped as echo and logged.
- **Pauses mid-sentence:** if speech resumes while she is still thinking (no audio yet), the early reply is cancelled
  without being written to history. Its audio is kept and joined to the rest of the sentence.
  - Seen with the Hinglish clip: Smart Turn ended the turn after "यार,". The joined audio was then transcribed in
    full: "यार कल मेरी meeting है मुझे reminder चाहिए".
- **`state listening`** is sent when speech starts (not for speech treated as echo). `turn.start {reason: "vad"}`
  starts the turn, and its latency marks include the silence the core waited for.
- **Hima-ASR fix:** on an English transcript of a VAD-cut clip, Hima wrote "Hikari" in Tamil letters
  ("hi சொல்லi"). Forcing `<english native>` gave the same output, so words in non-Latin scripts are now dropped from
  English-tagged transcripts.
- **Verified:**
  - 69 tests, including the detector state machine, open-mic turns through the hub, the echo guard both ways,
    joining a cut-off turn, resampling, and the fetch-script pins.
  - Real core with Silero + Smart Turn, fed open-mic WAVs at real-time pace: English, Hindi and Hinglish. The turn
    ended 85–106 ms after the clip's end, and the transcripts were correct.
  - **Not verified:** a real voice in the app's open-mic mode (`VITE_MIC_MODE=open pnpm dev`).
  - **Smart Turn preprocessing corrected** (Codex review). Audio under 8 s was padded at the end, while Smart Turn's
    reference pads at the start, so the latest audio ends the window. With that, almost every cut point of the `say`
    clips scored as finished (0.6–0.98).
  - With the reference padding, complete English and Hindi clips score 0.91–0.99, and most mid-sentence cuts score
    0.01–0.41.
  - The complete Hinglish clip scores 0.11, so it waits for the 1.5 s forced end. These are synthetic voices; real
    speech decides.
  - **Hinglish turn-taking fix (#74, #88):** a weak Smart Turn score (0.05–0.5) now ends the turn after 500 ms of
    silence instead of 1.5 s, but only when STT heard Hinglish in the user's previous turn. Score alone can't be used:
    unfinished speech in any language also scores 0.01–0.41. The character's `defaultLanguage` is not used either
    (every pack sets it to `hinglish`; it is the reply language, not what the user speaks), and there is no extra STT
    pass per pause. Measured with `scripts/bench_turn_end.py` on macOS `say` clips (Samantha/Lekha/Rishi), turn-end
    delay in ms, main → this change: English complete 224 → 224, cut-off 1504 → 1504; Hindi complete 224 → 224,
    cut-off 1504 → 1504; Hinglish complete "Yaar kal meri meeting hai…" 1504 → 512, "Aaj ka plan kya hai?" 224 → 224;
    Hinglish cut-off "…mujhe" 1504 → 1504, "Aaj ka plan" 224 → 224 (Smart Turn already calls that one complete; not
    changed here). Synthetic voices; real recordings still welcome.
- **Found: Ollama's prompt cache misses often with `qwen3.5:4b`.** A production-sized prompt (persona plus 12
  exchanges, ~1,450 tokens) takes 75–210 ms to process on a cache hit, and **2.5–5.6 s on a miss**.
  - Misses happened in about half the turns, even for an identical prompt. With an 880-token prompt (no history),
    every turn after warmup hit.
  - So the latency figures in the 2026-12-02 entry are cache-hit figures. A miss adds 2–5 s to the first token.
  - Likely factors, unconfirmed:
    - qwen3.5's hybrid architecture, where some layers carry a running state the MLX runner may not always reuse;
    - Ollama 0.40.19's cache management;
    - memory pressure on a 16 GB Mac.
  - This needs its own investigation: a smaller prompt or history, another local model, or an Ollama setting.

## 2026-12-02 — M1 latency: ~1.0–1.4 s in core (optimistic, see 2026-12-03), Hima-ASR is the default STT (B)

- **Benchmark:** `scripts/bench_pipeline.py` runs the real turn pipeline in-process with the same engines and flags as
  `hikari-core`. It times each stage: STT, LLM first token, first sentence, first chunk, and **in core**, which is
  the first chunk plus its leading silence. It also reports **audible**: in core plus the app's output latency
  (`--output-latency-ms`).
  - The default output latency is 160 ms, measured with Bluetooth on an M2 (PLAN, avsync). Codex's review pointed
    out that comparing the in-core time alone with the 1.2 s target gave a misleading pass.
  - Voice clips come from macOS `say`, so it works on any Mac.
- **Results:** M2 16 GB, median of 3 runs.
  - Prompts are production-sized: persona hiyori plus 12 earlier exchanges. Codex's review pointed out that an
    empty prompt understated the LLM's time; the benchmark now uses `--character` and `--history`.
  - voice push-to-talk turns: **4.5–6.5 s → 0.99–1.20 s in core**;
  - text turns: **3.5–4.5 s → 0.82–1.10 s in core**.
  - Ollama's prompt cache keeps the long prefix cheap: the first token arrives 0.1–0.35 s after the end of input.
  - Other runs the same day measured 1.0–1.4 s in core. The Mac was also running other apps, so runs vary by a few
    hundred ms.
  - **With the 160 ms Bluetooth output latency, it's 0.98–1.36 s until the user hears her. Two of five cases meet
    1.2 s, so the target is not met end to end yet.** Always-listening will also add the VAD and turn-detection
    wait.
- **STT handles long utterances:** utterances over 30 s are split at the quietest point near each 30 s boundary
  (`audio.split_windows`), transcribed piece by piece, and joined. The core keeps up to 60 s of push-to-talk audio.
  The first version of the one-pass Whisper path, and of Hima, kept only the last 30 s (Codex review).
- **Hima-ASR is the default STT (`--stt hima`), approved by the user on 2026-12-02.**
  - Speed: 0.15–0.19 s per utterance, against 1.4 s for Whisper.
  - Hindi is exact on the test clip. Hinglish is better than Whisper: English words stay in Latin letters
    ("मुझे reminder चाहिए"), where Whisper wrote "मुझी रिमाइंदर".
  - English is good, except it misreads the name ("Hikari" → "harikari"). Output is lowercase with no punctuation.
  - The engine encodes once and lets the model write its own language tag. When that tag is Hindi, it re-runs only
    the decoder in Hindi "mixed" style.
  - **Model code is vendored, not downloaded at runtime.** The model repo's `hima_mlx.py` (revision `d29cb7b`,
    Apache-2.0) was read line by line. A trimmed copy lives in `core/hikari_core/engines/vendor/`, with its LICENSE
    and NOTICE. It drops `convert()` (torch) and the decision head, which `exec`s another file from the model folder.
  - Weights are pinned to that revision, and the core downloads only the 8 files the loader reads.
  - New dependency: `mlx-lm`, for its Gemma 3 decoder.
  - The text decoder is a Gemma Model Derivative, so the **Gemma Terms of Use and Prohibited Use Policy must be
    passed on to users** in the app's About/EULA before release (docs/LICENSES.md, M8).
  - 4-bit and 8-bit gave the same text at the same speed, so 4-bit (379 MB) is the default.
  - `--stt whisper` keeps Whisper for languages Hima doesn't cover. Whisper is also the fallback when `mlx-lm` is
    missing.
- **The opener rule follows the reply's language.** With English-only examples, Hindi replies started in English
  ("oh, good morning!"). The rule now gives examples in English, Hindi and Hinglish.
- **What changed earlier on this branch, and what each change saved:**
  1. **Whisper: one encoder pass instead of two (−1.3 s).** `mlx_whisper.transcribe()` encodes the 30 s window
     once to detect the language and again to decode. The core now calls `decoding.decode` once, with language
     detection inside that pass. The text is identical on the test clips: 2.7 s → 1.4 s.
  2. **Kokoro's leading silence is trimmed (−0.3 s audible).** Each chunk starts with ~0.3 s of silence and ends with
     more. `trim_silence` keeps 30 ms in front and 120 ms behind, and shifts the phoneme timings to match. This also
     tightens the gaps between sentences.
  3. **The first chunk is shorter (−0.1–0.3 s).** The first chunk of a reply may end at a comma after 10 characters,
     or at a word break after 48. The prompt asks for a short opening reaction ("Oh, nice!").
  4. **Ollama's prompt cache is primed (first turn).** At warmup and on every `character.select`, the core processes
     the system prompt once, with a single output token. The first reply after start-up or a character switch no
     longer pays ~1–3 s for the prompt.
  5. **Ollama context set to `num_ctx` 8192.** Ollama's default for `qwen3.5:4b` is 64k, which costs memory for
     nothing.
- **Tried and rejected:**
  - **Short-context Whisper:** encoding only the real audio length, like whisper.cpp's `audio_ctx`, took ~0.25 s
    instead of 1.4 s. Large-v3-turbo then loops on repeats and misreads names ("Hickory").
  - **fp16 Whisper:** only ~0.1 s faster, for 1.6 GB.
  - **Kokoro on MPS:** much slower, because it competes with Ollama for the GPU.
  - **`qwen3.5:4b-q4_K_M`:** the research's tag. Ollama runs it with llama.cpp, which reprocessed the prompt on every
    turn (1.7–2.2 s) at about the same 18 tok/s. The default `qwen3.5:4b` (nvfp4, MLX runner) stays.
  - **Fewer CPU threads for Kokoro:** no measurable change.
- **What's left:**
  - **The local LLM, ~18 tok/s on an M2,** is now the largest stage. The first sentence takes ~0.3 s after the first
    token. A cloud provider (`--llm-provider groq`, already supported) wasn't measured because it needs the user's
    API key.
  - **Romanised Hinglish replies** go through Kokoro's English front end, so the Hindi words sound anglicised. This
    is a quality issue, not latency.
  - **VAD and smart-turn** for always-listening mode.

## 2026-12-01 — Core M0 (B): first real turn, model picks, no schema change

- **Stack as planned:** Python 3.12 + uv + FastAPI/uvicorn in `core/`. Pydantic models are generated from
  `protocol.schema.json` by `scripts/gen_protocol.py` (datamodel-code-generator). A test fails if the models are
  out of date. `uv run hikari-core` serves `ws://127.0.0.1:8765/ws` and replaces the fake core.
  `--engines mock` is the PLAN's "mock server": the same pipeline with fake models, used by tests and CI.
- **Model picks for M0.** These are the licensed, reproducible versions of the research picks. The user asked for
  "whatever is best", given that custom voices are trained on Kaggle GPUs.
  - **STT: mlx-whisper + `whisper-large-v3-turbo-q4`.** This is the research fallback. Hima-ASR becomes the primary
    STT in M1.
    - The `-4bit` repo named in research 03 ships `model.safetensors`, which mlx-whisper 0.4 can't load.
      `-q4` (`weights.npz`, 0.46 GB) is the same model.
  - **LLM: Ollama `qwen3.5:4b`** (the Lite pick) through our own httpx adapter.
    - It uses native `/api/chat` with `think: false`.
    - The same module has an OpenAI-compatible adapter for Groq, Cerebras, OpenRouter, OpenAI and local servers.
      Keys come from `HIKARI_KEY_<PROVIDER>`, as proposed in the M4 entry.
  - **TTS: Kokoro-82M** (Apache-2.0; English via misaki, Hindi via espeak-ng).
    - **Not Hima TTS,** which still has no licence.
    - Kokoro predicts a duration for every phoneme. The core turns these into exact `phonemes` timings
      (`phonemeSource: "tts"`), and maps misaki's single-letter diphthongs to the IPA that `phonemeMap.ts` reads.
      Lip sync therefore needs no aligner for this engine.
    - macOS `say` is the zero-download fallback; with it, the lips follow loudness.
  - **Custom voices:** TTS is an engine interface (`core/hikari_core/engines/`). Checkpoints trained off-device, such
    as Kaggle fine-tunes or Hima adapters, will load by path as another engine, with a manifest in `voices/` (M6).
    Engines without timings will use the M1 aligner.
- **Gestures and expressions come from cue tags written by the LLM.**
  - Syntax: `[emotion]`, `[emotion:0.7]` or `<gesture>`. The prompt lists only protocol enums.
  - A streaming parser removes the tags from the spoken text and from `llm.token`. It also removes `<think>` blocks
    and `*stage directions*`, and maps common synonyms ("smile" → joy, "blush" → shy).
  - Each cue is sent as `avatar.emotion {seq}` or `avatar.gesture {seq, atMs}`, placed by its character offset inside
    the sentence, before that sentence's `tts.chunk`.
  - This is the simple M0 version of B's M3 emotion engine.
- **Turn behaviour (A, please review):**
  - Each finished sentence goes to TTS while the LLM keeps streaming. The first chunk may also end at a comma, so it
    starts sooner.
  - A new turn, a push-to-talk press during a reply, or `barge_in` cancels the running turn. The core first sends
    `tts.end {reason: "barge_in"}` for the old turnId, so the app never mixes turns.
  - History keeps only what was heard, worked out from `playedUntilSeq`/`playedMsInSeq`.
  - The core sends `state` `thinking` → `speaking` → `idle`.
  - Replies go to every `ui` client and to the client that started the turn.
  - A small per-request reminder ("reply in Hindi, in Devanagari") keeps the 4B model in the user's language. It is
    not stored in the history.
- **Not yet:**
  - Always-listening audio is ignored until Silero VAD (M1).
  - `memory.query` returns an empty `memory.results`, and upsert/delete return `error memory.*_failed` (M5).
  - Voice Lab returns `error voice_lab.not_implemented` (M6).
  - `settings.update` still needs the protocol change proposed on 2026-11-26.
- **Measured** (M2 16 GB, warm models):
  - Whisper takes 2.3–2.8 s for a 2 s utterance, because it always encodes a 30 s window. fp16 turbo saves about
    0.5 s.
  - Ollama's first token takes 0.6–2.2 s, and a Kokoro sentence 0.3–1.5 s on CPU while the LLM runs. MPS is faster
    in isolation, but competes with Ollama for the GPU.
  - **First audio arrives after ≈ 4–6 s for voice and 3.5–4.5 s for text,** far above the 1.2 s target. This is the
    focus of M1 (Hima-ASR or streaming STT, smart-turn, `bench_pipeline.py`, cloud LLM for Standard).
- **Verified:**
  - 43 pytest tests. These include every emitted frame checked against the schema with jsonschema, and the real
    protocol console (`--say` and `--wav`) against the mock core.
  - The console against the real engines: English, Hinglish and Hindi text turns, and a voice turn from a `say`
    WAV. Whisper heard "Hi Hikari! How are you today?" correctly.
  - The app: `pnpm dev` connected (`hello`, `character.select` for Hiyori). The bundled Hikari.app then showed a
    core reply with captions sentence by sentence, mouth movement and an emotion change.
  - **Not verified:** a real ⌥Space push-to-talk turn spoken into the mic (needs a person), and how the audio
    sounds.

## 2026-11-29 — App icon redrawn for macOS 26 (A)

- **Why:** System Settings (Privacy & Security lists), Finder and the Dock on macOS 26 showed Hikari's icon shrunk onto a grey rounded plate. Tahoe does that to any legacy `.icns` that isn't an opaque squircle on Apple's grid; the glass tile was ~99 % opaque (alpha 253) and its corners were rounder than the system shape.
- **How:** `assets/brand/hikari-app-icon-macos-1024.png` is the same art, scaled 3 % and masked to Apple's 824 px squircle (superellipse, n = 5) on a fully opaque backing; every file in `src-tauri/icons/` is regenerated from it (`dev/make-app-icon.py`, then `tauri icon`). `hikari-app-icon-1024.png` stays the README/website artwork.
- **Checked** in System Settings → Privacy & Security → Microphone after rebuilding the bundle: the icon now fills its slot like the other apps' icons. A Liquid Glass `.icon` (Icon Composer, needs Xcode 26's `actool`) would be the native next step; Xcode isn't installed here.

## 2026-11-28 — Audit pass (A): pack replace, Hikari flower mark, 60 fps A/V sync

- **Re-importing over an existing pack is now safe.** `import_into` used to delete the old pack folder and then move the new one in, so a failed move lost the character. `replace_dir` sets the old folder aside first and puts it back if the move fails (unit test). The backup name (`<id>.old-<ms>`) isn't a valid pack id, so it never shows in the Studio.
- **Zip size limit checked, not changed.** It sums each entry's *declared* size, which looked forgeable, but the `zip` crate refuses to read past the declared size ("File is larger than its declared uncompressed size"), so the sum does bound what's written. A test with a forged header (`unzip_rejects_entries_larger_than_declared`) keeps that true across crate upgrades.
- **One Hikari mark everywhere.** `src/ui/HikariFlower.tsx` traces the app icon's flower (five notched petals, star-shaped centre; no tile, glass or dot) and fills with `currentColor`. It replaces the sparkle icons (onboarding "On your desktop" and Brain rows, Voice Lab training) and the old blob sakura in the welcome window. The menu-bar template icon is now rendered from the same vector (`dev/make-tray-icon.sh`) instead of being cut out of the old logo's pixels; `assets/brand/tray.swift` is no longer used for it.
- **A/V sync at 60 fps:** `pnpm -F desktop avsync` passes at +16.3 ms (offsets 15.3–16.7 ms, jitter 0.3 ms, no missed frames; Bluetooth output, reported latency 160 ms, Low Power Mode off). 120 Hz can't be measured on this Mac's 60 Hz display.
- **New WOCS issues from the audit:** #23 chat transcript tests, #24 tuner phrase tests, #25 "Show Welcome…" in the tray, #26 per-frame allocations in the stage loop, #27 mobile Lighthouse pass on the website, #28 acoustic A/V sync measurement.

## 2026-11-26 — M8 (A): onboarding, perf pass, release bundle check

- **Onboarding** (`src/onboarding/`, window `onboarding`): Welcome → pick a character (built-in packs; writes the active character and tells the stage, like the Studio's "Use Character") → Permissions → Brain status (`useCoreStatus`; offline is explained as fine) → ⌥Space tutorial (lights up on the real global hotkey `hotkey://ptt`) → Done. Shown automatically at launch until finished (`onboarding.json {doneVersion}` in the app config dir; bump `VERSION` in `onboarding.rs` to show it again to everyone). The position is kept in localStorage so a relaunch (for Screen Recording) resumes where the user was. **Reopen it:** Rust `onboarding::open(app)` or the command `onboarding_open` (restarts at step 1) — for Settings / the tray (not wired by me).
- **Runtime TCC detection** (`src-tauri/src/permissions.rs`, no new crates: `objc2`/`block2` pinned to the versions already in the lock, the rest is `extern "C"`): Microphone = `AVCaptureDevice authorizationStatusForMediaType:` (requested with `requestAccessForMediaType:`), Accessibility = `AXIsProcessTrusted` (prompt via `AXIsProcessTrustedWithOptions`), Screen Recording = `CGPreflightScreenCaptureAccess` (`CGRequestScreenCaptureAccess`). AX and screen capture only answer yes/no, so `permissions.json` remembers whether Hikari has asked: no + never asked = *not determined*, no + asked = *denied*. A button either shows the system prompt (first time) or opens the right System Settings pane (`x-apple.systempreferences:…?Privacy_Microphone|Privacy_Accessibility|Privacy_ScreenCapture`, fixed URLs only). The window polls once a second while the step is open and on focus, so a toggle in System Settings flips the status live; Screen Recording usually needs a relaunch, so it offers "Reopen Hikari" (`relaunch_app`). Accessibility and Screen Recording are labelled optional, "for Mac control" (M7). Status changes are logged (`permissions: microphone=… accessibility=… screen_recording=…`).
  - **Verified in the release app:** first launch showed the welcome window; the log read `microphone=Granted accessibility=NotDetermined screen_recording=Granted` on this Mac. Not verified: the live flip after a real grant (I won't change security settings), the AX prompt, and how macOS treats these grants across rebuilds (see signing below).
- **Release bundle check** (`pnpm -F desktop check:bundle [app|dmg] [--launch]`, `docs/RELEASE-CHECK.md`): Info.plist keys, size, signature, secrets, Cubism Core licence (only `live2dcubismcore.min.js`), every pack embedded; `--launch` runs the app (from the dmg) and checks the stage window's alpha and click-through. Tauri compiles `dist/` into the executable, so embedded asset paths are read from the binary. **Result on the 0.1.0 dmg (37.5 MB; app 40.4 MB):** 31 passed, 3 warnings, 0 failed; stage 420×640 at the floating level, corners alpha 0, 81 % clear, 17 % opaque (Reze), a click at a clear point reaches the window below.
  - **Finding (not changed, needs a decision):** without `bundle.macOS.signingIdentity` Tauri leaves only the linker's ad-hoc signature: the bundle isn't sealed, Info.plist isn't bound and `Entitlements.plist` (audio-input) isn't applied. Gatekeeper will call a downloaded copy damaged. Set `signingIdentity` to a Developer ID and notarise before sharing the dmg; `"-"` (ad hoc) at least seals it for local testing.
- **Perf pass** (release build of HEAD + this change, M2, built-in display, Low Power Mode off; `dev/measure-idle.sh 30` = app + its WebKit processes in % of one core; GPU = IOAccelerator "Device Utilization %", system-wide, baseline 0.5 % with Hikari quit; active = a `VITE_FORCE_TIER=active` build):

  | Character | Idle 30 fps CPU / GPU | Active 60 fps CPU / GPU |
  |---|---|---|
  | Reze (Iki) | 17.9 % / 11.1 % | 39.9 % / 13.7 % |
  | Hiyori (Live2D) | 28.1 % / 12.5 % | 38.4 % / 13.6 % |

  The stage code belongs to the M3 owner, so these are **recommendations, not changes**:
  1. **Live2D: try `antialias: false`** (`src/avatar/live2d/Live2DAvatar.ts`, HEAD line 83, `antialias: true`). MSAA on an 840×1280 drawing buffer is resolved every frame; Live2D art has textured edges, and Iki (no MSAA) idles 10 points cheaper. Expect 2–5 points idle; check edges in the Studio.
  2. **Idle resolution 1.5×** instead of 2× for Live2D (`Live2DAvatar.ts` HEAD line 82, `resolution: Math.min(2, devicePixelRatio)`), switched with the tier: 44 % fewer pixels to draw and composite. Expect a few points of WebKit compositing; needs an eye test (the user rejected visibly worse idle before).
  3. **Pause on occlusion/screen lock** (`src-tauri/src/stage.rs`): emit `stage://visible false` on `NSWindowDidChangeOcclusionStateNotification` / `com.apple.screenIsLocked`. Saves the whole render cost (17–28 %) while the screen is locked or the display sleeps, if WebKit isn't already throttling rAF there (measure first).
  4. **One readback per hit test** (HEAD `Live2DAvatar.ts:318`, `IkiAvatar.ts:301`): read a 7×7 block once instead of up to five 1-px `readPixels` (five GPU syncs) on every cursor event over the window. Only matters while hovering.
  5. **Per-frame allocations in `StageRuntime.loop`** (`src/stage/runtime.ts`): `scheduled.find` with a new closure, `visemesToLive2D(vis)` built twice, `LipSyncEngine.sample` spreading a new object every frame even when silent. Under 1 point; worth it only together with the above.
  6. `src/stage/frameScheduler.ts` itself is cheap (no allocations). The remaining floor is WebKit (~9 % with zero frames, see 2026-11-20); the < 3 % target still needs a different renderer.
- The check and the measurements used a clean export of HEAD + these files: the shared checkout didn't build at the time (M3 work in progress failed `tsc`).

## 2026-11-26 — M5/M6 (A): Memories window and Voice Lab

- **No schema change.** Both windows work within protocol 0.2.0; what B needs is listed below. B please review.
- **Memories** (`src/memory/`). Search is debounced (250 ms) into `memory.query {q, kind, namespace, limit: 40, offset}`; paging by offset as the list end scrolls into view. Namespace is the active character (same localStorage key as Chat) or "All characters" (no namespace). Edits send the whole item as `memory.upsert` (new `text`, `updatedAt` in the item's own time unit); deletes (single or multi-select, behind a confirmation sheet) send `memory.delete {ids}`. Both show at once and are rolled back on failure.
  - **Correlation without ids.** The panel bridge doesn't forward envelope ids, so `memory.results` are matched to queries **in the order they were sent**. A reply to a query sent after an edit settles that edit. A reply for an older filter is dropped. **B: answer `memory.query` in order, one `memory.results` per query.**
  - **Failures.** **B: on a failed request send `error {code: "memory.query_failed" | "memory.upsert_failed" | "memory.delete_failed", message}`** (underscore instead of the dot is accepted). The UI rolls back the oldest pending op of that kind. Errors don't name the item, so setting `replyTo` and forwarding it through the bridge would make this exact (later protocol change).
  - **Timestamps** may be seconds or ms (below 1e12 is read as seconds). `total` in `memory.results` is optional but wanted (the header shows it; paging falls back to "the page was full").
  - Offline (core not connected) shows an explanation and nothing else. Sample data exists only in the DEV browser preview (`devCore.ts`, a stand-in core; `#/memory?core=manual` to drive it by hand, `?core=offline` for the offline state; `hikariMemory.failNext = true` to see a rollback).
- **Voice Lab** (`src/voicelab/`). Ops on `voice_lab.event {op, voiceId, data}`, proposed by A (full table in `ops.ts`):
  - UI → core: `voices.list`, `voice.create {name, language}` (UI picks the voiceId), `voice.delete`, `consent.check`, `consent.record`, `script.get {language}`, `clip.saved`, `train.start`, `train.cancel`, `eval.get {rerun?}`, `ab.next`, `ab.result`.
  - Core → UI: `voices.list {voices}`, `voice.updated {voice}`, `voice.deleted`, `consent.check {ok, owner?, speakerName?, consentId?, at?, reason?}`, `script.get {lines: [{id, text, language}], recorded?: lineId[]}`, `clip.ack {lineId, take, ok, reason?, clips?}`, `train.progress {stage: queued|preparing|training|evaluating|done|failed|cancelled, progress 0..1, step?, totalSteps?, etaSec?, loss?, message?}`, `eval.report {metrics: {speakerSimilarity, utmos, cer, ttfaMs, rtf} or [{key, value, target?, better?, label?, unit?}], samples?: [{id, label, text?, audio}], summary?, at?}`, `ab.pair {pairId, text?, samples: [{id, system, audio}, {id, system, audio}]}`, `error {message, about?}`.
  - A voice: `{id, name, owner: self|other, speakerName?, language?, status: consent|recording|training|ready|failed, consentOk, clips, minClips (default 20), targetClips, minutes?, progress?}`.
- **Consent comes first, and only the core can grant it.** A state machine (`consent.ts`): own voice → owner → attestations; someone else's → owner → speaker (name, relationship) → a recorded consent statement read aloud by the speaker (at least 5 s, audible; the text names them and the date) → five attestations (present and agreeing, 18+ or guardian, no impersonation or deception, stays on this Mac, delete on withdrawal). Submitting sends `consent.record {owner, speakerName, relationship, attestations: [{key, text, agreed}], statement: {text, encoding: "wav", sampleRate, durationMs, audio}, agreedAt, version: 1}`. Record and Train unlock only when the core answers `consent.check {ok: true}`; reopening a voice asks `consent.check` again, and `ok: false` for a voice the UI thought granted resets the flow. Renaming the speaker discards their statement. **B: store the record and statement audio with the voice, refuse `clip.saved` and `train.start` without one, and delete everything on `voice.delete` (that's how consent is withdrawn).** Research 03 §4: "Get the speaker's consent and keep licence records for any voice."
- **Clips.** `clip.saved {lineId, text, language, take, encoding: "wav", sampleRate: 24000, channels: 1, bitsPerSample: 16, durationMs, peak, rms, audio}` (base64 WAV in the JSON frame, like `tts.chunk.pcm`). Recorded raw: Voice Lab opens its own mic with echo cancellation, noise suppression and auto gain **off** (they smear training data), separate from the stage's 16 kHz voice input. Leading/trailing silence is trimmed (250 ms kept). Takes the UI can tell are bad (under 0.8 s, quieter than −45 dBFS RMS, clipped, over 30 s) aren't sent. A 30 s take is ~1.9 MB of base64: **B: keep the WebSocket max message size at least 4 MB** (uvicorn's default 16 MiB is fine; `websockets`' own default of 1 MiB is not). Acks for an older take of a line are ignored.
- **Blind A/B.** The core sends two samples labelled by system (e.g. `base`, `adapter`); the UI decides which plays as A with a per-session secret seed mixed with the pair id (stable across re-renders, ~50/50 — unit-tested), requires both to be played to the end, reveals the systems only after the choice, and sends `ab.result {pairId, choice: A|B|same, preferred, other, shown: {A, B}, listened, decisionMs, tally}`. The tally includes an exact two-sided binomial p-value and the A-position share (position bias check). **B: don't pre-shuffle or hint the system in `id`.**
- **Verified in the browser preview** (stand-in cores, synthetic mic via `#/voicelab?fakemic`), light and dark: Memories search (one query for four keystrokes), inline edit (`memory.upsert` sent), simulated failure rolled back with a toast, two-item delete with the sheet (`memory.delete {ids}`), infinite load (offset 40), All characters + About Her filters, hand-injected results (bad items dropped, second timestamps), offline states for both windows. Voice Lab: someone-else consent end to end (short statement refused, 7 s accepted, all five boxes, granted on the core's reply), recording with Space (a 0.4 s take refused locally and not sent), six clips → training progress → ready → report, A/B with reveal and the `ab.result` payload. **Not verified:** a real microphone (mic permission prompt, levels, WebKit in the Tauri app), anything against B's core.
- **Found while testing:** React's dev double effects sent the first memory query twice, so a single reply was taken as the answer to the stale one. The window no longer re-asks the same filter.

## 2026-11-26 — M3 (A): four animation layers, realism pass, Hindi visemes, animation tuner

- **One layer model for every renderer** (`src/avatar/layers/`). `LayerAnimator` is pure (no DOM) and turns state, emotion cues, cursor look and "a gesture is playing" into one frame of abstract numbers each frame. Renderers map that frame onto their own parameters (`mapping.ts`: Cubism params for Live2D and Iki, joint channels for VRM). The layers, bottom to top:
  1. **Base life**: breath (each cycle a little longer or shorter), log-normal blink intervals with double blinks, micro-saccades, occasional look-away and glance-back, slow weight shift.
  2. **State posture**: idle / listening / thinking / speaking / working / sleeping / waking. Each state's offsets cross-fade on critically damped springs, so a state change never snaps. Waking turns into idle after 2.4 s. Thinking cues `think_chin` once, but only into a pause.
  3. **Gestures**: still each renderer's own. While one plays, the posture and the state gaze duck by 85 %, so a hand-to-jaw gesture still meets the face when the state changes mid-gesture. When a gesture ends, the body settles with a small damped sway and a weight shift.
  4. **Face**: emotion holds 5 s, then decays with a 3 s half-life unless the core re-sends it; a new emotion cross-fades with the old one. Lip sync and look-at.
- **Per renderer.**
  - **Iki** honours states now; before, `setState` only moved the thinking gaze. IkiMotion keeps its own blinks; the animator adds blinks on gaze shifts and on waking. The state gaze goes through `setGazeTarget`, so the head follows the eyes. A gesture's own expression wins while it plays, then the emotion's comes back (replaces the old `setTimeout` stops). Breath tempo comes from the posture only when it differs (asleep).
  - **Live2D**: the engine's auto-blink is switched off when the model has standard lids, and our blinks drive them. Emotion → `expressionMap` is chosen per frame with hysteresis, and the face extras (smile, brows, lids) show emotion even on packs without expressions (Hiyori).
  - **VRM**: its own blink and state code are replaced by the animator. Emotion levels blend several VRM expressions during a cross-fade.
  - **Arms and shoulders**: the posture never writes arm or elbow channels. A unit test holds this. VRM shoulders stay within ±8° (−3° asleep).
- **Her reply ending no longer resets the face.** The last emotion now decays on its own. A new turn, a barge-in or a character switch still fades it out at once.
- **Working state from tools**: the stage listens for `activity://working` from the Confirm window. Working puts her in the working posture (head down and aside, lids lowered, stiller, fewer blinks), unless she is speaking or listening. When the tool finishes she goes back to idle, if she is still in working. The stage also applies `hikari.micMode` / `hikari.micDevice` when Settings changes them (`storage` event).
- **Hindi visemes** (`lipsync/phonemeMap.ts`, `engine.ts`):
  - **Language per phoneme.** It is decided from the phones around it: retroflex, aspirated, dental, nasal-vowel and tap-r phones mean Hindi; ɹ æ θ ð ɜ w and English diphthongs mean English. The chunk's `language` is the fallback, and Hinglish defaults to Hindi. So Hindi ə (अ) is a full, open vowel and English ə a reduced one.
  - **Aspirated and breathy stops.** ʰ releases with a short puff; ʱ with a longer, wider murmur. Aspirated bilabials keep at least 60 % closure.
  - **Retroflex and other phones.** Retroflex stops are a little more open than dentals. The ɽ flap yields to its vowels. Added ɭ, ʐ and anusvara tokens (ⁿ/ṃ, which never close the lips).
  - **Cleanup.** Stress marks and tie bars are stripped.
  - **Closure on short bilabials.** The m/b/p closure ramp is now at most a third of the stop, so a 36 ms "m" in fast speech still seals.
  - 9 new tests use Hindi and Hinglish phoneme sequences.
- **Animation tuner** (dev only, `#/tuner?id=<character>`; `main.tsx` mounts it under `import.meta.env.DEV`). It loads any character. You can trigger states, gestures (protocol tags plus the pack's signatures and motionMap), emotions with intensity, Hindi/Hinglish/English test phrases (phoneme timings run through the real lip-sync engine, no audio needed) or held visemes. Every layer number has a live slider, and live bars show state weights, blink, gaze, emotion and weight shift. "Copy tuned numbers" copies only the changes as JSON, to paste into `layers/tuning.ts`. Overrides are stored per character in `localStorage` (`hikari.tuning.<id>`) and only dev builds read them back, so they can't ship.
- **Verified in the browser preview** (Vite dev, the tuner, magnifying the WebGL canvas):
  - **Lu Guang (Iki)**: idle, thinking (eyes up), working (lids lowered, looking down), sleeping (eyes shut, head bowed). `think_chin` kept his fingers on his jaw when switched to listening mid-gesture, then returned to rest with the listening tilt; shoulder and sleeve intact. Joy decayed from 0.79 to 0.23 in 10 s. The Hindi phrase opened and closed the mouth.
  - **Hiyori (Live2D)**: thinking (eyes up to the viewer's right), listening (tilt, eye contact), working (head down-aside), sleeping (eyes shut). Our blinks run with the engine's off, and the look-away and glance-back blinked on its return. A tap motion played through a state change. No console errors.
  - **Tuner**: slider edits save the diff to localStorage, and reset clears it.
  - **Not verified**: VRM visually (no sample model on this machine; covered by unit tests only), the Tauri app itself, `activity://working` end to end, and the CPU cost of the extra per-frame work (small: no allocations beyond a few objects per frame).

## 2026-11-26 — M4 (A): Settings window, Keychain keys, memory meters, hardware profile

- **Settings window** (`apps/desktop/src/settings/`): General (launch at login, talk mode, input device, default language) · Providers (provider + model per capability `llm`/`stt`/`tts`/`embed`, live `provider.status` badges with latency and the stand-in provider during failover, API keys) · Performance (hardware profile, memory meters) · About. Changes save as they're made; ⌘1–⌘4 switch sections. The provider catalogue follows `docs/research/03-speech.md` §7 and `04-llm-memory.md` §1–2. Local providers offer an **"Automatic" model** = the core picks the size for the hardware profile.
- **API keys live only in the macOS Keychain** (`src-tauri/src/secrets.rs`, `keyring` =4.2.0, default `v1` feature → apple-native-keyring-store 1.0.3 / keyring-core 1.1.0). One generic-password item per provider: service `com.hikari.companion`, account = provider id (`groq`, `gemini`, `openai`, `sarvam`, `elevenlabs`, …; `[a-z0-9_-]{1,32}`). Commands `secret_set` / `secret_status` / `secret_delete` return `{provider, saved, last4}` only: the webview never gets a key back. Keys are trimmed; empty, whitespace-containing or > 1024-char keys are refused (the UI also refuses < 12 chars and warns, without blocking, on an unexpected prefix). `last4` is withheld for keys under 12 chars. Keychain calls run on a blocking thread. The lockfile gains the Linux/Windows keyring stores too (only the Apple store is compiled on macOS).
- **How the core gets keys (B, decide in M4):** proposed: the sidecar supervisor reads the Keychain in Rust and passes keys to the core in its environment at spawn (`HIKARI_KEY_<PROVIDER>`), and respawns it when a key changes. Not over the WebSocket, and not by the Python process reading the Keychain itself (a different binary gets a Keychain access prompt per item). Until the supervisor exists, a dev core can read them with `security find-generic-password -s com.hikari.companion -a groq -w`.
- **Settings the core needs** (provider/model per capability, `profile`, `language`) are saved by Rust as `settings.json` in the app config dir (`settings_store.rs`: JSON object ≤ 64 KB, atomic write) and broadcast to every window as the Tauri event `settings://changed`. **The protocol has no message for them, so nothing is sent to the core yet.** Proposed addition for B (protocol PR, both sides):
  - `settings.update` (ui → core), sent on connect and on every change: `{ profile: "lite"|"standard"|"max", profileSetting: "auto"|…, language: "auto"|"en"|"hi"|"hinglish", providers: { llm|stt|tts|embed: { provider: string, model: string /* "auto" = core picks for profile */ } } }`. The core treats `providers.*` as the head of its router chain (failover continues past it) and answers with fresh `provider.status` for each capability.
  - Optional `provider.status` request (ui → core, empty payload) so a panel opened later gets the current table; today Settings only sees statuses sent while it's open.
  - Optional `secrets.changed` (ui → core) `{ provider }` if B prefers hot-reloading keys to a respawn.
- **Hardware profiles**: Light (8 GB) / Balanced (16 GB) / Max (32 GB+), plus Auto = the largest profile whose minimum this Mac meets (−5 % tolerance). Picking a profile above the Mac's memory shows a warning, not a block. Budgets shown (≈5 / 8 / 13 GB of models) are the research estimates.
- **Memory meters** (`sysmem.rs`, no `sysinfo`; `libc` =0.2.191, already in the tree): total = `hw.memsize`; used = Activity Monitor's "Memory Used" (anonymous − purgeable + wired + compressed, from `host_statistics64`); Hikari = this process's physical footprint (`proc_pid_rusage`); helpers = footprint of processes macOS holds Hikari responsible for (WebKit content/GPU/network, and a core the app spawned), found with `responsibility_get_pid_responsible_for_pid`, a libSystem function without a public header, resolved with `dlsym` so its absence just reads 0. Polled every 2 s only while the Performance page is visible.
- **Mic mode and input device** stay in the stage's existing `localStorage` keys (`hikari.micMode`, `hikari.micDevice`; same origin for every window). The stage reads them at start and doesn't listen for changes, so Settings says they apply on next launch. Fix (stage owner): listen for the `storage` event on those keys and call `setMicMode` / `setMicDevice`.
- **Launch at login** uses the existing autostart plugin (LaunchAgent). New capability file `capabilities/settings.json` grants the settings window `autostart:allow-enable|disable|is-enabled` and `shell:allow-open` (licences link).
- **Verified**: `cargo test` (store round trip, key cleaning, presence never serialises the key, plausible memory numbers) and the Keychain round trip against the real login Keychain (`cargo test -- --ignored keychain`, test service `com.hikari.companion.test`, entry removed afterwards; the test is ignored by default because CI keychains are often locked); clippy clean; 18 vitest cases for the pure logic; every page in the browser preview at 760×560 in light and dark with sample data (no scrolling). **Not verified**: the window inside the Tauri app (invoke wiring, autostart toggle, overlay title bar), WebKit helper attribution in a running Hikari, and the Keychain prompt behaviour of ad-hoc-signed dev builds (an item saved by one build may prompt once after a rebuild).

## 2026-11-26 — M7 (A): confirm dialog, audit log, Activity window, "working" signal

- **Who asks.** The UI asks whenever `needsConfirmation` is true *or* the tier is `act`/`sensitive`, even if the core sent `needsConfirmation: false` (defence in depth). `read` calls without the flag run unasked but are still logged. **B:** set `needsConfirmation: true` for every act/sensitive call and actually wait for `tool.confirm`; otherwise the dialog can't stop anything.
- **Confirm window** (`src/activity/Confirm.tsx`, 440×260, always on top, all Spaces): exact `summary`, tool name, tier badge (sensitive = orange with a warning triangle and an orange top rule; pink stays "Hikari", not "careful"), up to 4 key args (secret-looking keys masked). **Deny is the default** (focused, Return and Escape both deny); the red close button denies everything waiting. **Allow** is disabled for the first 1 s after a request appears (a keystroke or click meant for another app can't land on it); for `sensitive` it is **press-and-hold 1.5 s** (pointer or Space; a click or Return never approves). **60 s auto-deny** with a ring + "Denies in N s"; requests queue one at a time and each one's clock starts when it reaches the front. The window shows/focuses itself via the window API (`core:window:allow-show` added to the panels capability) and hides when the queue empties.
- **One writer.** Every window gets the same `core://event`s, so to avoid duplicate lines the **Confirm window is the audit log's only writer** (`guard.ts` `ActionGuard`): it is created hidden at startup and never closed (close = hide), so it always runs, and it is the window that knows the decisions. Activity only reads (and follows `audit://appended`). The stage was the other candidate but belongs to M3 and doesn't know the decisions.
- **Audit log** (`src-tauri/src/audit.rs`): JSONL in `<app data>/audit/audit.jsonl`, records `request` / `decision` (approved, denied, auto_denied, panic, cancelled + via click/voice/timeout/panic/window_closed/disconnected and time waited) / `result` / `panic`. Append-only from the UI: no edit/delete command; Rust stamps `ts` (the UI's is ignored), accepts only those four kinds, caps a line at 64 KB, rotates at 2 MB keeping 3 old files (~8 MB). Args and results are redacted (password/token/api key/cookie/… keys) and truncated in the UI before writing. **Clear** asks in a native dialog from Rust (the webview can't skip it) and leaves a `cleared` line; **Export** uses a native save dialog in Rust (no write-anywhere path from the UI); **Show in Finder** = `open -R`. 5 Rust tests (temp dirs).
- **Activity window**: timeline per call (newest first, day headings), status (waiting / running with live elapsed / done / failed / denied / timed out / stopped), tier, time, duration (approval → result), result or error, expandable args/decision/result; panic and clear shown as divider marks; filters (status group, tier), search (tool, summary, args, error, callId; ⌘F), Export…, Show in Finder, Clear….
- **Panic**: the stage already barges in and sends `tool.confirm {callId:"*", approved:false}` on `hotkey://panic` (⌘⇧Esc, tray). The Confirm window listens to the same event: drops its queue, hides, writes a `decision: panic` per waiting call plus one `panic` record (waiting + running callIds), and turns "working" off. It does not send extra per-call denials (the `*` covers them).
- **"Working"**: the guard tracks calls that are approved (or unconfirmed read calls) without a result and emits **`activity://working {working: boolean, tool?: string}` to the stage window** on every change (off after a result, panic, core disconnect, or 3 min without a result). The stage doesn't listen yet: **hook for the stage/avatar owner (M3)** — in `StageRuntime.wireTauri()` add `listen("activity://working", e => …)` that sets `avatar.setState("working")` + `useStage.setState("working")` when `working` is true and nothing higher-priority (speaking/listening) is active, and back to `idle` when false (only if the state is still `working`); `isBusy()` already treats any non-idle state as active. A core `state: "working"` keeps working as before.
- **Dev preview**: no Rust in the browser, so the log falls back to localStorage + a BroadcastChannel (Confirm in one tab, Activity in another), Export downloads a file, Show in Finder says it needs the app; `window.hikariPanic()` simulates the hotkey.
- **Verified** in the browser preview (both windows, light + dark): queue of two, Escape denies, Allow after the arm delay, sensitive click does nothing, a 0.6 s hold does nothing, a full hold approves; secret arg masked; result closes a still-open dialog; read call logged without a dialog; working on/off sequence; panic stops 2 waiting calls and hides; 60 s auto-deny sent `approved:false` and showed "Timed out"; live cross-tab timeline, filters, search, expand. **Not verified**: inside the Tauri app (window show/focus from an accessory app, `tauri://close-requested` reaching the webview while Rust hides the window, native clear/export dialogs, Finder reveal).
- **Protocol needs for B**: (1) a way for the UI to learn about a voice yes/no (e.g. the core echoes `tool.confirm {via:"voice"}` to the UI) — today the dialog only closes when the call's `tool.result` arrives; (2) a core-side timeout ≥ 60 s that treats no answer as deny (if the Confirm window reloads, its queue is gone); (3) panic semantics for `callId:"*"`: cancel running calls too, and send a `tool.result {ok:false, error:"stopped"}` for each so the log closes them.

## 2026-11-25 — VRM renderer (A, M3)

- **`VrmAvatar`** (`apps/desktop/src/avatar/vrm/`) renders `.vrm` packs (`renderer: "vrm"`) with **three 0.187.0 + @pixiv/three-vrm 3.5.5** (exact pins; 3.6.0 was one day old, 3.5.5 is the version `docs/RESEARCH.md` picked). `loader.ts` imports it lazily: three and three-vrm are a separate ~770 kB chunk (192 kB gzip) that loads only when a VRM pack is shown; the main bundle has no three.
- **VRM 0.x and 1.0**: one code path. `VRMUtils.rotateVRM0` turns 0.x models to face +Z, and three-vrm maps 0.x expression presets (a/i/u/e/o, joy, sorrow, fun, blink) to the 1.0 names. One catch found in testing: 0.x normalized bones keep the model's own −Z-facing frame, so arm rotations went *up* instead of down. Every bone rotation is conjugated by the half turn for 0.x (`toVrm0Frame`: x and z flip sign).
- **Same contract as Live2D/Iki**: transparent WebGL canvas, no rAF of its own (the stage's frame scheduler calls `update(dt)`: 60/30/0 fps). `isBusy()` is true while a gesture plays, the pose spring is still settling or the eyes are catching up, and false at rest, so idle drops to 30 fps. Hit test reads back one pixel after the render, as Iki does, and anything above the projected neck counts as `head`. `destroy()` disposes geometries, materials and textures (`VRMUtils.deepDispose`) and the renderer, and forces context loss.
- **Framing**: waist up, facing the camera, head near the top edge. The framing is measured once, at rest, so a gesture never shifts it. It fits height or width, whichever is tighter, and `pack.scale` < 1 zooms out.
- **Motion** lives in pure modules (`pose.ts`, `gestures.ts`). A pose is a small set of joint angles in degrees: torso/neck/head Euler; per arm `armDown`/`armFwd`/`armTwist`/`elbow`/`hand`/`curl`/`index`. These map to normalized humanoid bones, with the elbow as a forward-only hinge and hard joint limits. Gestures are eased offsets from a natural rest pose (arms down, elbows soft, fingers relaxed) and run through a critically damped spring, so an interrupted gesture blends instead of snapping. Arm targets were tuned with forward kinematics on a VRoid-proportioned skeleton: hand at the chin, palm to the brow, palms meeting for a clap, forearms folded. Unit tests hold those reaches.
- **Gestures**: all 14 protocol tags (wave, point, shrug, clap, cross_arms, think_chin, facepalm, bow, nod, head_tilt, shy_look_away, laugh, pout, head_pat_react). A pack's `motionMap` can alias names onto them. Stage taps play `head_pat_react` (head) or `wave` (body). **Idle**: breathing in chest and shoulders, slow weight sway, head drift, slight arm and finger life, blinks every 2–6 s (sometimes double), and small head beats while speaking. **States**: listening leans in, thinking looks up and aside, sleeping lowers the head with eyes closed.
- **Lip sync**: visemes go to the VRM `aa/ih/ou/ee/oh` expressions (`visemeWeights`). The total is normalised to ≤ 1, because mouth morphs stack, and scaled down under a smile. **Emotions** map to `happy/angry/sad/relaxed/surprised`; 0.x has no `surprised`, so it falls back to a round mouth. A pack's `expressionMap` can name a custom expression. **Gaze**: the eyes use three-vrm's lookAt toward a target at the camera's distance, so (0, 0) means eye contact. The head takes 38 % of the turn.
- **Verified** in the browser preview with two pixiv sample models: VRM1_Constraint_Twist_Sample (1.0) and three-vrm-girl (0.0). Both were downloaded only to a gitignored folder and deleted afterwards. Checked: rest pose, every gesture at its peak, aa/oh lip shapes, joy/angry/sorrow/surprised, look-at in both directions, the three states, the hit test (head, body and empty space) and dispose (context lost, canvas removed). **Not verified**: inside the Tauri app (CSP already allows `blob:` for embedded textures and `hikari-pack:` for imports), Studio preview of a real imported pack, CPU cost at the idle tier, and models with unusual proportions (very long arms or chibi). FK tuning assumes VRoid-like proportions.

## 2026-11-25 — Three.js landing page & Vercel deployment (A)

- Website lives in `website/` as an isolated npm package (Vite + React 19 + Three.js 0.174 + Lenis). Root `pnpm install --frozen-lockfile` remains unaffected.
- Full-screen WebGL hero starting at viewport top `y = 0` with liquid chromatic fluid shader pass, procedural 5-petal sakura crystal, dark obsidian torus knot, and DOM-synced scroll fade.
- Uses latest Liquid Glass app icon (`hikari-app-icon.png`) for header, favicon, and modals.
- Deployed to Vercel production at `https://hikari-companion.vercel.app`.

## 2026-11-25 — Lu Guang as an Iki model (A)

- Cut the visible full-body PSD and keep the original silver fringe, sleeve seams,
  hands and shoes. Use the PSD's speaking-mouth paint for the keyed mouth. The
  photograph is hidden in the PSD, so the study gesture uses the painted hand alone.
- Project the sleeves through the actual shoulder and elbow pivots for the raised
  hand and the higher folded arms. Keep the original hand proportions. Give the
  study, folded-arm nod and chin pose long holds and small head movements.
- Keep the sleeves attached near the tops of their painted seams. Draw the two
  armpit fills from that shirt palette, with both collapsed at rest, and limit
  ordinary shoulder lift to 19°.
- Use a 0.52× idle tempo, 0.23× idle amplitude and critically damped springs. The
  nod and tilt clips use smaller angles and longer eases.

## 2026-11-24 — Cheng Xiaoshi as an Iki model (A)

- Use the visible full-body PSD for the head, clothes and limbs. Keep the blond edges and
  dark spikes with the hair, and assign the jacket lining and trousers to the body.
- The photo dive uses the two painted hands from the standing figure. Foreshorten the sleeves
  on approach so the palms meet once at chest height. Close his eyes at contact and reopen
  as the hands drop. The body click plays this signature.
- Keep the reattached chin outline on the face and let its narrow edge follow the neighboring
  chin vertices on deep nods. Continue the source shadow on the neck behind the jaw. Keep the
  raglan sleeve roots at the jacket seam and fill under them from the sleeve palette. The pack
  caps ordinary arm lifts at 18°, and both patches collapse at rest.
- The other signatures use a sheepish head bob and grin and a raised-hand wink. Cheng's pack
  uses a 1.48× idle tempo for quicker motion and weight shifts, with 0.78 spring damping for
  a little overshoot.

## 2026-11-24 — Rize as an Iki model (A)

- Use the visible `Rize.psd` composite on the 1100×4096 canvas and carry the source mouth
  interior into the folding lips. Keep the long curl tips and the original sleeve, hand,
  and shoe paint. Continue the bodice under the hair where the turn exposes it. Preserve
  the thin loop on each lock and ease the bottom of the curls into the turn.
- The burgundy frame is a separate layer keyed to the eye deformation. The glass push
  uses Rize's own two-joint arm and a 7 px lift of the frame. The book pose uses relaxed
  empty hands from the visible reference.
- The ghoul signature tints the original sclera and irises and changes color during two
  blinks. It plays first in the idle signature cycle and on a body click.
- Fill the exposed sleeve folds to 18° on both sides. Both armpit patches collapse at rest,
  and the rendered before and after images are pixel-identical. The 1:1 hair comparison
  found 0.022% of source hair pixels beyond the 2 px tolerance.

## 2026-11-24 — Reze as an Iki model (A)

- Reze uses `model/Reze.iki`. The previous pack configuration is preserved in
  `characters/reze/source/character.live2d.json`. The original Live2D assets are still available locally.
- Cut the visible 448×1528 PSD composite at 2.06× on a 1100×4096 canvas. Preserve the painted
  closed smile and use the PSD's hidden speaking mouth as the interior for the keyed lip set.
  The attached offer artwork supplies the foreshortened right arm, gripping hand and white
  flower for the offer pose.
- Keep the visible brows attached to the face. The expressions are smile, laugh and surprise.
  The offer lifts the right arm, brings the white flower forward and lifts the corners of her
  smile. The right elbow's inward range supports the shy wave. The lean uses `ParamLegShift`
  and passes the forearms behind the shorts.
- Blend the fringe and locks into the face warp along painted contact edges. Let the tips sway
  and hold the shoulders against the armholes while rotating the arms. Extend the tied hair
  under the neck using the source palette where the standing layers conceal it.
- The 1:1 hair check measured 42 of 97,725 pixels outside the 2 px tolerance (0.043%).
  Iki reported zero unexpected folds over 2,209 poses. The flower offer, shy wave, lean, and
  point stayed inside the native stage, and three repeated flower cues produced one offer.
- Reze's art has no torso under the upper arm: past ~12° out, the armpit opens and the cut
  armhole shows. `armLiftMax: 9` in character.json soft-limits `ParamArmL/R` for every gesture
  (`limitArmLift`); a near-straight arm bends out at the elbow by the angle taken off, so point
  still points. Her wave is now elbow-led with the hand beside her face. Repainting the side
  under the arm would lift the limit.
- The flower offer no longer uses `ParamOfferLift` (it squashed the upper arm into a stub). She
  bends her own arm in across the waist (elbow 110°), the painted offer arm cuts in over ~70 ms
  (a slow dissolve showed two half-transparent arms), and the hand then comes forward.
- Reze's body click plays `signature-flower`. `ParamOfferReach` follows the gesture timing so the
  flower withdraws before the arm exchange. The grip and bloom grow as they move forward, and
  `ParamMouthForm` eases through the smile during the reach. Verified the click and repeated
  scripted cues with separate native stage captures.
- The lifted arm's armpit is painted (`armpit-patch.mjs`): a skin patch behind the arm, collapsed
  to nothing at rest by ParamArmR keyforms, so the rest pose stays pixel-identical. Its crease runs
  up to the torso (742 → 726 canvas px), so the open gap ends in a clean V, not a hanging tab.
- The offer arm is toned to her own arm's skin (`tone-part.mjs`, gains = ratio of the two arms'
  median skin in render_poses: 1.030/1.046/1.045); the offer art's own shading is kept.

## 2026-11-24 — Light edges taken out of Makima's dark paint (A)

- Makima's forearms fold inward to 170° (`elbow-in.mjs`; rest, wave and clasp pixel-identical), so
  think_chin and facepalm take their hand-to-face variants (`think_chin-fold`, `facepalm-fold`,
  chosen by resolveGesture when ParamElbowR opens to 168° or more): the hand rises across the chest
  to the chin; for the facepalm the head bows into it, eyes shut. The old poses left the hand palm-up
  at the waist. Reze's right elbow already opens to 170°, so she gets them too.
- The last of the "white border" on her trousers was the light backdrop of the source picture in
  three places: the RGB of transparent texels (mixed into the outline by texture filtering), edge
  texels pre-mixed with it, and strips/specks of it one to three texels wide along the outline.
  `despeck-edges.mjs` bleeds paint into transparent texels and recolours the other two from the
  dark paint beside them; light areas, skin, cuffs and the face's features are never touched.
  Strips are found next to transparency or the outline's soft fringe, and faint wisps (alpha < 100)
  up to 6 texels off it. Render: 42 → 1 light outline px; app: light (luma > 75) trouser-edge px per
  frame 11–22 → 0–4, bright (> 100) 3–10 → 0–2.

## 2026-11-24 — Makima as an Iki model, cut from her reference (A)

- **Renderer `iki`** (`src/avatar/iki/IkiAvatar.ts`, `@ikijs/engine` 0.13.0 / `@ikijs/format` 0.12.0, MIT). The user asked to use zeikar/iki strictly. Makima's pack now points at `model/Makima.iki`; her Live2D config is kept in `characters/makima/source/character.live2d.json`.
- **Cut, not generated.** Every part (hair, face, eyes, mouth, torso, legs, arms) is cut from her reference picture with iki's `cut_layers_from_illustration`; arms are split off the cut body into movable layers. Generated parts were tried first (about 45 Codex images) and never matched: wrong head scale, lopsided hair, short arms, no neck. Hair at rest: 0.13–0.16 % of hair pixels off by more than 2 px.
- **Additions on top of iki:** `ParamLegShift` (body-mesh warp: hips shift, relaxed knee, planted feet; iki has no leg rig) and procedural arm gestures in the renderer (the model has only Nod/Shake/Tilt; a raised-hand wave needs a drawn raised forearm the picture lacks). Expressions: smile, laugh, surprised (no brows are visible in the picture, so no angry/sad).
- **Upstream:** two iki bugs (lip-set green spill; arm shoulder row assumed at 12 % of the body, wrong for long necks) are documented and fixed in [zeikar/iki#71](https://github.com/zeikar/iki/pull/71) (from the user's fork; open, awaiting review): the lip set is despilled and the green check weighs what is drawn; a long-necked body's arms hang on the shoulder line found from its paint, and the report says to move `cy` down instead of `cx` inward.
- **Follow-up fixes:** the white border was the picture's backdrop in edge pixels (now unmixed per edge against the picture's local colour); the stuck arms were a renderer bug (offsets accumulated on parameters IkiMotion never resets; now restored every frame, unit-tested); motion moved to `src/avatar/iki/gestures.ts` (springs, envelopes, variation, idle arm life) with Makima's signature moves: folded-hands stance, closed-eye tilted smile, "bang".
- **Neck under the locks:** the body beside and under the side locks is restored from the picture and repainted, with the hidden collar and shoulder lines measured by hand (`assemble-makima.sh`). Head tilts uncover clean shirt. Torso corners above the sleeve roots are trimmed along the shoulder outline and small dark specks on the shirt are recoloured, so a lifted arm shows a clean shoulder.
- **Raised-hand wave via extended ranges (assumption):** `extend-arms.mjs` lets the shoulder go to 150 and the elbow open to −170, at the same slope as iki's auto-rig. Iki's validators only check the auto-rigged range, so poses past 32 were checked by eye on renders and in the app (no seam gap at the shoulder, only a slight kink). The renderer picks `wave-raised` only when the model has these ranges. A gesture already in progress is not restarted by repeat cues.
- Procedure, verification and prompts: `docs/IKI.md`; scripts: `apps/desktop/dev/iki-pipeline/`. Reze, Rize, Lu Guang and Cheng Xiaoshi are still Live2D.

## 2026-11-24 — Model audit and fixes: Reze, Makima, Rize, Lu Guang, Cheng Xiaoshi (A)

Request: the hand-added Live2D rigs had many problems; bring them up to the standard of the official Cubism samples. Method: measure first, with the real Cubism Core, and calibrate every check on Hiyori/Haru/Mao/Rice so the audit only flags what official models don't do.

- **Tooling (`apps/desktop/dev/model-audit/`, `dev/model-fix/`).** `pnpm -F desktop audit:models [-v] [id…]` checks parameters (standard ids/ranges/defaults), model3.json references, groups, motions/expressions/physics, parts, UVs, canvas/PPU and the pack's own `character.json`. Exit 1 on errors; `audit.test.mjs` runs it per installed pack (skipped without Core, which is licensed and git-ignored). `rigmap.mjs` reports how far each drawable moves per parameter. `moc3.mjs` is a small moc3 reader/patcher (same-size, in-place edits only). `rigtest.ts` (`#/rigtest`, dev only) renders a rig with bare Cubism and **none** of our runtime patches, to see what any standard viewer would show. `pnpm -F desktop fix:models [--dry] [id…]` is the non-destructive fixer: originals are backed up to `characters/<id>/source/original-model/`, `model/` is rebuilt from them (idempotent), and every change is verified with Core (rest pose unchanged).
- **Defects fixed in the rigs.**
  1. *Hair/cloth swing tore the art open* (keyforms of ±1 moved hair meshes 8–15 px, exposing smeared inpaint and background). Swing amplitude is capped per model (Reze hair 3.2 px / cloth 6, Makima 4.5 / 6, Rize 5), verified at both Breath extremes. Physics outputs still drive the same parameters.
  2. *Left eye blinked through the hair* (lid overlay drawn under a hair mesh): lids now draw above hair.
  3. *Breath default* was 0 on a 0…1 parameter, so the idle pose differed from the rest pose. Default re-based so the rest pose is identical but breathing is symmetric.
  4. *BodyAngleX in the motions* exceeded the parameter range; clips are fitted to the range.
  5. *No DisplayInfo*: a `<Model>.cdi3.json` (parameter and part names/groups) is generated and referenced from model3.json, as in the official packages.
- **App fix found on the way.** Lip sync was hard-wired to `ParamMouthOpenY`. Mao's `LipSync` group is `ParamA`, so Mao's mouth never moved. `lipSyncIds()` now follows the model's `LipSync` group (fallback `ParamMouthOpenY`); unit-tested.
- **Makima's palm was enlarged by the app, not by the rig.** `poseRig.hands[].breadth` widens the palm at all times; Makima's `HandL` was 1.25 (+17 % silhouette area at rest vs the drawn art, 5266 vs 4485 px) and `joinedBreadth` 1.12. Set to 1.0 (HandR was 1.01): the palm is exactly the drawn size and the rigid hand fit keeps its area within ~5 % through the gestures. The *native* rig really does squeeze the hand while the arm bends (area down to 66–73 % in laugh/clap/cross_arms, measured with `rigtest mode=handarea`), which is what the rigid fit in `poseRig.ts` is there to prevent; it works at breadth 1.0. Reze, Rize, Lu Guang and Cheng Xiaoshi still use 1.04–1.24 (visible but subtle at rest); revisit per character. `rigtest` gained `poserig=1`, `orig=1`, `motion=Group:i t=…` and `mode=handarea` for this.
- **Result.** All nine packs (the 4 official/sample ones and the 5 new rigs) audit with **0 errors**. Rest-pose renders of the five new rigs show no tearing.
- **Not fixed — limits of the source art, not of the rig file.** These are flattened AI illustrations cut into 12–17 layers (the head and face are one layer; the inpaint behind hair is smeared). So: head turn has almost no parallax; a shoulder seam shows when the arms are raised high; there are no separate irises, lashes, nose or ears; no `ParamBodyAngleY/Z` or `ParamCheek`; 1–2 parts and 16–17 drawables where official samples have 84–262; a ~3 px see-through sliver at Reze's left armpit (other flagged regions are real space between arms and torso). These show up as audit *warnings*. Closing them means re-cutting the art into proper layers (separate eyes, brows, mouth, hair strands, neck, ears), then rigging in Cubism Editor, Stretchy Studio or iki; or switching those characters to VRM. `poseRig.ts` (runtime patching of drawable vertices) stays as the app's way to get arm poses out of these thin rigs; it is not a Cubism standard feature.
- **PixelsPerUnit** is the canvas *height* on four of the new rigs (official models use the width). It is a convention, the Core and our stage fit are unaffected, and changing it would mean rescaling every vertex, so it is left and reported as a warning.
- **Reference.** `zeikar/iki` was read for its standard parameter vocabulary and its fold/physics validators; it is an open rig format and engine, not a Cubism exporter, so none of its code runs here or ships. Downloaded third-party repos are treated as read-only data.
- **Licensing, for A and B to decide before publishing.** The five rigs are AI-generated fan illustrations of characters owned by rights holders (see `docs/LICENSES.md`). `characters/*/model/` and `source/` are untracked; committing them to the public repo is a risk the owner should accept explicitly, so this change commits tooling, the app fix and docs only.

## 2026-11-22 — Native Cubism models for Makima, Reze and Rize

The default packs now include MOC3 rigs and texture atlases based on the official character sheets. All seven characters load through Live2DAvatar. Two idle clips, fourteen gesture clips, ten expressions and Cubism physics accompany each new rig. Each character has shoulder, elbow and wrist joints, separate hair and garment meshes, and a facial layer for blinking and speech. Character Studio previews and the desktop stage use the same rig. User-imported models continue to live in app data and override these defaults. Deleting an override restores the built-in rig and the character keeps its original persona.

## 2026-11-22 — M2 (A): characters, Character Studio, chat

- **Protocol 0.2.0 (additive; B please review):** new UI→core `character.select {id, displayName, persona, defaultLanguage?, voice?}`, sent after `hello` and on every switch. The core puts `persona` (persona.md) into the system prompt and namespaces memory by `id`. `hello` now sends the generated `PROTOCOL_VERSION` instead of a hard-coded string.
- **persona.md format** is fixed in `characters/PERSONA_FORMAT.md` (10 `##` sections, in order) so B's prompt builder can parse it. A unit test enforces it on every built-in persona, and checks that gesture tags are real protocol tags, that characters are adults, and that they're honest about being an AI.
- **Characters:** 4 originals on Live2D samples, keeping the sample names: Hiyori (genki), Haru (kuudere), Mao (tsundere apprentice magician), Rice (sleepy gamer). Mao and Rice are added to `fetch-assets`. Reze, Makima and Rize Kamishiro are **persona text + empty import slot** (§4), with original writing and no quoted dialogue. Makima's "control" flavour is explicitly playful and never pressure; Rize has no gore. Mao's `exp_01–08` emotion mapping is a first guess.
- **Built-in packs are bundled at build time** from `characters/` via Vite `import.meta.glob`, so no copy step can drift. Models are still fetched into `public/characters/`.
- **Imports** (`src-tauri/src/packs.rs`) go to `<app data>/characters/<id>/`. Accepted: a Live2D folder, a `.model3.json`, a `.zip`, or a `.vrm`.
  - Live2D: every referenced file is checked (a missing Moc/texture fails the import; missing motions only warn).
  - VRM: licence read from the GLB JSON chunk (VRM 1.0 `VRMC_vrm.meta` / 0.x `VRM.meta`).
  - Zips are extracted safely (zip-slip, symlinks, 1 GiB cap). Staging is atomic and removed on failure.
  - An import into a slot keeps that character's persona. 5 Rust unit tests; CI now runs `cargo test`.
- **`hikari-pack://localhost/<id>/<path>`** serves imported packs (async handler, `..`/encoded-traversal blocked via canonicalisation, CORS `*`). It's used because Tauri's `asset://` URLs encode `/` as `%2F`, which breaks the Live2D engine's relative texture paths. **Verified in the app:** an imported Live2D pack rendered with textures via this scheme.
- **Windows:** Character Studio and Chat open from the tray, hide on close, and use a `show_window` command allow-listed to those two. In an accessory app, macOS 14+ cooperative activation means they come forward only on user action (tray click), not when opened programmatically at launch.
- **Chat** talks through the stage via Tauri events (`chat://send` / `chat://event` / `chat://history`), so the core sees one UI connection. Typed text interrupts her if she's speaking. Typed **"switch to Mao" / "change to makima" / "Mao ko bulao"** switches characters locally (`switchIntent.ts`, one-typo tolerant, so "maxima" → Makima). An empty slot opens the Studio. **B:** voice switch requests need STT, so the core should detect them.
- **Bug class fixed: leaked async listeners.** Unmounting before Tauri's `listen()` resolved left listeners attached, so every event was handled twice. It showed as duplicated chat lines, and would also have left a destroyed runtime reacting to ⌥Space. `util/subscriptions.ts` now owns all subscriptions.

- **Menu-bar icon is a macOS template image** (`icons/tray/tray-template@2x.png`, made by `assets/brand/tray.swift`): the sakura flower only (largest connected white shape of the logo), black + alpha, `icon_as_template(true)`, so the system tints it like other status items. It previously used the full-colour app icon (pink square).
- **Franchise models:** Downloaded from the web (fan art of the design) and  recreated as lookalikes in this public repo into the Reze/Makima/Rize slots these stay in the app data folder.

- **Model fitting uses the visible artwork, not the model canvas** (`Live2DAvatar.layout`). The union of all drawable meshes with opacity is fitted to the window in both dimensions (6 % side / 4 % top / 1 % bottom margins), centred, with her feet on the bottom edge. Before, Rice (drawn right of centre in a wide canvas) was cut in half by the window edge. Checked with `apps/desktop/dev/capture-models.sh` for all four built-ins, and Mao over 9 s of idle animation (her magic orbs stay inside).
- **Stage parks in logical points** (`stage::park`). With a 2x Retina plus a 1x external display (LG ULTRAGEAR), physical coordinates were converted using the wrong screen's scale, and the stage landed outside every display.

## 2026-11-22 — M1 (A): microphone, push-to-talk, barge-in

- **Protocol semantics (B, please review):** the UI now **sends** `turn.end {reason: "push_to_talk"}` when ⌥Space is released, meaning "end of user input". No schema change (the enum already had `push_to_talk`). In always-listening mode the UI sends audio with `pushToTalk: false` and the core's VAD decides turns. The protocol console's `--wav` sends the same `turn.end`.
- **Capture in the WebView** (`src/audio/capture.ts` + `captureWorklet.ts`): `getUserMedia` with echoCancellation / noiseSuppression / autoGainControl on the *same AudioContext TTS plays on*, so WebKit's echo canceller has her voice as reference (research 03 §6, fallback design). An AudioWorklet downsamples to 16 kHz with a windowed-sinc filter (12 kHz test tone suppressed, no aliasing into the speech band) and posts 20 ms Int16 frames → `audio.in.chunk`.
- **Push-to-talk (default):** the mic opens on the first press and closes 10 s after the last release (the orange mic indicator doesn't stay on). While warm, a 200 ms pre-roll keeps the first syllable. **Always-listening** keeps it open. **Mute** (tray or ⌘⇧M) closes it. Rust now owns the mute state, so the tray check mark and the hotkey stay in sync.
- **Local barge-in** (`src/audio/localVad.ts`, always-listening only; in PTT, pressing the key interrupts): energy VAD with a minimum-statistics noise floor (quietest RMS over 1.5 s) ducks her to 25 % after 250 ms of speech and cuts her off at 450 ms. The core's Silero VAD will refine this. Three bugs found by its tests, all fixed:
  1. a steady fan above the threshold read as endless speech;
  2. the floor learned the user's own voice, so barge-in failed right after their turn;
  3. the tail of the user's turn instantly "cut" her reply.
- macOS: `Info.plist` (NSMicrophoneUsageDescription) and `Entitlements.plist` (`com.apple.security.device.audio-input`) for hardened-runtime builds. wry grants the WebView's media request, so only the macOS prompt appears.
- **Dev fake core** (`pnpm -F desktop fake-core`): a protocol-true stand-in until B's core exists. It echoes your voice back (PTT release, or end of speech when always-listening) with loudness-based phonemes, and speaks `text.in` with macOS `say` (Lekha for Devanagari, Tara otherwise). Replies go to all UIs, so the console can make the app speak.
- **Verified:** dev and release builds deliver 50 frames/s (20 ms) to the core. A console-driven reply played in the app with lip sync, caption and the speaking state, with no false barge-in during a 4.8 s reply. **Not verified:** echo cancellation with speakers (output was AirPods), the ⌥Space press path with a real key (synthetic keys need Accessibility), and an always-listening barge-in by a real voice.

## 2026-11-20 — Phase 0 / M0 (A)

- **Hands-on cursor test** (`apps/desktop/dev/cursor.swift` moves the real cursor; click-through toggles are logged at debug level). It found a bug: the hit test answered from the *previous* pixel readback, so with the cursor resting on her she stayed click-through until the mouse moved again. Fresh readbacks now apply immediately (`onHitChange`). After the fix, 6/7 points were correct within 0.5 s: face and cardigan clickable; leg gap, empty window area and far away pass clicks through. The 7th point was on her hair's outer edge, so inconclusive. **Not tested by me:** clicking and dragging (synthetic clicks need Accessibility permission for the terminal, which isn't granted, and I won't change security settings) and eye-follow (screenshot caught a blink).
- **A/V sync measured: pass.** `pnpm -F desktop avsync` (dev/avsync.sh → `src/dev/avSyncProbe.ts`) plays 10 sharp /a/ bursts through the real chain and compares each burst's *heard* onset (AudioContext output timestamp, device latency included) with the first *displayed* frame where the mouth is half open. Result on an M2 with a Bluetooth headset (output latency 111.6 ms) at 30 fps (Low Power Mode): **mean −1.4 ms / +6.9 ms in two runs, spread under 2 ms, jitter 0.5 ms** (target ±40 ms). 60/120 Hz not yet measured. Ground truth is WebAudio's reported output latency, not a microphone; real Bluetooth latency can differ from what macOS reports.
- Three sync bugs the probe found, all fixed:
  1. **Silence blended too strongly** (`sil` dominance 1.5, 80 ms spread, plus the m/b/p closure gate): isolated vowels after a pause opened to only 0.40, and late. Silence is now a weak resting posture (0.4, 30 ms, no closure gate), and vowels open to ~0.8.
  2. **Jaw loudness read from an AnalyserNode**, which sees audio when it's *processed*, 100+ ms before it's *heard* on Bluetooth. Loudness now comes from the decoded samples at the audible time (`PlaybackQueue.energyAt`). The spectral fallback (used only with no phonemes) still reads the analyser.
  3. **Lips sampled for render time, not display time**: one frame late (+33 ms at 30 Hz). Lip sync now samples at audible time + the smoothed frame interval.
- **Deep idle tried and rejected (user call: "30 fps at idle was better, this looks lagging").** A 15 fps tier after 15 s of inactivity measured 19.4–21.5 % vs 24.7 % at 30 fps: too little saving for visibly choppier motion. Idle stays at 30 fps and ~25 % of a core is accepted for now. Two findings from the experiment:
  - A release build that renders **zero frames** still costs ~9 % (Hikari's process ~5 %, the rest WebKit). Disabling the cursor poll didn't change it, and driving the calm tiers with timers instead of rAF saved only ~2 points. So the fixed cost is WebKit/WKWebView overhead, not our render loop. Revisit with Instruments if the budget matters later.
  - Kept: a cursor moving **far** from her no longer forces 60 fps (only within 160 pt of the window does). Eyes still follow at the 30 fps idle rate, so using the mouse elsewhere doesn't double her cost.
- **Render tiers** (`src/stage/frameScheduler.ts`): 60 fps active (speaking, gestures, hover, listening/thinking, eyes catching up, 800 ms tail), 30 fps idle, 0 when hidden via the tray. Skips rAF ticks, so it's vsync-aligned on 60/120 Hz; under macOS Low Power Mode WebKit caps rAF at 30 fps and both tiers get every tick.
- **No pause on `document.visibilitychange`**: WebKit reported this floating panel as `hidden` at boot while it was on screen (release build, Chrome frontmost). Only the tray's explicit hide pauses rendering.
- **Cursor poll** reads CoreGraphics (`CGEventGetLocation`, thread-safe, no TCC) and caches window geometry from window events. Four Tauri getters at 30 Hz were each a synchronous main-thread round trip. Polls at 30 Hz near her or while the cursor moves, 8 Hz otherwise, and not at all while hidden.
- **Production-only bugs found by testing the release build** (dev serves without Tauri's CSP or the custom protocol, so none showed in dev):
  1. Pixi v8 needs `import "pixi.js/unsafe-eval"` under a CSP without `unsafe-eval`; otherwise it fails at init.
  2. Pixi decodes textures in a `blob:` Worker, which the CSP blocks, so loading hung forever with no error. Fix: `loadTextures.config.preferWorkers = false`. The CSP stays strict.
  3. Pixi resolves root-relative URLs under `tauri://` to `tauri://characters/…` (host dropped). Model URLs are now absolute.
- `src/diagnostics.ts` forwards webview errors and warnings to the Rust log (stdout + log file), since release builds have no devtools. `VITE_DIAG=1` adds a 5 s render heartbeat; `VITE_FORCE_TIER=active|idle` pins the tier for measurements.
- **Idle CPU, measured** on an M2 with a release build (`dev/measure-idle.sh`, app + its WebKit processes, % of one core): **37.2 % at 60 fps → 24.7 % at the 30 fps idle tier**. In both, about 20 points are WebKit rendering and compositing Live2D; the app process (~4 %) is mostly UI-side compositing. The spec's "idle CPU < 3 %" can't be met while idle stays at 30 fps (§9.5): cost scales roughly with frame rate. This needs a product decision (see PLAN open questions).
- **Cubism Core 6 compat shim** (`src/avatar/live2d/coreCompat.ts`): SDK 5-r.5 ships Core 6, which moved `drawables.renderOrders` to `Model.getRenderOrders()`; untitled-pixi-live2d-engine 1.4.0 still reads the old field and crashed on first draw. Every other Drawables field the engine uses is unchanged. Shim maps the old field for models without offscreens (warns otherwise). Remove when the engine supports Core 6.
- Captions follow the **audible** chunk on the audio clock, not schedule time (chunks are queued ahead; the old code showed the last sentence while she spoke the first).
- Dev flag `VITE_AUTOPLAY_MOCK=1` plays the mock turn on load (used for screenshot-based lip-sync checks). Debug overlay shows AudioContext state + live mouth opening.
- **Phase 0 research was run by A's session alone** (B had not started). B should review `docs/RESEARCH.md` and the `docs/research/03-speech.md` / `04-llm-memory.md` picks before building on them.
- **Protocol v0.1.0 drafted by A** (`packages/protocol`). Shared item: B must review before relying on it; v0.x may still break. `tts.chunk.pcm` is base64 in a JSON frame for simplicity; move to binary WS frames if profiling shows decode cost.
- `Error` schema def is named `ErrorInfo` (avoids shadowing JS `Error`).
- Stage = **non-activating NSPanel** (tauri-nspanel 2.1.1), `PanelLevel::Floating`, instead of NSWindow + level 25 — research found the latter activates Hikari on click and is unreliable over fullscreen apps.
- Hotkeys default: ⌥Space push-to-talk, ⌘⇧M mute, ⌘⇧Esc panic (Carbon hotkeys → no Input Monitoring permission needed).
- Asset fetch script lives in `apps/desktop/scripts/` (not root `scripts/`, which is B's).
- **The fetch script never downloads Cubism Core**: getting the SDK means accepting Live2D's licence (accepted by the user on 2026-11-20, SDK 5-r.5 downloaded to ~/Downloads); the script extracts Core only if it's listed in `RedistributableFiles.txt`.
- Haru's expression map (F01–F08 → emotions) is a first guess; tune in Character Studio (M2).
- Hima TTS has no licence: kept as the research pick for local prototyping; **must not ship** without a licence from the author (open question for B).
- No live RVC (no maintained Apple-Silicon real-time RVC); §5(c) downgraded to offline augmentation.
- Lip sync: Cohen–Massaro dominance blending + explicit bilabial closure gate (the unit test showed blending alone leaves lips ~19 % open on "m").
- Dev without core: releasing push-to-talk with no core connected plays an in-browser synthetic mock turn (formant buzz matched to phoneme timings); double-click on her also plays it. B's `core/mock_server.py` will replay real recorded Hinglish turns.

## 2026-11-26 — The stage stops rendering while the screen is locked or the display sleeps (A)

- **Why:** idle rendering stays at 30 fps by choice (deep idle was rejected as laggy), but nobody can see her behind a lock screen or a sleeping display, and she kept drawing there at 17–28 % of a core.
- **How:** `src-tauri/src/presence.rs` checks the session every 2 s (`CGSessionCopyCurrentDictionary` → `CGSSessionScreenIsLocked`, `CGDisplayIsAsleep`) and sends the stage the tray's own `stage://visible`. Coming back resumes rendering only if the stage window is still shown, so a Hikari hidden from the tray stays hidden. Tauri reports no window occlusion, so a stage covered by other windows still renders.
- **Measured** (release build, M2, screen locked, app + WebKit processes over 30 s): **1.0 %** of a core, against 17.9–28.1 % before. Log line: `presence: locked=true display_asleep=false → stage renders: false`.
- **Open:** the 30 fps idle cost while someone is at the Mac is unchanged; the cheaper-rendering ideas from the M8 entry (no MSAA on Live2D, lower idle resolution) still need an eye test before adoption.
- **Idle with the screen unlocked, re-measured with the GPU process included** (release, M2, Reze, fresh launch, 25 s settle, then 30 × 1 s samples of the app plus every WebKit process; WebKit idles at 0 % with Hikari quit, so the sum is Hikari's own): **32.6 %** now (web content 21.8, GPU 18.7, app 6.3; the hidden panel windows 0.0). The build just before M3 (66f5bb0) measures **38.5 %** the same way (21.2 / 15.7 / 8.0, plus one more web-content process), so the M3 animation layers did not add cost. M8's 17.9 % left out WebKit's GPU process, which is part of Hikari's cost. The 30 fps idle tier stays a product choice; getting near 3 % needs a native renderer or a visual trade-off.

## 2026-12-03 — Website moved to hikari-ai-companion.vercel.app (A)

- The original Vercel account was blocked, so the site now deploys from the `hikari` project (root `website/`) in a second Vercel account. Its generated name was `hikari-puce.vercel.app`; it is now also served at **`https://hikari-ai-companion.vercel.app`**, which the README and the GitHub repo's website link use. `hikari-companion.vercel.app` no longer updates.
- The old project's "Vercel – website" check fails with "Account is blocked" on every PR until that project is disconnected from the repo in the old account.

## 2026-12-10 — Her profile picture (DP) is a Settings choice (A)

- **What:** Settings → General → Profile picture. "Choose…" picks a PNG, JPEG or WebP (≤ 10 MB); "Reset" goes back to the active pack's `avatar.webp`, which is also the default. Chat (header and empty state) and Memories (the active character's avatar) show it. The tray has no avatar (it's the app icon), so nothing changes there; Studio's character list keeps each pack's own portrait, since those identify packs.
- **Storage:** `src-tauri/src/profile_photo.rs` copies the picked image into the app config dir as `profile-photo-<ms>.<ext>` (older ones deleted), so moving the original doesn't break it. `settings.json` records the name (`profilePhoto`); `model.ts` and the Rust side accept only that exact pattern, so a hand-edited settings file can't make the app read another path. Windows read the bytes over IPC (`profile_photo_read`) and show a blob URL, which keeps the asset-protocol scope limited to character packs. Other windows follow `settings://changed`.
- **"Use as WhatsApp DP":** runs `uv --directory <repo>/core run hikari-bridge --set-whatsapp-photo <image>` (the bridge from #97) with the stored photo, or with the active pack's `characters/<id>/avatar.webp` when none is set. The bridge isn't bundled, so this works only from a source checkout (dev builds find `core/` next to the crate) or with `HIKARI_CORE_DIR`; PATH gets `~/.local/bin`, `~/.cargo/bin` and Homebrew added, so uv and ffmpeg are found when the app is opened from Finder. The bridge's own error line (e.g. missing `HIKARI_WHATSAPP_APP_ID`) is shown as a toast. A plain `std::process::Command` was used rather than a shell-plugin scope, because the command needs a resolved repo path and no other window should be able to run it.
