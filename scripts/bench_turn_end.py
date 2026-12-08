#!/usr/bin/env python3
"""Measure Smart Turn score + simulated turn-end delay for WAV clips.

Usage:
  uv run --extra speech python scripts/bench_turn_end.py clips/*.wav

Expected clip naming (used as labels): <lang>-<kind>-<name>.wav
  lang: en|hi|hinglish
  kind: complete|cutoff

Outputs a markdown table with score and end delay before/after the Hinglish
weak-score language-gated rule.
"""

from __future__ import annotations

import argparse
import wave
from pathlib import Path

import numpy as np
from hikari_core.turns import EnergyVAD, SmartTurn, TurnDetector


def read_wav_16k(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        n = wf.getnframes()
        data = (
            np.frombuffer(wf.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
        )
    if sr != 16000:
        # simple resample
        x = np.linspace(0, len(data), int(len(data) * 16000 / sr), endpoint=False)
        data = np.interp(x, np.arange(len(data)), data).astype(np.float32)
    return data


def simulate(
    audio: np.ndarray, *, language: str | None, weak_languages: frozenset[str]
) -> tuple[float, float, str]:
    smart = SmartTurn()
    score = smart(audio)
    d = TurnDetector(
        vad=EnergyVAD(),
        is_complete=smart,
        language=language,
        weak_complete_languages=weak_languages,
    )
    events = []
    for i in range(0, len(audio), 320):
        events += d.feed(audio[i : i + 320])
    # feed trailing silence so detector can end
    for _ in range(int(2.0 * 16000 / 320)):
        events += d.feed(np.zeros(320, np.float32))
    end = next((e for e in events if e.kind == "turn_end"), None)
    delay_ms = end.silence_ms if end else float("nan")
    reason = end.reason if end else "none"
    return score, delay_ms, reason


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("clips", nargs="+", type=Path)
    args = ap.parse_args()

    print(
        "| clip | lang | kind | score | before delay ms | before reason | after delay ms | after reason |"
    )
    print("|---|---|---:|---:|---:|---|---:|---|")
    for path in args.clips:
        parts = path.stem.split("-")
        lang = parts[0] if parts else "unknown"
        kind = parts[1] if len(parts) > 1 else "unknown"
        audio = read_wav_16k(path)
        # before: main (no weak-score early end)
        score, before_ms, before_reason = simulate(
            audio, language=lang, weak_languages=frozenset()
        )
        # after: current rule (weak early-end only when hinglish language signal)
        score2, after_ms, after_reason = simulate(
            audio, language=lang, weak_languages=frozenset({"hinglish"})
        )
        assert abs(score - score2) < 1e-6
        print(
            f"| {path.name} | {lang} | {kind} | {score:.2f} | {before_ms:.0f} | {before_reason} | {after_ms:.0f} | {after_reason} |"
        )


if __name__ == "__main__":
    main()
