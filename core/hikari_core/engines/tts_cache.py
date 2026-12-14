"""Remember the audio of short chunks, so a reply's opening reaction is usually spoken with no TTS wait.

The system prompt asks every reply to open with a short reaction ("Oh, nice!" · "Arre haan!" · "अरे वाह!") and the
sentence splitter sends it to TTS on its own, so a turn's first chunk is the one the user waits on, and it is very
often one already heard. Kokoro and macOS `say` are deterministic for the same text and voice, so replaying the
earlier audio sounds exactly the same, and it saves ~0.55 s (Kokoro on an M2 CPU) on the turn's critical path.
Measured over 40 bench turns, 40% of first chunks were hits: first-chunk TTS went from 557 to 363 ms on average
(DECISIONS 2026-12-08).

Only short chunks are kept (whole sentences rarely repeat), in a small LRU, and a few common reactions are
synthesised at start-up.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict

from . import TTS, Speech

log = logging.getLogger("hikari.tts")

MAX_CHARS = 32  # a reaction, not a sentence
MAX_ENTRIES = 256  # ~1–2 s of 24 kHz float32 each: a few tens of MB at most

# Reactions the prompt itself suggests, and ones the local model opens with most (bench replies, 2026-12-07).
WARM_PHRASES = [
    # Opening words the splitter sends on their own (text/sentences.py: a one- or two-word reaction before a comma).
    "Oh,",
    "Aww,",
    "Ooh,",
    "Wow,",
    "Yay,",
    "Arre,",
    "Haan,",
    "Accha,",
    "अरे,",
    "अरे वाह,",
    "Oh, nice!",
    "Oh, got it!",
    "Oh, right!",
    "Oh, wow!",
    "Oh, sure thing!",
    "Oh, I'd love to help!",
    "Oh no!",
    "Hmm,",
    "Okay!",
    "Arre haan!",
    "Arre haan,",
    "Arre wah!",
    "Chalo chalo!",
    "Achha,",
    "अरे वाह!",
    "नमस्ते!",
    "अच्छा,",
]


class CachedTTS:
    def __init__(self, inner: TTS, max_chars: int = MAX_CHARS, max_entries: int = MAX_ENTRIES) -> None:
        self.inner = inner
        self.name = inner.name
        self.max_chars = max_chars
        self.max_entries = max_entries
        # (text, voice) -> (speech, the language it was requested with); the voice belongs in the key
        # because the same sentence spoken by two characters is two different clips (#132)
        self._cache: OrderedDict[tuple[str, str | None], tuple[Speech, str]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0

    def synthesize(self, text: str, language: str, voice: str | None = None) -> Speech:
        if len(text) > self.max_chars:
            return self.inner.synthesize(text, language, voice)
        # Key by the voice that will really speak: a pack voice the engine lacks falls back to the language default,
        # and must still hit the clips warmed at start-up with no voice requested.
        voice_for = getattr(self.inner, "voice_for", None)
        key = (text, voice_for(text, voice) if voice_for else voice)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                self.hits += 1
        if hit is not None:
            speech, asked = hit
            # An engine either echoes the requested language back or names the one it really spoke (Kokoro says
            # "hi" for Devanagari): keep that behaviour for a different request language.
            return _copy(speech, language if speech.language == asked else speech.language)
        speech = self.inner.synthesize(text, language, voice)
        if len(speech.samples):
            with self._lock:
                self._cache[key] = (_copy(speech, speech.language), language)
                while len(self._cache) > self.max_entries:
                    self._cache.popitem(last=False)
        return speech

    def warmup(self) -> None:
        inner = getattr(self.inner, "warmup", None)
        if inner:
            inner()
        for phrase in WARM_PHRASES:
            try:
                self.synthesize(phrase, "en")
            except Exception as e:  # noqa: BLE001 — a phrase the engine can't say is just not cached
                log.debug("tts cache warm-up skipped %r: %s", phrase, e)


def _copy(s: Speech, language: str) -> Speech:
    """A fresh Speech: the pipeline replaces samples/phonemes on the object it gets (trim_silence)."""
    return Speech(
        samples=s.samples.copy(),
        rate=s.rate,
        phonemes=[dict(p) for p in s.phonemes],
        phoneme_source=s.phoneme_source,
        language=language,
    )
