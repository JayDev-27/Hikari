"""Kokoro-82M TTS (Apache-2.0; RESEARCH: the licensed Lite fallback while Hima TTS has no licence).

Kokoro predicts a duration for every input phoneme (`pred_dur`, in 25 ms frames at 24 kHz), so the
core can send exact phoneme timings with each chunk (`phonemeSource: "tts"`) and the app's
lip-sync needs no aligner.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import warnings

import numpy as np
from kokoro import KPipeline  # ImportError here = speech extra not installed

from ..audio import TTS_RATE, loudness_phonemes
from ..text.language import has_devanagari
from . import Speech
from .kokoro_timing import phoneme_timings

log = logging.getLogger("hikari.tts")

REPO = "hexgrad/Kokoro-82M"


class KokoroTTS:
    name = "kokoro"

    def __init__(self, voice_en: str, voice_hi: str, speed: float = 1.0, device: str = "cpu") -> None:
        self.voices = {"a": voice_en, "h": voice_hi}
        self.speed = speed
        # CPU by default: the local LLM already uses the GPU while sentences are synthesised.
        self.device = device
        if device == "cpu" and sys.platform == "darwin" and "OMP_NUM_THREADS" not in os.environ:
            # Leave cores for the renderer, audio callbacks and LLM while synthesizing.
            import torch

            torch.set_num_threads(min(torch.get_num_threads(), 4))
        self._pipelines: dict[str, KPipeline] = {}
        self._lock = threading.Lock()
        self.adapter: list[float] | None = None
        self.voice_revision = 0

    def _pipeline(self, lang: str) -> KPipeline:
        if lang not in self._pipelines:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                # All languages share one model (82M params); only the G2P front end differs.
                shared = next(iter(self._pipelines.values())).model if self._pipelines else True
                self._pipelines[lang] = KPipeline(lang_code=lang, repo_id=REPO, model=shared, device=self.device)
        return self._pipelines[lang]

    def unload(self) -> None:
        with self._lock:
            self._pipelines.clear()

    def warmup(self) -> None:
        self.synthesize("Hi.", "en")
        self.synthesize("नमस्ते।", "hi")

    def voice_for(self, text: str, voice: str | None) -> str:
        """The voice that really speaks `text`. A requested voice only counts when this engine has it loaded (pack
        voiceIds are Hima names, which no stock Kokoro voice matches); otherwise the per-language default (#132)."""
        return voice if voice in self.voices.values() else self.voices["h" if has_devanagari(text) else "a"]

    def select_adapter(self, weights: list[float] | None) -> None:
        if weights is not None and (
            len(weights) != 256 or not np.isfinite(weights).all() or max(map(abs, weights)) > 0.121
        ):
            raise ValueError("Invalid Kokoro voice parameters.")
        self.adapter = weights
        self.voice_revision += 1

    def training_audio(self, text: str, delta):
        """Kokoro 0.9 exposes inference with no_grad. Differentiate the same forward pass for the style only."""
        import torch

        lang = "h" if has_devanagari(text) else "a"
        with self._lock:
            pipe = self._pipeline(lang)
            model = pipe.model.requires_grad_(False)
            if lang == "a":
                _, tokens = pipe.g2p(text)
                _, ps, _ = next(pipe.en_tokenize(tokens))
            else:
                ps, _ = pipe.g2p(text)
            ids = torch.tensor([[0, *(model.vocab[c] for c in ps if c in model.vocab), 0]], device=model.device)
            ref = pipe.load_voice(self.voices[lang])[len(ps) - 1].cpu() + delta
            audio, _ = model.forward_with_tokens.__wrapped__(model, ids, ref.to(model.device), self.speed)
            return audio.cpu()

    def synthesize(self, text: str, language: str, voice: str | None = None) -> Speech:
        return self.render(text, language, self.adapter, voice)

    def render(self, text: str, language: str, weights: list[float] | None, voice: str | None = None) -> Speech:
        # Devanagari goes through the Hindi (espeak-ng) path; English and romanised Hinglish through misaki.
        lang = "h" if has_devanagari(text) else "a"
        chosen = self.voice_for(text, voice)
        if voice and chosen != voice:
            log.debug("kokoro has no voice %r loaded; using %r", voice, chosen)
        with self._lock:
            pipe = self._pipeline(lang)
            parts: list[np.ndarray] = []
            phonemes: list[dict] = []
            exact = True
            t_ms = 0.0
            spoken_voice = chosen
            if weights is not None:
                import torch

                spoken_voice = pipe.load_voice(chosen).cpu() + torch.tensor(weights)
            for r in pipe(text, voice=spoken_voice, speed=self.speed):
                if r.audio is None:
                    continue
                audio = r.audio.detach().cpu().numpy().astype(np.float32)
                try:
                    dur = [int(x) for x in r.output.pred_dur.tolist()]
                    # The model silently skips symbols missing from its vocab; drop them here too so
                    # durations line up with phonemes.
                    ps = "".join(c for c in r.phonemes if c in pipe.model.vocab)
                    phonemes += phoneme_timings(ps, dur, t_ms)
                except (ValueError, AttributeError) as e:
                    log.debug("kokoro timings unusable (%s); using loudness", e)
                    exact = False
                    phonemes += [
                        {**p, "start": p["start"] + t_ms, "end": p["end"] + t_ms}
                        for p in loudness_phonemes(audio, TTS_RATE)
                    ]
                parts.append(audio)
                t_ms += len(audio) / TTS_RATE * 1000
        samples = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        return Speech(
            samples=samples,
            rate=TTS_RATE,
            phonemes=phonemes,
            phoneme_source="tts" if exact else "aligner",
            language="hi" if lang == "h" else language,
        )
