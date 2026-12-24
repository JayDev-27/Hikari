# Hikari WhatsApp Bot — Implementation Plan

Plan for connecting WhatsApp Mobile to Hikari running locally on macOS so you can message Hikari from anywhere, run local (`ollama`) or cloud (`groq`, `openrouter`, `openai`, `cerebras`, Gemini) LLMs, exchange voice notes, and trigger curated Mac actions.

---

## 1. Design Decisions (Agreed Scope)

| Decision | Choice | Rationale |
|---|---|---|
| **Scope** | Integrated with Hikari (`core/`) | Reuses Hikari's existing STT, LLM adapters, TTS, and character personas instead of duplicating an AI stack. |
| **WhatsApp transport** | Local WhatsApp Web bridge (`@whiskeysockets/baileys`) | Runs 100% locally on your Mac via QR pairing — no Meta Business account, no public domain, no ngrok/Cloudflare Tunnel. |
| **Account & chat setup** | Main WhatsApp via **"Message Yourself"** or a dedicated solo group | No second SIM needed. Strictly locked to one allowed JID + sent-message-ID loop guard so it never replies to friends or triggers itself. |
| **LLM backend** | Configurable via `hikari_core` (`ollama` default + cloud providers) | Uses `ollama` (`qwen3.5:4b`) locally by default and switches via flags/env/commands to `groq`, `cerebras`, `openrouter`, `openai`, or custom `--llm-base-url` endpoints. |
| **Mac access level** | Chat + curated allowlisted Mac tools | Safe bounded actions (Apple Notes/Reminders, system status, scoped workspace reads, preset scripts) with confirmation on state-changing actions — no arbitrary unrestricted shell execution. |
| **Media support** | Text + Voice notes | Decodes WhatsApp `.ogg` Opus voice notes to 16 kHz PCM for Hikari STT (`hima` / `whisper`), with optional Kokoro / `say` voice-note replies. |
| **Runtime & desktop coexistence** | Headless-friendly bridge + `launchd` daemon, silent on Mac speakers | Works even when the Tauri desktop app is closed, and does not play WhatsApp TTS audio out of your Mac speakers. |

---

## 2. End-to-End Architecture

```text
┌──────────────────────┐         WhatsApp Servers         ┌────────────────────────────────────────┐
│   WhatsApp Mobile    │ ◄──────────────────────────────► │  apps/whatsapp (Node/TS + Baileys)     │
│  ("Message Yourself" │   text / .ogg voice notes        │  - QR pairing & local auth store       │
│   or solo group)     │                                  │  - JID allowlist + msg-ID loop guard   │
└──────────────────────┘                                  │  - Slash commands (/model, /voice)     │
                                                          │  - ffmpeg (.ogg <-> PCM16)             │
                                                          └───────────────────┬────────────────────┘
                                                                              │ WebSocket
                                                                              │ ws://127.0.0.1:8766/ws
                                                                              ▼
                                                          ┌────────────────────────────────────────┐
                                                          │  core/ (hikari-core, headless)         │
                                                          │  - STT: Hima-ASR / mlx-whisper         │
                                                          │  - LLM: OllamaLLM / OpenAICompatLLM    │
                                                          │  - TTS: Kokoro / macOS say             │
                                                          │  - Allowlisted Mac tool runner         │
                                                          └────────────────────────────────────────┘
```

### Why port `8766` (or a private `whatsapp` client role)?

In `core/hikari_core/server.py`, `Hub.broadcast()` currently forwards turn outputs (`llm.token`, `tts.chunk`, `tts.end`) to **every `role: "ui"` client plus the requester**:

```python
targets = [c for c in self.clients.values() if c.role == "ui" or c is requester]
```

If the WhatsApp bridge connects to the desktop app's default port (`8765`), any open Tauri window (`role: "ui"`) would speak WhatsApp replies out loud on your Mac speakers.

**Recommended approach for Phase 1–2:**
- Run a dedicated headless `hikari-core` instance for WhatsApp on port **`8766`** (`uv --directory core run hikari-core --port 8766 ...`). Zero changes to the desktop app or `packages/protocol/schema/protocol.schema.json`.
- **Optional Phase 5 enhancement:** If you later want shared conversation history with the desktop app without playing audio on Mac speakers, add a `"whatsapp"` role (or `silent` turn flag) to `protocol.schema.json` (`Hello.role`) and `Hub.broadcast()` so `tts.chunk` targets only the WhatsApp requester.

---

## 3. Prerequisites

1. **Workspace & Runtime**
   - Node.js 20+ and `pnpm` (root `pnpm-workspace.yaml` already covers `apps/*`).
   - Python 3.12 via `uv` (`cd core && uv sync --extra speech`, then `uv run python ../scripts/fetch_models.py`).
   - `ffmpeg` (`brew install ffmpeg`) for converting WhatsApp Opus `.ogg` audio <-> PCM16.
