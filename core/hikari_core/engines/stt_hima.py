"""Speech-to-text with Hima-ASR (research 03's pick for Hindi/Hinglish; ~0.1 s per utterance on an M2).

Model code: `vendor/hima_mlx.py`, trimmed from the model repo (Apache-2.0). Weights: `Prahaladha/hima-asr-mlx-4bit`
at a pinned revision. Their text decoder is a Gemma Model Derivative, so the Gemma Terms of Use and Prohibited Use
Policy apply (docs/LICENSES.md).

One pass of the audio encoder, then the text decoder: first with no language, so the model writes its own tag
(`<hindi native>`, `<english native>`, …). If the tag is Hindi, the decoder runs again on the same encoder output with
`<hindi mixed>`, which keeps English words in Latin letters ("मुझे reminder चाहिए"), the form the LLM reads best.
"""

from __future__ import annotations

import logging
import re
import threading

import numpy as np
from huggingface_hub import snapshot_download

from ..audio import STT_RATE, resample, split_windows
from ..text.language import hima_language, strip_foreign_words
from . import Transcript
from .vendor.hima_mlx import HimaMLX  # ImportError here = speech extra (mlx-lm) not installed

log = logging.getLogger("hikari.stt")

DEFAULT_REPO = "Prahaladha/hima-asr-mlx-4bit"
DEFAULT_REVISION = "d29cb7b2786e00f5c0fdcc9ae741181b3aca15ba"
# Only what the trimmed loader reads (not the decision head or the repo's own hima_mlx.py).
FILES = [
    "config.json",
    "model.safetensors",
    "mel_filters.npy",
    "tokenizer.json",
    "tokenizer_config.json",
    "preprocessor_config.json",
    "LICENSE",
    "NOTICE",
]
MAX_SECONDS = 30  # the model takes 1–30 s clips; longer utterances are split (audio.split_windows) and joined
_TAG = re.compile(r"^\s*<(\w+) (\w+)>")
_NON_LATIN = re.compile(r"[^\W\d_a-z']", re.UNICODE)  # any letter outside a–z (text is lowercased)
# On an English transcript, the model sometimes writes an unfamiliar name in another script ("hi சொல்லi" for
# "Hikari", from a VAD-cut clip). Forcing `<english native>` on the same audio gives the same output, so such words
# are dropped instead: the LLM copes with a missing name better than with Tamil letters.


class HimaSTT:
    name = "hima-asr"

    def __init__(self, repo: str = DEFAULT_REPO, revision: str | None = DEFAULT_REVISION) -> None:
        self.repo = repo
        self.revision = revision if repo == DEFAULT_REPO else None
        self._model: HimaMLX | None = None
        self._lock = threading.Lock()

    def _load(self) -> HimaMLX:
        if self._model is None:
            try:  # no network round trip when the weights are already in the cache
                path = snapshot_download(self.repo, revision=self.revision, allow_patterns=FILES, local_files_only=True)
            except Exception:  # noqa: BLE001 — not cached yet
                log.info("downloading %s (379 MB)…", self.repo)
                path = snapshot_download(self.repo, revision=self.revision, allow_patterns=FILES)
            self._model = HimaMLX(path)
        return self._model

    def unload(self) -> None:
        with self._lock:
            self._model = None

    def warmup(self) -> None:
        self.transcribe(np.zeros(STT_RATE, dtype=np.float32), STT_RATE)

    def _piece(self, m: HimaMLX, audio: np.ndarray) -> tuple[str, str | None]:
        frames = m.listen(audio)
        text, raw = m._write(frames)
        tag = _TAG.match(raw)
        tag_language = tag.group(1) if tag else None
        if tag_language == "hindi":
            text, _ = m._write(frames, "hi", "mixed")
        elif tag_language == "english" and _NON_LATIN.search(text):
            text = strip_foreign_words(text)
        return text, tag_language

    def transcribe(self, samples: np.ndarray, rate: int) -> Transcript:
        audio = resample(samples, rate, STT_RATE)
        with self._lock:
            m = self._load()
            pieces = [self._piece(m, p) for p in split_windows(audio, STT_RATE, MAX_SECONDS)]
        text = " ".join(t for t, _ in pieces if t)
        # Hima occasionally expands the app name after an English greeting. Leave ordinary names alone.
        text = re.sub(r"^(hi|hey|hello)(,? +)harikari\b", r"\1\2Hikari", text, flags=re.I)
        tag_language = [lang for t, lang in pieces if t]  # every window's tag: a long utterance can switch language
        language = hima_language(tag_language, text) if text else "unknown"
        log.debug("hima %d window(s) tag=%s → %s: %r", len(pieces), tag_language, language, text)
        return Transcript(text=text, language=language)
