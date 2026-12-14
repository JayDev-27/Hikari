#!/usr/bin/env python3
"""Measure the core's turn latency, stage by stage, on this Mac (docs/PLAN.md M1: real voice turn < 1.2 s).

    uv --directory core run python ../scripts/bench_pipeline.py [--runs 3] [--json out.json] [core flags…]

Runs the real turn pipeline (core/hikari_core/pipeline.py) in-process with the same engines `hikari-core` would use;
any core flag works (`--engines say`, `--llm-provider groq`, `--stt-model …`, `--tts-device mps`). Voice cases are
made with macOS `say` (English, Hindi, and Hinglish with English words), so no recordings are needed.

Each turn gets a production-sized prompt: a real character's persona.md (`--character`, default hiyori) and a full
conversation history (`--history`, default 12 exchanges = the core's maximum), like `Hub.start_turn` builds once a
conversation is under way. Each call adds one new exchange, as in a long real conversation, and the history window is
chosen exactly as `Hub.start_turn` chooses it (`prompt.cache_window`: append-only, jumping forward every few turns),
so the LLM's prompt cache hits and misses as it would in the app. Between turns (untimed) the next prompt's prefix is
primed, as `Hub.prime_llm` does while her reply plays; `--no-prime` skips that. No call replays an earlier prompt.
`--character none --history 0` measures a first turn with no persona.

Columns (ms since end of speech / end of typing):
  stt        speech-to-text finished (voice turns only)
  llm_first  first LLM token
  sentence   first sentence ready for TTS
  first_chunk  first tts.chunk sent
  in_core    first_chunk + the chunk's leading silence: when her voice would start if playback were instant
  audible    in_core + --output-latency-ms: when the user hears her. The 1.2 s target is checked against this.
             The default, 160 ms, is the output latency measured with Bluetooth headphones on an M2
             (docs/PLAN.md, `pnpm -F desktop avsync`). WebSocket delivery and WebAudio scheduling (a few ms)
             are not included. Pass your own measurement (built-in speakers are usually far lower).
  total      tts.end
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from hikari_core.audio import decode_pcm, leading_silence_ms, read_wav
from hikari_core.config import from_env_and_args
from hikari_core.engines import build
from hikari_core.pipeline import Turn
from hikari_core.prompt import cache_window, system_prompt

TARGET_MS = 1200
VOICE = [  # (name, say voice, text)
    ("voice-en", "Samantha", "Hi Hikari, can you remind me about the meeting tomorrow at ten?"),
    ("voice-hi", "Lekha", "नमस्ते हिकारी, आज मौसम कैसा है?"),
    ("voice-hinglish", "Lekha", "यार, कल मेरी meeting है, मुझे reminder चाहिए।"),
]
TEXT = [
    ("text-en", "What should I cook for dinner tonight?"),
    ("text-hinglish", "Aaj ka plan kya hai yaar?"),
]
COLUMNS = ["stt", "llm_first", "sentence", "first_chunk", "in_core", "audible", "total"]
DEFAULT_OUTPUT_LATENCY_MS = 160
REPO = Path(__file__).resolve().parent.parent
# Typical earlier exchanges (short spoken lines, mixed languages), cycled to fill the history.
HISTORY = [
    ("Good morning! I slept really badly last night.", "Oh no, that sounds rough. Was it the noise again, or were "
     "you up thinking about work? Maybe a short walk later would help."),
    ("Kal office mein bahut kaam tha yaar.", "Arre, sach mein? Thoda break lo aaj, chai pi lo. Batao, kaunsa kaam "
     "sabse zyada pareshan kar raha hai?"),
    ("Can you remind me to call my mom this evening?", "Of course! I'll nudge you around seven. Tell her I said hi, "
     "okay?"),
    ("आज मौसम बहुत अच्छा है।", "हाँ, बिल्कुल! थोड़ी देर बाहर बैठ जाओ, धूप अच्छी लगेगी।"),
]


def say_clip(voice: str, text: str, out: Path) -> tuple:
    subprocess.run(["say", "-v", voice, "-o", str(out), "--file-format=WAVE", "--data-format=LEI16@16000", text],
                   check=True, capture_output=True)
    return read_wav(out.read_bytes())


class Timed:
    """Wraps an engine method and records (start, end) of each call relative to the turn's t0."""

    def __init__(self, fn):
        self.fn = fn
        self.calls: list[tuple[float, float]] = []
        self.t0 = 0.0

    def __call__(self, *a, **kw):
        s = time.monotonic()
        try:
            return self.fn(*a, **kw)
        finally:
            self.calls.append(((s - self.t0) * 1000, (time.monotonic() - self.t0) * 1000))