2. **LLM Providers (`core/hikari_core/config.py`)**
   - **Local:** Ollama running on `http://127.0.0.1:11434` (`ollama pull qwen3.5:4b` or another local model).
   - **Cloud (optional):** `HIKARI_KEY_GROQ`, `HIKARI_KEY_OPENROUTER`, `HIKARI_KEY_OPENAI`, `HIKARI_KEY_CEREBRAS`, or a custom `--llm-base-url` + key (e.g. Gemini OpenAI-compatible endpoint).
3. **macOS Permissions & Power**
   - Mac must be awake and online to receive WhatsApp messages.
   - If using Apple Notes/Reminders via `osascript`, grant **Automation** permission once in macOS System Settings -> Privacy & Security.
4. **Operational Caveat**
   - `@whiskeysockets/baileys` implements the WhatsApp Web multi-device protocol (unofficial). Keep usage strictly personal (your own allowlisted self-chat/group, normal human message volume) and never commit `~/.hikari/whatsapp-auth` or session files.

---

## 4. Phased Implementation Steps

### Phase 1 — Scaffold `apps/whatsapp` & Text MVP
**Goal:** Send a text in WhatsApp Mobile and receive Hikari's LLM reply from your Mac.

1. Create `apps/whatsapp/` as a workspace package (`package.json`, `tsconfig.json`, `src/`):
   - Dependencies: `@whiskeysockets/baileys`, `ws`, `qrcode-terminal`, `pino`.
2. Implement `src/whatsapp.ts`:
   - Persist auth state outside the repo at `~/.hikari/whatsapp-auth` using `useMultiFileAuthState`.
   - Display pairing QR in terminal on first launch; auto-reconnect on transient socket drops.
3. Implement **strict message filtering & loop guard** in `src/guard.ts`:
   - Read `ALLOWED_JID` from config/env (or print discovered JIDs on first setup so you can pin your "Message Yourself" JID or solo group JID).
   - Ignore all messages where `remoteJid !== ALLOWED_JID`.
   - Maintain a bounded `sentMessageIds` `Set<string>` (with TTL) for every message sent by the bot; ignore incoming `messages.upsert` events matching those IDs so "Message Yourself" never loops.
   - Also support an optional prefix mode (e.g. only respond if text starts with `!h` or respond to everything in a dedicated solo group).
4. Implement `src/hikariClient.ts` speaking `packages/protocol/schema/protocol.schema.json` (`v: "0.2.0"`):
   - Connect to `ws://127.0.0.1:8766/ws` and send `hello` (`role: "console"`, `protocolVersion: "0.2.0"`).
   - Optionally send `character.select` on connect so Hikari uses your chosen character persona.
   - Serialize turns with a FIFO queue (`hub` processes one turn at a time): send `text.in { text }`, accumulate `llm.token` deltas (or clean sentence text from `tts.chunk`), and resolve on `turn.end`.
   - Reply in WhatsApp with the assembled text (chunking long replies cleanly if needed).
5. Add root script in `package.json`: `"whatsapp": "pnpm -F @hikari/whatsapp start"`.

**Exit criteria:** Messaging your "Message Yourself" chat from WhatsApp Mobile returns a reply generated by `hikari-core` (`ollama` or `groq`), with zero replies sent to any other contact.

---

### Phase 2 — WhatsApp Commands & Provider Switching
**Goal:** Control models, personas, and status directly from WhatsApp chat.

Handle local slash commands inside `apps/whatsapp` before forwarding to `hikari-core`:
- `/status` — shows active `hikari-core` connection state, LLM provider/model, voice mode, and Mac uptime/battery.
- `/model <provider> [model]` — switches provider (`ollama`, `groq`, `openrouter`, `openai`, etc.) by restarting/reconfiguring the local core process or sending a config switch (if added to `core/`).
- `/persona <id>` — sends `character.select` using character definitions from `characters/`.
- `/voice on | off` — toggles whether replies return as text or as a Hikari voice note.
- `/help` — lists available bot commands.

**Exit criteria:** You can switch between local Ollama and a cloud provider (e.g. Groq) from your phone without touching the Mac terminal.

---

### Phase 3 — Voice Notes (STT Input + Optional Kokoro Voice Replies)
**Goal:** Send a WhatsApp voice note and have Hikari transcribe, think, and reply in text or voice.

1. **Incoming voice note (`ptt` / `audioMessage`):**
   - Download the `.ogg` (Opus) media buffer via Baileys `downloadMediaMessage`.
   - Convert to 16 kHz mono `pcm_s16le` via `ffmpeg` (`-f s16le -acodec pcm_s16le -ac 1 -ar 16000`).
   - Stream base64 chunks to `hikari-core` as `audio.in.chunk` (`seq`, `sampleRate: 16000`, `encoding: "pcm_s16le"`, `pushToTalk: true`), followed by `turn.end { reason: "push_to_talk" }`.
   - `hikari-core` runs Hima-ASR / Whisper automatically (`stt.final`) and generates the reply.
