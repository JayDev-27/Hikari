"""Streaming parser for the inline cue tags the system prompt asks the LLM to write.

    [joy]  [teasing:0.8]   → avatar.emotion (any protocol Emotion, optional intensity 0..1)
    <wave> <nod>           → avatar.gesture (any protocol GestureTag)

Either bracket style is accepted for either kind; unknown tags are dropped. Model "thinking"
blocks (<think>…</think>) and *stage directions* are removed so they're never spoken or shown.
Tags may arrive split across LLM tokens, so text after an unclosed `[`, `<` or `*` is held back
until it closes (or grows too long to be a tag, in which case it's passed through as text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import get_args

from ..protocol import Emotion, GestureTag

EMOTIONS: frozenset[str] = frozenset(get_args(Emotion.model_fields["root"].annotation))
GESTURES: frozenset[str] = frozenset(get_args(GestureTag.model_fields["root"].annotation))

# A tag is a short run of words in brackets ("[joy]", "[shy:0.6]", "[Mischievous smile]", "<twirls hair>").
_TAG = re.compile(r"^[\[<]\s*([a-z][a-z _'-]*?)\s*(?::\s*([0-9]*\.?[0-9]+))?\s*[\]>]$", re.IGNORECASE)
# Words small models use instead of the protocol names (checked word by word when the tag isn't exact).
ALIASES = {
    "happy": "joy",
    "smile": "joy",
    "smiles": "joy",
    "smiling": "joy",
    "excited": "joy",
    "cheerful": "joy",
    "playful": "fun",
    "giggle": "laugh",
    "giggles": "laugh",
    "laughs": "laugh",
    "laughing": "laugh",
    "chuckles": "laugh",
    "sad": "sorrow",
    "upset": "sorrow",
    "mad": "angry",
    "annoyed": "angry",
    "shocked": "surprised",
    "gasp": "surprised",
    "gasps": "surprised",
    "blush": "shy",
    "blushes": "shy",
    "blushing": "shy",
    "embarrassed": "shy",
    "tired": "sleepy",
    "yawn": "sleepy",
    "yawns": "sleepy",
    "hmm": "thinking",
    "ponders": "thinking",
    "mischievous": "teasing",
    "smirk": "teasing",
    "smirks": "teasing",
    "wink": "teasing",
    "winks": "teasing",
    "waves": "wave",
    "nods": "nod",
    "shrugs": "shrug",
    "bows": "bow",
    "claps": "clap",
    "points": "point",
    "pouts": "pout",
    "tilts": "head_tilt",
}
MAX_TAG = 32
MAX_ACTION = 80


@dataclass(frozen=True)
class Cue:
    kind: str  # "emotion" | "gesture"
    name: str
    intensity: float | None = None


def parse_tag(tag: str) -> Cue | None:
    m = _TAG.match(tag)
    if not m:
        return None
    words = re.split(r"[\s_-]+", m.group(1).lower().strip())
    value = float(m.group(2)) if m.group(2) else None
    if value is not None:
        value = max(0.0, min(1.0, value))
    for name in ["_".join(words), *words, *(ALIASES.get(w, "") for w in words)]:
        if name in EMOTIONS:
            return Cue("emotion", name, value)
        if name in GESTURES:
            return Cue("gesture", name, value)
    return None


class TagParser:
    """feed(delta) → list of str (clean text) and Cue items, in order."""

    def __init__(self) -> None:
        self.pending = ""
        self.in_think = False

    def feed(self, delta: str) -> list[str | Cue]:
        self.pending += delta
        return self._drain(final=False)

    def flush(self) -> list[str | Cue]:
        return self._drain(final=True)

    def _drain(self, final: bool) -> list[str | Cue]:
        out: list[str | Cue] = []
        s = self.pending
        text = ""
        i = 0
        while i < len(s):
            if self.in_think:
                end = s.find("</think>", i)
                if end < 0:
                    # keep a possible partial "</think" at the end
                    i = max(i, len(s) - len("</think>"))
                    break
                self.in_think = False
                i = end + len("</think>")
                continue
            ch = s[i]
            if ch in "[<":
                if s.startswith("<think>", i):
                    self.in_think = True
                    i += len("<think>")
                    continue
                close = "]" if ch == "[" else ">"
                end = s.find(close, i + 1)
                if end < 0:
                    if len(s) - i <= max(MAX_TAG, len("<think>")) and not final:
                        break  # wait for the rest of the tag
                    text += ch
                    i += 1
                    continue
                tag = s[i : end + 1]
                if end - i > MAX_TAG:
                    text += ch
                    i += 1
                    continue
                cue = parse_tag(tag)
                if cue:
                    if text:
                        out.append(text)
                        text = ""
                    out.append(cue)
                elif tag.lower().startswith(("</", "<|", "[/")) or _TAG.match(tag):
                    pass  # unknown word tag ("[sighs]", "<twirls hair>") or stray closing tag: drop it
                else:
                    text += tag  # brackets that aren't a tag, e.g. "[1, 2]" or "a < b > c" → keep
                i = end + 1
                continue
            if ch == "*":
                end = s.find("*", i + 1)
                if end < 0:
                    if len(s) - i <= MAX_ACTION and not final:
                        break
                    i += 1  # unmatched asterisk: drop just the asterisk
                    continue
                if end - i <= MAX_ACTION and "\n" not in s[i:end]:
                    i = end + 1  # *smiles* → removed
                    continue
                i += 1
                continue
            text += ch
            i += 1
        self.pending = s[i:] if not final else ""
        if final:
            self.in_think = False
        if text:
            out.append(text)
        return out
