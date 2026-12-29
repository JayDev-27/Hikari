"""Cheap script-based language guess for a piece of text (protocol `Language`)."""

from __future__ import annotations

import re
import unicodedata

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")
# Frequent romanised Hindi words: enough to tell Hinglish from English in short replies.
_HINGLISH = frozenset(
    "hai hain kya nahi nahin haan acha accha achha theek thik kaise kaisa kaisi tum tumhara tumhe mujhe mera "
    "meri aap yaar kuch bahut bohot abhi aaj kal chalo karo karna kar raha rahi hoon hu matlab "
    "bilkul sach ekdum arre arey bas phir jaldi kyun kyu kaun kab kahan woh wo yeh ye".split()
)
# Also valid English words: count them only when another Hinglish word is present.
_HINGLISH_OR_ENGLISH = frozenset({"main", "hum"})


def guess_language(text: str) -> str:
    deva = len(_DEVANAGARI.findall(text))
    latin = len(_LATIN.findall(text))
    if deva == 0 and latin == 0:
        return "unknown"
    if deva >= latin:
        return "hi"
    words = re.findall(r"[a-z]+", text.lower())
    strong = sum(w in _HINGLISH for w in words)
    hits = strong + sum(w in _HINGLISH_OR_ENGLISH for w in words)
    if words and strong > 0 and hits / len(words) >= 0.2:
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
    """Drop words containing letters from a non-Latin script (for an English-tagged transcript). Accented Latin
    letters are Latin: "café", "naïve" and "Beyoncé" stay."""
    return " ".join(w for w in text.split() if not any(_non_latin_letter(c) for c in w))


def _non_latin_letter(c: str) -> bool:
    return c.isalpha() and not unicodedata.name(c, "").startswith("LATIN")


def has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI.search(text))
