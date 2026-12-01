"""Deterministic engines with no models: tests, CI, and a quick protocol check (`--engines mock`).

This is the M0 "mock server" from docs/PLAN.md: the full pipeline runs, only the models are fake.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import numpy as np

from ..audio import TTS_RATE
from . import Speech, Transcript

MOCK_REPLY = "[joy] Hi! <wave> It's really nice to hear your voice. [teasing:0.6] What are we doing today?"


class MockSTT:
    name = "mock"

    def transcribe(self, samples: np.ndarray, rate: int) -> Transcript:
        secs = len(samples) / rate
        return Transcript(text=f"(mock) {secs:.1f} seconds of speech", language="en", confidence=1.0)


class MockLLM:
    name = "mock"
    model = "echo"

    def __init__(self, reply: str = MOCK_REPLY, delay: float = 0.005) -> None:
        self.reply = reply
        self.delay = delay

    async def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        user = messages[-1]["content"] if messages else ""
        reply = self.reply
        if user.startswith("echo:"):
            reply = user[5:].strip()
        # small pieces, so tag/sentence splitting across tokens is exercised
        for i in range(0, len(reply), 4):
            await asyncio.sleep(self.delay)
            yield reply[i : i + 4]


class MockTTS:
    name = "mock"
    MS_PER_CHAR = 55

    def synthesize(self, text: str, language: str) -> Speech:
        dur_ms = max(200, len(text) * self.MS_PER_CHAR)
        n = int(TTS_RATE * dur_ms / 1000)
        t = np.arange(n) / TTS_RATE
        samples = (0.2 * np.sin(2 * np.pi * 220 * t) * np.abs(np.sin(2 * np.pi * 3 * t))).astype(np.float32)
        phonemes = []
        cycle = ["h", "a", "l", "o", "m", "i"]
        step = 80
        for k, start in enumerate(range(0, dur_ms - step + 1, step)):
            phonemes.append({"p": cycle[k % len(cycle)], "start": float(start), "end": float(start + step)})
        return Speech(samples=samples, rate=TTS_RATE, phonemes=phonemes, phoneme_source="tts", language=language)
