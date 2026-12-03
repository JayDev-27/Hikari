"""Cheap script-based language guess for a piece of text (protocol `Language`)."""

from __future__ import annotations

import re

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")
# Frequent romanised Hindi words: enough to tell Hinglish from English in short replies.
_HINGLISH = frozenset(
    "hai hain kya nahi nahin haan acha accha achha theek thik kaise kaisa kaisi tum tumhara tumhe mujhe mera "
    "meri main hum aap yaar kuch bahut bohot abhi aaj kal chalo karo karna kar raha rahi hoon hu matlab "
    "bilkul sach ekdum arre arey bas phir jaldi kyun kyu kaun kab kahan woh wo yeh ye".split()
)


def guess_language(text: str) -> str:
    deva = len(_DEVANAGARI.findall(text))
    latin = len(_LATIN.findall(text))
    if deva == 0 and latin == 0:
        return "unknown"
    if deva >= latin:
        return "hi"
    words = re.findall(r"[a-z]+", text.lower())
    if words and sum(w in _HINGLISH for w in words) / len(words) >= 0.2:
        return "hinglish"
    return "en"


def hima_language(tag_language: str | None | list[str | None], text: str) -> str:
    """Protocol Language from Hima-ASR's own tag(s) (`<hindi …>`, `<english …>`) and the text it wrote.

    A long utterance is decoded in 30 s windows, each with its own tag: pass them all. Any Hindi window makes the
    whole utterance Hindi, or Hinglish when the combined text also has Latin words (English windows included).
    """
    tags = [t for t in (tag_language if isinstance(tag_language, list) else [tag_language]) if t]
    if "hindi" in tags:
        return "hinglish" if _LATIN.search(text) else "hi"
    if tags and all(t == "english" for t in tags) and not _DEVANAGARI.search(text):
        return "en"
    return guess_language(text) if text else "unknown"


def strip_foreign_words(text: str) -> str:
    """Drop words that contain letters outside Latin a–z (for an English-tagged transcript)."""
    return " ".join(w for w in text.split() if not re.search(r"[^\W\d_a-zA-Z'’]", w))


def has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI.search(text))
