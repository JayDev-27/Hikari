"""Her mood: a slow emotional state under the per-sentence emotion cues (ARCHITECTURE: persona+memory+mood → LLM).

Mood is a point in valence (-1 unhappy … 1 happy) × arousal (0 drowsy … 1 excited), one per character:

- **Her own cues move it.** Every emotion she shows ([joy], [sorrow:0.4]…) pulls the mood towards that emotion's
  place, weighted by intensity: a run of happy replies leaves her in a good mood, one sad sentence barely moves it.
- **What the user says moves it a little:** kind or excited words lift it, sad or angry words lower it (a small
  English / Hindi / Hinglish word list, no model call: it runs on every message for free).
- **It fades back to her baseline** with a half-life of 20 minutes, and the baseline is sleepier late at night.

The mood reaches her in two ways, neither touching the cached prompt prefix:
1. a one-line note with the user's message when it's clearly away from neutral ("you're in a cheerful, lively mood");
2. `avatar.emotion` carries `valence`/`arousal`, and after each reply the app gets a soft resting expression that
   matches the mood (an emotion with no `seq`, at low intensity), so her face between replies isn't always blank.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

# Where each protocol emotion sits (valence, arousal), roughly after Russell's circumplex.
PLACES: dict[str, tuple[float, float]] = {
    "neutral": (0.0, 0.35),
    "joy": (0.8, 0.65),
    "fun": (0.7, 0.75),
    "teasing": (0.45, 0.6),
    "shy": (0.3, 0.5),
    "surprised": (0.1, 0.9),
    "thinking": (0.05, 0.3),
    "sleepy": (0.05, 0.05),
    "sorrow": (-0.7, 0.2),
    "angry": (-0.65, 0.85),
}

HALF_LIFE_S = 20 * 60
CUE_PULL = 0.18  # how far one full-intensity cue moves the mood towards its place
USER_PULL = 0.12
NOTE_AT = 0.25  # how far from her baseline the mood must move to be worth a note to the LLM
REST_AT = 0.12  # … and to show on her face between replies
REST_MAX = 0.35  # resting expression intensity at the strongest mood

_WORDS = re.compile(r"(?:\w|[ऀ-෿])+(?:'(?:\w|[ऀ-෿])+)*")
# word → (valence, arousal) nudges. Romanised Hindi as people type it, Devanagari, and English.
LEXICON: dict[str, tuple[float, float]] = {
    **dict.fromkeys(
        "love loved lovely thanks thank thankyou awesome amazing great wonderful happy glad yay nice cute sweet "
        "beautiful proud excited haha hahaha lol lmao wow congrats congratulations shukriya dhanyavad mast badhiya "
        "fantastic perfect brilliant yay hooray celebrate wah "
        "zabardast pyaar pyar pyari khush khushi accha acha achha sundar".split(),
        (0.6, 0.15),
    ),
    **dict.fromkeys("धन्यवाद शुक्रिया प्यार खुश ख़ुश अच्छा बढ़िया मस्त सुंदर".split(), (0.6, 0.15)),
    **dict.fromkeys(
        "sad sorry miss lonely tired cry crying hurt upset depressed alone bored sick udaas udas dukhi akela "
        "thak thaka thaki rona".split(),
        (-0.55, -0.15),
    ),
    **dict.fromkeys("उदास दुखी अकेला अकेली थका थकी रोना".split(), (-0.55, -0.15)),
    **dict.fromkeys(
        "angry hate stupid idiot annoying annoyed shut furious gussa naraz bakwas pagal".split(), (-0.6, 0.35)
    ),
    **dict.fromkeys("गुस्सा नाराज़ नाराज बकवास".split(), (-0.6, 0.35)),
    **dict.fromkeys("sleepy sleep goodnight gn neend".split(), (0.0, -0.4)),
}


NEGATIONS = frozenset("not no never dont don't isn't wasn't nahi nahin na mat नहीं ना मत".split())


def _is_negation(word: str) -> bool:
    return word in NEGATIONS or word.endswith("n't")


def sentiment(text: str) -> tuple[float, float] | None:
    """Weighted (valence, arousal) nudge of the words in a message, or None when nothing in it carries feeling.

    A negation just before or after a word flips it ("not happy", "khush nahi"), and unhappy words weigh double: in
    "I'm sad, my best friend moved away" the sadness is the message."""
    words = _WORDS.findall(text.lower().replace("’", "'"))
    hits: list[tuple[float, float, float]] = []
    for i, w in enumerate(words):
        if w not in LEXICON:
            continue
        v, a = LEXICON[w]
        if any(_is_negation(tok) for tok in words[max(0, i - 2) : i + 2]):
            v = -v * 0.8
        hits.append((v, a, 2.0 if v < 0 else 1.0))
    if not hits:
        return None
    total = sum(h[2] for h in hits)
    v = sum(h[0] * h[2] for h in hits) / total
    a = sum(h[1] * h[2] for h in hits) / total
    if "!" in text:
        a += 0.15
    return v, a


# Emotions that can be a mood. Teasing, shy, surprised and thinking are momentary expressions: a happy mood rests
# as joy, never as a frozen smirk.
MOOD_FACES = ("neutral", "joy", "fun", "sorrow", "angry", "sleepy")


_SURPRISE = re.compile(r"\b(wow|whoa|what|really|seriously|kidding|no way|oh my god|omg|arre|sach)\b|क्या|सच", re.I)


def infer_emotion(sentence: str, user_text: str = "") -> tuple[str, float] | None:
    """An emotion for a sentence the model gave no cue for, from its words (None when it carries no clear feeling).
    Intensities stay moderate: a guess shouldn't overplay. When the user is down and her sentence carries no clear
    feeling of its own, she looks sympathetic ("Arre nahi!" to "I'm so tired" is sympathy, not surprise)."""
    s = sentiment(sentence)
    bang = "!" in sentence
    if s is not None and s[0] >= 0.3:
        return ("fun" if bang and s[1] > 0.3 else "joy"), 0.55
    if s is not None and s[0] <= -0.3:
        return ("angry", 0.45) if s[1] > 0.2 else ("sorrow", 0.5)
    user = sentiment(user_text) if user_text else None
    if user is not None and user[0] <= -0.3:
        return "sorrow", 0.4
    if _SURPRISE.search(sentence) and (bang or "?" in sentence):
        return "surprised", 0.5
    if bang:
        return "joy", 0.4
    return None


def nearest(valence: float, arousal: float) -> tuple[str, float]:
    """The mood-like emotion closest to a mood, and the mood's distance from neutral (0 … ~1)."""
    name = min(MOOD_FACES, key=lambda n: (PLACES[n][0] - valence) ** 2 + (PLACES[n][1] - arousal) ** 2)
    n0 = PLACES["neutral"]
    return name, math.hypot(valence - n0[0], arousal - n0[1])


