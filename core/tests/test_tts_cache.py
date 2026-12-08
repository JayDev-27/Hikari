import numpy as np

from hikari_core.engines import Speech
from hikari_core.engines.tts_cache import WARM_PHRASES, CachedTTS


class CountingTTS:
    name = "fake"

    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def synthesize(self, text: str, language: str) -> Speech:
        self.calls.append((text, language))
        spoken = "hi" if any("ऀ" <= c <= "ॿ" for c in text) else language  # like Kokoro
        return Speech(
            samples=np.full(240, len(self.calls), np.float32),
            rate=24000,
            phonemes=[{"p": "a", "start": 0.0, "end": 10.0}],
            phoneme_source="tts",
            language=spoken,
        )


def test_short_chunks_are_synthesised_once():
    inner = CountingTTS()
    tts = CachedTTS(inner)
    a = tts.synthesize("Oh, nice!", "en")
    b = tts.synthesize("Oh, nice!", "en")
    assert len(inner.calls) == 1 and tts.hits == 1
    assert np.array_equal(a.samples, b.samples) and b.phonemes == a.phonemes and b.phoneme_source == "tts"


def test_long_sentences_are_not_cached():
    inner = CountingTTS()
    tts = CachedTTS(inner)
    long = "This is a whole sentence that will rarely come back word for word."
    tts.synthesize(long, "en")
    tts.synthesize(long, "en")
    assert len(inner.calls) == 2


def test_a_hit_is_a_copy_the_pipeline_can_change():
    """The pipeline replaces samples and phonemes on the Speech it gets (trim_silence); the cache must not see it."""
    tts = CachedTTS(CountingTTS())
    first = tts.synthesize("Arre haan!", "hinglish")
    first.samples[:] = 0
    first.phonemes[0]["end"] = 999
    again = tts.synthesize("Arre haan!", "hinglish")
    assert again.samples[0] == 1 and again.phonemes[0]["end"] == 10.0


def test_language_label_follows_the_request_unless_the_engine_named_its_own():
    tts = CachedTTS(CountingTTS())
    tts.synthesize("Oh, nice!", "en")
    assert tts.synthesize("Oh, nice!", "hinglish").language == "hinglish"  # echoed: follows the new request
    tts.synthesize("अरे वाह!", "en")
    assert tts.synthesize("अरे वाह!", "hinglish").language == "hi"  # the engine said what it spoke


def test_lru_evicts_the_oldest():
    inner = CountingTTS()
    tts = CachedTTS(inner, max_entries=2)
    for t in ("a!", "b!", "a!", "c!"):  # "a!" was used again, so "b!" is the oldest
        tts.synthesize(t, "en")
    tts.synthesize("a!", "en")
    tts.synthesize("b!", "en")
    assert [t for t, _ in inner.calls] == ["a!", "b!", "c!", "b!"]


def test_warmup_fills_common_reactions_and_survives_failures():
    class Picky(CountingTTS):
        warmed = False

        def warmup(self):
            self.warmed = True

        def synthesize(self, text, language):
            if text == WARM_PHRASES[1]:
                raise RuntimeError("can't say that")
            return super().synthesize(text, language)

    inner = Picky()
    tts = CachedTTS(inner)
    tts.warmup()
    assert inner.warmed and len(inner.calls) == len(WARM_PHRASES) - 1
    tts.synthesize(WARM_PHRASES[0], "en")
    assert len(inner.calls) == len(WARM_PHRASES) - 1  # already cached
    assert all(len(p) <= tts.max_chars for p in WARM_PHRASES)


def test_real_engines_are_wrapped_unless_turned_off():
    from hikari_core.config import from_env_and_args
    from hikari_core.engines import build

    engines = build(from_env_and_args(["--engines", "say", "--stt", "whisper"]))
    assert isinstance(engines.tts, CachedTTS) and engines.tts.name == "say"
    engines = build(from_env_and_args(["--engines", "say", "--stt", "whisper", "--no-tts-cache"]))
    assert not isinstance(engines.tts, CachedTTS)
