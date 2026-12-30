"""macOS `say` TTS: zero downloads, so the core speaks before any model is fetched.

Estimate phoneme boundaries from text and waveform locally.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path

from ..audio import TTS_RATE, read_wav, resample
from ..text.language import has_devanagari
from . import Speech
from .align import aligned_phones

log = logging.getLogger("hikari.tts")


class SayTTS:
    name = "say"

    def __init__(self, voice_en: str, voice_hi: str) -> None:
        self.voice_en = voice_en
        self.voice_hi = voice_hi

    def voice_for(self, text: str, voice: str | None) -> str:
        """The voice that really speaks `text`: a requested voice counts only when it is one of the two configured
        `say` voices (pack voiceIds are Hima names); otherwise the per-language default (#132)."""
        if voice in (self.voice_en, self.voice_hi):
            return voice
        return self.voice_hi if has_devanagari(text) else self.voice_en

    def synthesize(self, text: str, language: str, voice: str | None = None) -> Speech:
        chosen = self.voice_for(text, voice)
        if voice and chosen != voice:
            log.debug("say has no voice %r here; using %r", voice, chosen)
        with tempfile.TemporaryDirectory(prefix="hikari-say-") as tmp:
            out = Path(tmp) / "out.wav"
            subprocess.run(
                [
                    "say",
                    "-v",
                    chosen,
                    "-o",
                    str(out),
                    "--file-format=WAVE",
                    f"--data-format=LEI16@{TTS_RATE}",
                    "--",
                    text,
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            samples, rate = read_wav(out.read_bytes())
        samples = resample(samples, rate, TTS_RATE)
        return Speech(
            samples=samples,
            rate=TTS_RATE,
            phonemes=aligned_phones(text, samples, TTS_RATE),
            phoneme_source="aligner",
            language=language,
        )
