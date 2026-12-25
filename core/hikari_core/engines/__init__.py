"""Speech and language engines behind small interfaces, so models can be swapped per profile.

Voice models trained elsewhere (e.g. Kaggle GPU fine-tunes, Voice Lab adapters) plug in as another
`TTS` implementation; engines without timestamps use the local phoneme aligner when available.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

log = logging.getLogger("hikari.engines")


@dataclass
class Transcript:
    text: str
    language: str = "unknown"  # protocol Language
    confidence: float | None = None


@dataclass
class Speech:
    samples: np.ndarray  # mono float32 at `rate`
    rate: int
    phonemes: list[dict] = field(default_factory=list)  # protocol Phoneme dicts, ms from chunk start
    phoneme_source: str = "none"  # tts | aligner | none
    language: str = "unknown"


class STT(Protocol):
    name: str

    def transcribe(self, samples: np.ndarray, rate: int) -> Transcript: ...


class LLM(Protocol):
    name: str
    model: str

    def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]: ...


class TTS(Protocol):
    name: str

    def synthesize(self, text: str, language: str, voice: str | None = None) -> Speech: ...


@dataclass
class Engines:
    stt: STT | None
    llm: LLM
    tts: TTS

    def describe(self) -> str:
        stt = self.stt.name if self.stt else "none"
        return f"stt={stt} llm={self.llm.name}:{self.llm.model} tts={self.tts.name}"


def build_stt(cfg) -> STT | None:
    """`--stt hima` (default): Hima-ASR, ~0.1 s per utterance. `--stt whisper`: mlx-whisper, ~1.4 s, any language."""
    if cfg.stt_provider != "local":
        from .cloud_speech import CloudSTT

        return CloudSTT(cfg.stt_provider, cfg.stt_model)
    order = ["hima", "whisper"] if cfg.stt == "hima" else ["whisper"]
    for name in order:
        try:
            if name == "hima":
                from .stt_hima import DEFAULT_REPO, HimaSTT

                return HimaSTT(cfg.stt_model or DEFAULT_REPO)
            from .stt_whisper import DEFAULT_REPO as WHISPER_REPO
            from .stt_whisper import WhisperSTT

            return WhisperSTT(cfg.stt_model if cfg.stt == "whisper" and cfg.stt_model else WHISPER_REPO)
        except ImportError as e:
            log.warning("%s speech-to-text unavailable (%s); install with `uv sync --extra speech`", name, e)
    return None


def build(cfg) -> Engines:  # cfg: Config (import cycle-free)
    from . import mock

    if cfg.engines == "mock":
        return Engines(stt=mock.MockSTT(), llm=mock.MockLLM(), tts=mock.MockTTS())

    from .llm import make_llm
    from .tts_say import SayTTS

    llm = make_llm(cfg)
    stt = build_stt(cfg)

    tts: TTS = SayTTS(cfg.say_voice_en, cfg.say_voice_hi)
    if cfg.tts_provider != "local":
        from .cloud_speech import CloudTTS

        tts = CloudTTS(cfg.tts_provider, cfg.speech_model)
    elif cfg.engines == "auto":
        try:
            from .espeak_path import ensure_short

            ensure_short()  # before kokoro imports misaki, which reads espeak-ng's data path once
            from .tts_kokoro import KokoroTTS

            tts = KokoroTTS(cfg.tts_voice_en, cfg.tts_voice_hi, cfg.tts_speed, cfg.tts_device)
        except ImportError as e:
            log.warning("Kokoro TTS unavailable (%s); using macOS say", e)
    from .tts_cache import CachedTTS

    return Engines(stt=stt, llm=llm, tts=CachedTTS(tts) if cfg.tts_cache else tts)