def describe(valence: float, arousal: float) -> str:
    feel = (
        "very happy"
        if valence > 0.55
        else "cheerful"
        if valence > 0.2
        else "upset"
        if valence < -0.45
        else "a bit low"
        if valence < -0.15
        else "calm"
    )
    energy = (
        "excited"
        if arousal > 0.7
        else "lively"
        if arousal > 0.5
        else "sleepy"
        if arousal < 0.15
        else ("quiet" if arousal < 0.28 else "")
    )
    return f"{feel}, {energy}" if energy else feel


@dataclass
class Mood:
    valence: float
    arousal: float
    at: float  # clock time of the last update


class MoodEngine:
    """One mood per character id; `clock` is wall time in seconds (tests pass their own)."""

    def __init__(self, baseline: tuple[float, float] = (0.25, 0.4), clock: Callable[[], float] = time.time) -> None:
        self.base = baseline
        self.clock = clock
        self.moods: dict[str, Mood] = {}
        self.user_down: dict[str, bool] = {}  # the user's last message was unhappy

    def baseline(self, now: float) -> tuple[float, float]:
        """Her resting point: a little sleepier from 23:00 to 06:00 local time."""
        hour = time.localtime(now).tm_hour
        v, a = self.base
        if hour >= 23 or hour < 6:
            a = max(0.1, a - 0.2)
        return v, a

    def get(self, char_id: str) -> Mood:
        """The mood now, faded towards the baseline for the time since it last changed."""
        now = self.clock()
        bv, ba = self.baseline(now)
        m = self.moods.get(char_id)
        if m is None:
            m = self.moods[char_id] = Mood(bv, ba, now)
            return m
        keep = 0.5 ** (max(0.0, now - m.at) / HALF_LIFE_S)
        m.valence = bv + (m.valence - bv) * keep
        m.arousal = ba + (m.arousal - ba) * keep
        m.at = now
        return m

    def _pull(self, char_id: str, target: tuple[float, float], weight: float) -> Mood:
        m = self.get(char_id)
        w = max(0.0, min(1.0, weight))
        m.valence = max(-1.0, min(1.0, m.valence + (target[0] - m.valence) * w))
        m.arousal = max(0.0, min(1.0, m.arousal + (target[1] - m.arousal) * w))
        return m

    def felt(self, char_id: str, emotion: str, intensity: float) -> Mood:
        """She showed an emotion (a cue in her reply)."""
        if emotion not in PLACES or emotion == "neutral":
            return self.get(char_id)
        return self._pull(char_id, PLACES[emotion], CUE_PULL * intensity)

    def heard(self, char_id: str, text: str) -> Mood:
        """The user said something; feelings in it rub off on her a little."""
        s = sentiment(text)
        self.user_down[char_id] = s is not None and s[0] <= -0.3
        if s is None:
            return self.get(char_id)
        m = self.get(char_id)
        target = (max(-1.0, min(1.0, m.valence + s[0])), max(0.0, min(1.0, m.arousal + s[1])))
        # Bad news moves her more than good news: a friend who just heard "I'm sad" doesn't stay bubbly.
        return self._pull(char_id, target, USER_PULL * (4 if self.user_down[char_id] else 2))

    def _shift(self, char_id: str) -> tuple[Mood, float]:
        """The mood and how far the conversation has moved it from her baseline (her normal self needs no note)."""
        m = self.get(char_id)
        bv, ba = self.baseline(m.at)
        return m, math.hypot(m.valence - bv, m.arousal - ba)

    def note(self, char_id: str) -> str | None:
        """A line for the LLM with the user's message when the conversation has clearly moved her mood."""
        m, shift = self._shift(char_id)
        if shift < NOTE_AT:
            return None
        return f"(Your mood right now: {describe(m.valence, m.arousal)}. Let it colour your tone, don't mention it.)"

    def resting(self, char_id: str) -> dict | None:
        """A soft `avatar.emotion` for between replies, or None while her mood is about her usual."""
        m, shift = self._shift(char_id)
        name, _ = nearest(m.valence, m.arousal)
        if self.user_down.get(char_id) and name in ("joy", "fun"):
            return None  # never a happy resting face right after the user said something sad
        if name == "neutral" or shift < REST_AT:
            return None
        return {
            "name": name,
            "intensity": round(min(REST_MAX, 0.12 + shift * 0.5), 2),
            "valence": round(m.valence, 2),
            "arousal": round(m.arousal, 2),
        }

    def colour(self, char_id: str, payload: dict) -> dict:
        """Add the mood's valence/arousal to an `avatar.emotion` payload."""
        m = self.get(char_id)
        return {**payload, "valence": round(m.valence, 2), "arousal": round(m.arousal, 2)}
