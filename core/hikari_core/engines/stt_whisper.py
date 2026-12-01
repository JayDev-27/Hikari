"""Speech-to-text with mlx-whisper (RESEARCH: the STT fallback; Hima-ASR becomes primary in M1)."""

from __future__ import annotations

import logging
import threading

import mlx_whisper  # noqa: F401  (ImportError here = speech extra not installed)
import numpy as np

from ..audio import STT_RATE, resample
from ..text.language import guess_language
from . import Transcript

log = logging.getLogger("hikari.stt")

# Nudges Whisper toward the scripts we want: Hindi in Devanagari, Hinglish in Latin letters.
_PROMPT = "Hi Hikari! Aaj kya plan hai? नमस्ते, आप कैसे हैं?"


class WhisperSTT:
    name = "mlx-whisper"

    def __init__(self, repo: str) -> None:
        self.repo = repo
        self._lock = threading.Lock()  # MLX models aren't meant for concurrent calls

    def warmup(self) -> None:
        self.transcribe(np.zeros(STT_RATE // 2, dtype=np.float32), STT_RATE)

    def transcribe(self, samples: np.ndarray, rate: int) -> Transcript:
        audio = resample(samples, rate, STT_RATE)
        with self._lock:
            r = mlx_whisper.transcribe(
                audio,
                path_or_hf_repo=self.repo,
                condition_on_previous_text=False,
                initial_prompt=_PROMPT,
                temperature=0.0,
                verbose=None,
            )
        text = " ".join(str(r.get("text", "")).split())
        lang = r.get("language")
        segments = r.get("segments") or []
        # Whisper hallucinates on near-silence; drop segments it thinks are not speech.
        if segments and all(s.get("no_speech_prob", 0) > 0.6 for s in segments):
            text = ""
        language = guess_language(text) if text else "unknown"
        if lang == "hi" and language == "en":
            language = "hinglish"
        log.debug("whisper lang=%s → %s: %r", lang, language, text)
        return Transcript(text=text, language=language)