2. **Outgoing voice reply (when `/voice on` or triggered by voice):**
   - Collect `tts.chunk` base64 PCM frames (`sampleRate`, `encoding`) during the turn until `tts.end` / `turn.end`.
   - Concatenate PCM and encode via `ffmpeg` to `.ogg` Opus (`-c:a libopus -b:a 32k`).
   - Send back to WhatsApp with `{ audio: oggBuffer, mimetype: "audio/ogg; codecs=opus", ptt: true }`.
   - Note: For text-only mode (`/voice off`), consider passing `--engines say` or skipping TTS synthesis in `hikari-core` if latency/CPU matters on battery.

**Exit criteria:** Sending a voice note from WhatsApp Mobile produces an accurate transcription + reply (text or Kokoro `.ogg` voice note) with no audio played on Mac speakers.

---

### Phase 4 — Curated Mac Tools (Safe Allowlist)
**Goal:** Let Hikari "process stuff on your Mac" safely from WhatsApp.

Note: `protocol.schema.json` already defines `tool.request`, `tool.confirm`, and `tool.result`, though `core/hikari_core/server.py` does not handle tool execution yet.

1. **Define an allowlisted tool registry** (either inside `core/hikari_core/tools/` or a lightweight executor called by the bridge):
   - **Read-only tools (auto-run):**
     - `mac_status`: battery, thermal/CPU, disk space, running Hikari status.
     - `read_workspace_file`: read/search files strictly inside an allowlisted directory (e.g. `~/Projects/Hikari` or `~/Documents/Notes`, blocking `.env`, `~/.ssh`, Keychain, auth dirs).
     - `list_reminders` / `search_notes`: read Apple Reminders / Apple Notes via `osascript`.
   - **State-changing tools (require WhatsApp confirmation):**
     - `add_reminder` / `create_note`: asks `"Create reminder 'Buy milk' at 6pm? Reply YES to confirm"` and expires after 60s if unconfirmed.
     - `run_preset_script`: executes only named entries from a local allowlist config (never arbitrary LLM-generated shell strings).
2. **Audit log:** Append every tool invocation and confirmation decision to `~/.hikari/logs/whatsapp-tools.jsonl`.

**Exit criteria:** Asking Hikari over WhatsApp to summarize a file in an allowed folder or add an Apple Reminder works reliably, while arbitrary shell/path access outside the allowlist is rejected.

---

### Phase 5 — Background `launchd` Daemon & Reliability
**Goal:** Run automatically at login, survive crashes/sleep-wake, and stay easy to manage.

1. Create a small supervisor script `scripts/whatsapp-daemon.sh` (or two `~/Library/LaunchAgents/*.plist` files):
   - `com.hikari.core.whatsapp.plist` — runs `uv --directory core run hikari-core --port 8766` with `KeepAlive: true`, `RunAtLoad: true`, stdout/stderr to `~/Library/Logs/hikari-whatsapp-core.log`.
   - `com.hikari.whatsapp.plist` — runs `apps/whatsapp` connecting to `ws://127.0.0.1:8766/ws` with `KeepAlive: true`, `RunAtLoad: true`, logs to `~/Library/Logs/hikari-whatsapp-bridge.log`.
2. **Sleep / Wi-Fi reconnect handling:**
   - In `apps/whatsapp`, handle `connection.update` disconnects and macOS wake transitions cleanly with exponential backoff reconnect.
   - Optional: enable `caffeinate -s` only while plugged into AC power if you want the Mac to stay reachable when away from your desk.
3. **Management helper:** Add `scripts/whatsapp-service.sh` (`install`, `uninstall`, `status`, `logs`, `restart`).

---

## 5. Verification Checklist

- [ ] **Isolation:** Send a message from another WhatsApp chat -> bot ignores it completely.
- [ ] **Loop safety:** Send a message in "Message Yourself" -> bot replies once and ignores its own sent message ID.
- [ ] **Local & cloud LLM:** Verify `/model ollama` (`qwen3.5:4b`) and `/model groq` both reply cleanly within expected latency.
- [ ] **Silent Mac speakers:** Confirm no audio plays on Mac speakers when desktop Tauri app is closed (and when open, if using port `8766`).
- [ ] **Voice round-trip:** Send an `.ogg` WhatsApp voice note -> Hima-ASR/Whisper transcribes it and replies in text and/or `.ogg` voice note.
- [ ] **Tool safety:** Confirm allowlisted tools run, blocked paths (e.g. `~/.ssh`) fail closed, and write actions require explicit `YES` confirmation.
- [ ] **Sleep/wake recovery:** Put Mac to sleep for 2 minutes, wake it, and verify `apps/whatsapp` reconnects automatically and processes queued messages.
