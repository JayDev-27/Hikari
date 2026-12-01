"""Speech-to-text with mlx-whisper (RESEARCH: the STT fallback; Hima-ASR is the research's primary pick).

`mlx_whisper.transcribe()` encodes the 30 s window twice for a short clip (once to detect the language, once to
decode) and adds timestamp/temperature-fallback work we don't need for one push-to-talk utterance. We call the
decoder directly with one encoder pass instead: same text, about half the time (≈1.4 s vs 2.7 s on an M2).
"""

from __future__ import annotations

import logging
import threading

import mlx.core as mx
import numpy as np
from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
from mlx_whisper.decoding import DecodingOptions, decode
from mlx_whisper.transcribe import ModelHolder

from ..audio import STT_RATE, resample
from ..text.language import guess_language
from . import Transcript

log = logging.getLogger("hikari.stt")

# Nudges Whisper toward the scripts we want: Hindi in Devanagari, English words in Latin letters, and the name.
_PROMPT = "Hi Hikari! Aaj kya plan hai? नमस्ते, आप कैसे हैं?"
DEFAULT_REPO = "mlx-community/whisper-large-v3-turbo-q4"
MAX_SECONDS = 30  # one push-to-talk utterance; longer audio keeps its last 30 s


class WhisperSTT:
    name = "mlx-whisper"

    def __init__(self, repo: str) -> None:
        self.repo = repo
        self._lock = threading.Lock()  # MLX models aren't meant for concurrent calls

    def _model(self):
        return ModelHolder.get_model(self.repo, mx.float16)

    def warmup(self) -> None:
        self.transcribe(np.zeros(STT_RATE, dtype=np.float32), STT_RATE)

    def transcribe(self, samples: np.ndarray, rate: int) -> Transcript:
        audio = resample(samples, rate, STT_RATE)[-MAX_SECONDS * STT_RATE:]
        with self._lock:
            model = self._model()
            mel = log_mel_spectrogram(audio, n_mels=model.dims.n_mels, padding=N_SAMPLES)
            mel = pad_or_trim(mel, N_FRAMES, axis=-2).astype(mx.float16)
            result = decode(model, mel, DecodingOptions(language=None, without_timestamps=True, fp16=True,
                                                         prompt=_PROMPT))
        if isinstance(result, list):
            result = result[0]
        text = " ".join(result.text.split())
        # Whisper hallucinates on near-silence ("Thank you."); trust its own no-speech estimate.
        if result.no_speech_prob > 0.6 and result.avg_logprob < -0.5:
            text = ""
        language = guess_language(text) if text else "unknown"
        if result.language == "hi" and language == "en":
            language = "hinglish"
        log.debug("whisper lang=%s → %s (no_speech %.2f): %r", result.language, language, result.no_speech_prob, text)
        return Transcript(text=text, language=language, confidence=round(float(np.exp(result.avg_logprob)), 3))