def default_language(character: str) -> str | None:
    """The pack's defaultLanguage, which the app sends with character.select (it shapes the prompt and the hints)."""
    if character == "none":
        return None
    return json.loads((REPO / "characters" / character / "character.json").read_text()).get("defaultLanguage")


def prompt_messages(character: str, history: int, history_turns: int) -> list[dict[str, str]]:
    """System prompt + history shaped like Hub.start_turn's (it keeps the last 2 * history_turns messages)."""
    persona, name, language = "", "Hikari", None
    if character != "none":
        persona = (REPO / "characters" / character / "persona.md").read_text()
        name = character.replace("-", " ").title()
        language = default_language(character)
    msgs: list[dict[str, str]] = [{"role": "system", "content": system_prompt(persona, name, language)}]
    for i in range(min(history, history_turns)):
        user, her = HISTORY[i % len(HISTORY)]
        msgs += [{"role": "user", "content": user}, {"role": "assistant", "content": her}]
    return msgs


def rolling_history(history: list[dict[str, str]], n: int, cap: int) -> list[dict[str, str]]:
    """Append exchange `n` to the stored history, keeping as much as the hub stores (Hub._remember: 4 * cap)."""
    new = [{"role": "user", "content": f"Quick one, number {n}: did you like the movie?"},
           {"role": "assistant", "content": f"Hmm, scene {n} was my favourite, honestly. What about you?"}]
    return [*history, *new][-4 * cap:]


async def run_case(engines, stt_t: Timed | None, tts_t: Timed, case: tuple, audio, messages: list,
                   context_budget: int | None = None, language: str | None = None) -> dict:
    events: list[tuple[float, str, dict]] = []
    t0 = time.monotonic()

    async def emit(type_: str, payload: dict) -> None:
        events.append(((time.monotonic() - t0) * 1000, type_, payload))

    for t in (stt_t, tts_t):
        if t:
            t.t0, t.calls = t0, []
    # The same context budget Hub.start_turn gives a turn, so history is trimmed exactly as in the app.
    turn = Turn(engines, emit, "bench", messages, context_budget=context_budget, default_language=language)
    turn.t0 = t0
    if audio is not None:
        await turn.run_audio(audio[0], audio[1], "push_to_talk")
    else:
        await turn.run_text(case[-1])

    def first(type_: str) -> float | None:
        return next((t for t, ty, _ in events if ty == type_), None)

    errors = [p for _, ty, p in events if ty == "error"]
    return {
        "case": case[0],
        "stt": stt_t.calls[0][1] if (audio is not None and stt_t and stt_t.calls) else None,
        "llm_first": first("llm.token"),
        "sentence": tts_t.calls[0][0] if tts_t.calls else None,
        "first_chunk": first("tts.chunk"),
        "total": first("tts.end"),
        "first_chunk_audio_ms": next((p.get("durationMs") for _, ty, p in events if ty == "tts.chunk"), None),
        "first_text": next((p["text"] for _, ty, p in events if ty == "tts.chunk"), None),
        "in_core": next((t + leading_silence_ms(decode_pcm(p["pcm"], p["encoding"]), p["sampleRate"])
                         for t, ty, p in events if ty == "tts.chunk"), None),
        "heard": next((p["text"] for _, ty, p in events if ty == "stt.final"), None),
        "reply": " ".join(p["text"] for _, ty, p in events if ty == "tts.chunk"),
        "error": errors[0]["message"] if errors else None,
    }


def fmt(v: float | None) -> str:
    return "—" if v is None else f"{v:,.0f}"


