# Hikari — notes for Claude Code sessions

Native macOS anime AI companion. Two-person build: **A = Body & Desktop** (`apps/desktop/`, `characters/`), **B = Brain & Voice** (`core/`, `voices/`, `scripts/`). Stay in your role's folders; shared: `packages/protocol/`, `docs/`, `fixtures/`, this file, `DECISIONS.md` (PR reviewed by the other person). See `docs/ARCHITECTURE.md`, `docs/PLAN.md`, `docs/RESEARCH.md`.

## Setup

```bash
pnpm install                       # repo root (pnpm workspace)
pnpm -F desktop fetch:assets       # Live2D sample models; add --sdk <CubismSdkForWeb zip> for Cubism Core
cd core && uv sync --extra speech  # Python core (uv installs Python 3.12); then:
uv run python ../scripts/fetch_models.py   # Hima-ASR + Whisper + Kokoro weights, `ollama pull qwen3.5:4b` (needs Ollama)
```

Rust via rustup (`source ~/.cargo/env`). Python via [uv](https://docs.astral.sh/uv/). Cubism Core must come from the official SDK zip the user downloads (licence acceptance) — never commit it or any model weights (Whisper/Kokoro/Ollama weights live in the HF cache and Ollama's store).

## Commands

| What | Command |
|---|---|
| Run app (dev) | `pnpm dev` (= `pnpm -F desktop tauri dev`) |
| Typecheck / lint / test (frontend) | `pnpm -F desktop typecheck` · `pnpm -F desktop lint` · `pnpm -F desktop test` |
| Rust lint | `cd apps/desktop/src-tauri && cargo clippy` |
| Regenerate protocol types | `pnpm gen:protocol` (CI: `pnpm check:protocol`) |
| Bundle `.app`/`.dmg` (self-contained: the core's Python runtime goes in `Resources/hikari-core/`) | `pnpm build` (= `scripts/build_core_runtime.sh` → `build/core-runtime/`, then `tauri build`); `pnpm build:app-only` skips the core (the app then needs the repo + uv) |
| A/V sync regression (audible, ~6 s) | `pnpm -F desktop avsync` (exit 0 = within ±40 ms; add `--mic` to measure with the microphone/loopback) |
| Audit Live2D packs against Cubism standards (needs Cubism Core) | `pnpm -F desktop audit:models [-v] [id…]` (exit 1 on errors; also runs in `test`) |
| Fix known rig defects, non-destructive (originals → `characters/<id>/source/original-model/`) | `pnpm -F desktop fix:models [--dry] [id…]`, then `node apps/desktop/scripts/sync-packs.mjs` |
| Build an Iki character from a reference picture | see `docs/IKI.md` (scripts in `apps/desktop/dev/iki-pipeline/`, needs `IKI_REPO`) |
| Run the core (B): STT → LLM → TTS on `ws://127.0.0.1:8765/ws` | `pnpm core` (= `cd core && uv run hikari-core`); `--engines say` (no Kokoro) · `--engines mock` (no models) · `--llm-provider groq` — see `core/README.md` |
| Chat with her from your phone: WhatsApp (Cloud API webhook) / Telegram (long polling) (B) | `pnpm bridge` (= `cd core && uv run hikari-bridge`), core running; tokens + allowlists in `core/.env` (see `core/env.example`); setup in `core/README.md` "Messaging bridge" |
| Run the core and phone bridge at login (macOS LaunchAgents, B) | `./scripts/hikari-service.sh install` (also `status`, `logs`, `restart`, `uninstall`); bridge reads `core/.env`, never the plists — see `core/README.md` "Run at login" |
| Core tests / lint / generated models (B) | `cd core && uv run pytest` · `uv run ruff check .` · `uv run python ../scripts/gen_protocol.py [--check]` (Pydantic from the schema) |
| Fake core for the app (dev stand-in, no models) | `pnpm -F desktop fake-core` (echoes your voice; `console --say` makes Hikari speak via macOS `say`) |
| Talk to the core without the app (B) | `pnpm -F desktop console [--say "…" \| --wav f.wav]` — see `apps/desktop/dev/protocol-console/README.md` |
| Turn latency per stage, on this Mac (B) | `cd core && uv run python ../scripts/bench_pipeline.py [--runs 3] [core flags…]` ("audible" = in-core time + `--output-latency-ms`, default 160 ms Bluetooth; target ≤ 1.2 s) |

## Conventions

- Protocol changes: edit `packages/protocol/schema/protocol.schema.json`, bump `x-protocolVersion` + `Envelope.v` const, regenerate both sides (`pnpm gen:protocol` and `scripts/gen_protocol.py`), PR touching both sides.
- Dev without core: double-click Hikari or release ⌥Space with no core running → in-browser mock turn (`src/dev/mockReplay.ts`).
- Core WebSocket: `ws://127.0.0.1:8765/ws`. UI sends `turn.end {reason: "push_to_talk"}` on ⌥Space release.
- Dev mic mode override: `VITE_MIC_MODE=open pnpm dev` (always-listening).
- Record decisions/assumptions in `DECISIONS.md`; asset terms in `docs/LICENSES.md`.
