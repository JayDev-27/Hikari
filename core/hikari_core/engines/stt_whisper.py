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

from ..audio import STT_RATE, resample, split_windows
from ..text.language import hima_language
from . import Transcript

log = logging.getLogger("hikari.stt")

# Nudges Whisper toward the scripts we want: Hindi in Devanagari, English words in Latin letters, and the name.
_PROMPT = "Hi Hikari! Aaj kya plan hai? नमस्ते, आप कैसे हैं?"
DEFAULT_REPO = "mlx-community/whisper-large-v3-turbo-q4"
WINDOW_S = 30  # Whisper's fixed window; longer utterances are split (audio.split_windows) and joined


class WhisperSTT:
    name = "mlx-whisper"

    def __init__(self, repo: str) -> None:
        self.repo = repo
        self._lock = threading.Lock()  # MLX models aren't meant for concurrent calls

    def _model(self):
        return ModelHolder.get_model(self.repo, mx.float16)

    def unload(self) -> None:
        with self._lock:
            if ModelHolder.model_path == self.repo:
                ModelHolder.model = ModelHolder.model_path = None

    def warmup(self) -> None:
        self.transcribe(np.zeros(STT_RATE, dtype=np.float32), STT_RATE)

    def _decode(self, model, audio: np.ndarray):
        mel = log_mel_spectrogram(audio, n_mels=model.dims.n_mels, padding=N_SAMPLES)
        mel = pad_or_trim(mel, N_FRAMES, axis=-2).astype(mx.float16)
        result = decode(model, mel, DecodingOptions(language=None, without_timestamps=True, fp16=True, prompt=_PROMPT))
        return result[0] if isinstance(result, list) else result

    def transcribe(self, samples: np.ndarray, rate: int) -> Transcript:
        audio = resample(samples, rate, STT_RATE)
        with self._lock:
            model = self._model()
            results = [self._decode(model, piece) for piece in split_windows(audio, STT_RATE, WINDOW_S)]
        # Whisper hallucinates on near-silence ("Thank you."); drop windows its own no-speech estimate rejects.
        kept = [r for r in results if not (r.no_speech_prob > 0.6 and r.avg_logprob < -0.5)]
        text = " ".join(" ".join(r.text.split()) for r in kept).strip()
        # Every kept window's language counts (a long utterance can switch), mapped onto the same rule as Hima-ASR:
        # any Hindi window makes it hi, or hinglish when Latin words are present.
        whisper_lang = [{"hi": "hindi", "en": "english"}.get(r.language) for r in kept]
        language = hima_language(whisper_lang, text) if text else "unknown"
        confidence = round(float(np.exp(np.mean([r.avg_logprob for r in kept]))), 3) if kept else None
        log.debug("whisper %d window(s) lang=%s → %s: %r", len(results), whisper_lang, language, text)
        return Transcript(text=text, language=language, confidence=confidence)
