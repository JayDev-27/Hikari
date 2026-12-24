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
    "Oh!",
    "Oh, I see!",
    "Hey!",
    "Of course!",
    "Sure!",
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
    "Arre waah!",
    "Oh, wait a minute!",
    "Chalo chalo!",
    "Achha,",
    "अरे वाह!",
    "नमस्ते!",
    "अच्छा,",
    "Timer started.",
    "टाइमर शुरू हो गया।",
    "Time’s up!",
    "समय पूरा हो गया।",
    "How long from now?",
    "कितनी देर बाद?",
    "I can't check live weather.",
    "मौसम की ताज़ा जानकारी नहीं है।",
]


class CachedTTS:
    def __init__(self, inner: TTS, max_chars: int = MAX_CHARS, max_entries: int = MAX_ENTRIES) -> None:
        self.inner = inner
        self.name = inner.name
        self.max_chars = max_chars
        self.max_entries = max_entries
        # (text, resolved voice, language for remote engines) -> (speech, the language it was requested with);
        # the voice belongs in the key because the same sentence spoken by two characters is two different clips
        # (#132), and a remote engine may vary audio by language while a local one chooses its voice by script.
        # A Voice Lab adapter change bumps voice_revision, which clears the cache below.
        self._cache: OrderedDict[tuple[str, str | None, str], tuple[Speech, str]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self._revision = 0

    def synthesize(self, text: str, language: str, voice: str | None = None) -> Speech:
        if len(text) > self.max_chars:
            return self.inner.synthesize(text, language, voice)
        # Key by the voice that will really speak: a pack voice the engine lacks falls back to the language default,
        # and must still hit the clips warmed at start-up with no voice requested.
        voice_for = getattr(self.inner, "voice_for", None)
        resolved = voice_for(text, voice) if voice_for else voice
        key = (text, resolved, language if getattr(self.inner, "remote", False) else "")
        with self._lock:
            revision = getattr(self.inner, "voice_revision", 0)
            if revision != self._revision:
                self._cache.clear()
                self._revision = revision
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
                if revision != getattr(self.inner, "voice_revision", 0):
                    return speech
                self._cache[key] = (_copy(speech, speech.language), language)
                while len(self._cache) > self.max_entries:
                    self._cache.popitem(last=False)
        return speech

    def resize(self, limit: int) -> None:
        with self._lock:
            self.max_entries = limit
            while len(self._cache) > limit:
                self._cache.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def unload(self) -> None:
        self.clear()
        if release := getattr(self.inner, "unload", None):
            release()

    def warmup(self) -> None:
        if getattr(self.inner, "remote", False):
            return  # never send warmup phrases to a metered provider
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