async def main() -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--json")
    ap.add_argument("--no-prime", action="store_true",
                    help="skip priming the next prompt between turns (the hub does it while her reply plays)")
    ap.add_argument("--only", nargs="*", help="case names to run, e.g. voice-en text-en")
    ap.add_argument("--character", default="hiyori", help="persona from characters/<id>/persona.md, or none")
    ap.add_argument("--history", type=int, default=12, help="earlier exchanges in the prompt (core keeps up to 12)")
    ap.add_argument("--output-latency-ms", type=float, default=DEFAULT_OUTPUT_LATENCY_MS,
                    help="the app's audio output latency, added to in_core for the audible column (default 160)")
    ap.add_argument("-h", "--help", action="store_true")
    ours, rest = ap.parse_known_args()
    if ours.help:
        print(__doc__)
        return 0
    cfg = from_env_and_args(rest)
    logging.basicConfig(level=cfg.log_level, format="%(name)s %(message)s")
    for noisy in ("httpx", "httpx2", "httpcore", "huggingface_hub", "phonemizer", "transformers", "torch", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    engines = build(cfg)
    print(f"engines: {engines.describe()}", file=sys.stderr)

    tts_t = Timed(engines.tts.synthesize)
    engines.tts.synthesize = tts_t  # type: ignore[method-assign]
    stt_t = None
    if engines.stt:
        stt_t = Timed(engines.stt.transcribe)
        engines.stt.transcribe = stt_t  # type: ignore[method-assign]

    print("warming up models…", file=sys.stderr)
    for eng in (engines.stt, engines.tts):
        warm = getattr(eng, "warmup", None)
        if warm:
            await asyncio.to_thread(warm)
    llm_warm = getattr(engines.llm, "warmup", None)
    if llm_warm:
        await llm_warm()
    messages = prompt_messages(ours.character, ours.history, cfg.history_turns)
    language = default_language(ours.character)
    prime = getattr(engines.llm, "prime", None)
    if prime:  # what the core does on character.select
        await prime(messages[0]["content"])

    cases: list[tuple[tuple, object]] = []
    with tempfile.TemporaryDirectory(prefix="hikari-bench-") as tmp:
        for case in VOICE:
            if engines.stt and (not ours.only or case[0] in ours.only):
                cases.append((case, say_clip(case[1], case[2], Path(tmp) / f"{case[0]}.wav")))
    cases += [(c, None) for c in TEXT if not ours.only or c[0] in ours.only]

    rows: list[dict] = []
    # Every call gets one new latest exchange, like a real conversation, where the previous turn is always new, and
    # the window sent is picked by prompt.cache_window as Hub.start_turn picks it (append-only between jumps). No call
    # replays an earlier prompt, including the unmeasured warm-up pass below.
    system_msg, rolling = messages[:1], list(messages[1:])
    anchor = rolling[0] if rolling else None
    budget = cfg.llm_num_ctx - cfg.llm_max_tokens  # as Hub.start_turn passes it
    call_no = 0

    def with_fresh_exchange() -> list[dict[str, str]]:
        nonlocal call_no, rolling, anchor
        call_no += 1
        if ours.history == 0:
            return system_msg  # a first turn, nothing earlier
        cap = min(ours.history, cfg.history_turns)
        rolling = rolling_history(rolling, call_no, cap)
        window, anchor = cache_window(rolling, anchor, 2 * cap, cap)
        return [*system_msg, *window]

    async def next_prompt() -> list[dict[str, str]]:
        msgs = with_fresh_exchange()
        if prime and not ours.no_prime:  # Hub.prime_llm primes the next prefix after every turn, untimed
            await prime(msgs[0]["content"], msgs[1:])
        return msgs

    # One unmeasured pass per case first: Ollama and Kokoro have per-shape warm-up costs.
    for case, audio in cases:
        await run_case(engines, stt_t, tts_t, case, audio, await next_prompt(), budget, language)
    for i in range(ours.runs):
        for case, audio in cases:
            r = await run_case(engines, stt_t, tts_t, case, audio, await next_prompt(), budget, language)
            r["audible"] = r["in_core"] + ours.output_latency_ms if r["in_core"] is not None else None
            r["run"] = i
            rows.append(r)
            print(f"  {r['case']:15s} run {i}: first chunk {fmt(r['first_chunk'])} ms"
                  + (f"  ERROR {r['error']}" if r["error"] else ""), file=sys.stderr)

    print(f"\nMedian of {ours.runs} runs (ms since end of input) — {engines.describe()}; "
          f"audible = in_core + {ours.output_latency_ms:.0f} ms output latency; prompt: persona {ours.character}, "
          f"{(len(messages) - 1) // 2} earlier exchanges\n")
    print("| case | " + " | ".join(COLUMNS) + " | first chunk audio | ≤ 1.2 s |")
    print("|---|" + "---:|" * len(COLUMNS) + "---:|:---:|")
    for case, _ in cases:
        rs = [r for r in rows if r["case"] == case[0] and not r["error"]]
        if not rs:
            print(f"| {case[0]} | " + " | ".join("err" for _ in COLUMNS) + " | | |")
            continue
        med = {c: (statistics.median(v) if (v := [r[c] for r in rs if r[c] is not None]) else None) for c in COLUMNS}
        audio_ms = statistics.median(r["first_chunk_audio_ms"] or 0 for r in rs)
        ok = med["audible"] is not None and med["audible"] <= TARGET_MS
        cells = " | ".join(fmt(med[c]) for c in COLUMNS)
        print(f"| {case[0]} | {cells} | {fmt(audio_ms)} | {'✓' if ok else '✗'} |")
    print()
    for case, _ in cases:
        r = next((r for r in rows if r["case"] == case[0]), None)
        if r:
            heard = f"heard {r['heard']!r} → " if r["heard"] else ""
            print(f"- {case[0]}: {heard}{r['reply'][:120]!r}")
    if ours.json:
        Path(ours.json).write_text(json.dumps({"engines": engines.describe(), "rows": rows}, ensure_ascii=False,
                                              indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
