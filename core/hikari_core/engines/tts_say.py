"""macOS `say` TTS: zero downloads, so the core speaks before any model is fetched.

No phoneme timings; lips follow loudness (same approach as the dev fake core).
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from ..audio import TTS_RATE, loudness_phonemes, read_wav, resample
from ..text.language import has_devanagari
from . import Speech


class SayTTS:
    name = "say"

    def __init__(self, voice_en: str, voice_hi: str) -> None:
        self.voice_en = voice_en
        self.voice_hi = voice_hi

    def synthesize(self, text: str, language: str) -> Speech:
        voice = self.voice_hi if has_devanagari(text) else self.voice_en
        with tempfile.TemporaryDirectory(prefix="hikari-say-") as tmp:
            out = Path(tmp) / "out.wav"
            subprocess.run(
                ["say", "-v", voice, "-o", str(out), "--file-format=WAVE", f"--data-format=LEI16@{TTS_RATE}", text],
                check=True,
                capture_output=True,
                timeout=30,
            )
            samples, rate = read_wav(out.read_bytes())
        samples = resample(samples, rate, TTS_RATE)
        return Speech(
            samples=samples,
            rate=TTS_RATE,
            phonemes=loudness_phonemes(samples, TTS_RATE),
            phoneme_source="aligner",
            language=language,
        )
