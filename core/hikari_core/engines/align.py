"""Lightweight acoustic alignment for engines without phone timestamps.

eSpeak supplies the phone order. A monotonic duration model fits each phone to 10 ms
frames by energy and high-frequency content, allowing longer vowels and quiet closures.
Kokoro's native durations take precedence. No second neural model is loaded.
"""

import threading
from functools import lru_cache

import numpy as np

from ..audio import loudness_phonemes
from ..text.language import has_devanagari
from .espeak_path import ensure_short

_lock = threading.Lock()


@lru_cache(maxsize=2)
def _backend(lang):
    ensure_short()
    import espeakng_loader
    from phonemizer.backend import EspeakBackend
    from phonemizer.backend.espeak.wrapper import EspeakWrapper

    EspeakWrapper.set_library(espeakng_loader.get_library_path())
    EspeakWrapper.set_data_path(espeakng_loader.get_data_path())
    return EspeakBackend(lang, language_switch="remove-flags", with_stress=False)


def phones(text: str) -> list[str]:
    from phonemizer.separator import Separator

    with _lock:
        backend = _backend("hi" if has_devanagari(text) else "en-us")
        line = backend.phonemize([text], separator=Separator(phone=" ", word=" | "), strip=True)
    return line[0].split() if line else []


def align(tokens: list[str], samples: np.ndarray, rate: int) -> list[dict]:
    hop = max(1, rate // 100)
    if not tokens or len(samples) < hop or len(tokens) > 512:
        return []
    frames = np.pad(samples, (0, (-len(samples)) % hop)).reshape(-1, hop)
    rms = np.sqrt(np.mean(frames**2, axis=1))
    peak = float(rms.max())
    if peak < 1e-5:
        return []
    active = np.flatnonzero(rms > peak * 0.035)
    a, b = int(active[0]), int(active[-1]) + 1
    n = int(b - a)
    if n < len(tokens) or n > 4000:
        return []
    energy = np.sqrt(np.clip(rms[a:b] / max(1e-6, float(np.percentile(rms[a:b], 90))), 0, 1))
    crossing = np.mean(np.diff(np.signbit(frames[a:b]), axis=1), axis=1)
    hiss = np.minimum(1, crossing * 4)

    def target(p):
        if p == "|":
            return 0, 0, 0.3
        if p[0] in "aæɐəɜɚɪiˈuʊɑɒɔaeɛioʌɨ":
            return 0.87, 0.12, 1.8 if "ː" in p else 1.35
        if p[0] in "pbtdkɡʈɖ":
            return 0.25, 0.25, 0.7
        if p[0] in "sfʃʂθxh":
            return 0.45, 0.9, 0.95
        return 0.6, 0.2, 0.95

    specs = [target(t) for t in tokens]
    unit = n / sum(x[2] for x in specs)
    cost = np.full(n + 1, np.inf)
    cost[0] = 0
    back = np.zeros((len(tokens), n + 1), dtype=np.int16)
    for i, (level, noise, weight) in enumerate(specs):
        length = max(1, unit * weight)
        local = (energy - level) ** 2 + 0.28 * (hiss - noise) ** 2
        cumulative = np.r_[0, np.cumsum(local)]
        best = np.full(n + 1, np.inf)
        for count in range(1, min(n, int(3 * length + 7)) + 1):
            duration = 0.35 * (count - length) ** 2 / length
            score = cost[:-count] + duration + cumulative[count:] - cumulative[:-count]
            better = score < best[count:]
            back[i, count:][better] = count
            np.minimum(best[count:], score, out=best[count:])
        cost = best
    if not np.isfinite(cost[-1]):
        return []
    result = []
    end = n
    for i in reversed(range(len(tokens))):
        start = end - int(back[i, end])
        result.append(
            {
                "p": "sil" if tokens[i] == "|" else tokens[i],
                "start": round((a + start) * hop * 1000 / rate, 1),
                "end": round(min(len(samples), (a + end) * hop) * 1000 / rate, 1),
            }
        )
        end = start
    return list(reversed(result))


def aligned_phones(text: str, samples: np.ndarray, rate: int) -> list[dict]:
    try:
        result = align(phones(text), samples, rate)
        if result:
            return result
    except (ImportError, RuntimeError, ValueError, OSError):
        pass
    return loudness_phonemes(samples, rate)
