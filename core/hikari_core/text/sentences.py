"""Incremental sentence splitting for streamed LLM text (English, Hindi, Hinglish).

Each finished sentence is sent to TTS as soon as it is complete, so the first audio
doesn't wait for the whole reply.
"""

from __future__ import annotations

import re

# Sentence end: . ! ? … or the Devanagari danda (।, ॥), optionally followed by closing quotes/brackets,
# then whitespace. A newline always ends a sentence.
_END = re.compile(r"""([.!?…।॥]+["'”’)\]]*)(\s+)|\n+""")
# Don't split after common abbreviations or a lone initial ("Dr. Rao", "J. K.").
_ABBREV = re.compile(r"(?:\b(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|e\.g|i\.e)|\b[A-Za-z])\.$", re.IGNORECASE)

MIN_CHARS = 2  # ignore fragments like "…" on their own
MAX_CHARS = 220  # very long sentences are cut at a comma/space so TTS starts sooner
# The first chunk of a reply is what the user waits for, and TTS time grows with its length, so it may end early:
# at a comma/dash after FIRST_SOFT_MIN chars, or at a word break once it passes FIRST_MAX_CHARS with no punctuation.
FIRST_SOFT_MIN = 10
FIRST_MAX_CHARS = 48
_SOFT = re.compile(r"[,;:]\s+|\s?[—–]\s?| - ")


class SentenceSplitter:
    def __init__(self, max_chars: int = MAX_CHARS, eager_first: bool = True) -> None:
        self.buf = ""
        self.max_chars = max_chars
        self.eager = eager_first

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out: list[str] = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            sentence, self.buf = self.buf[:cut].strip(), self.buf[cut:].lstrip()
            if len(sentence) >= MIN_CHARS:
                out.append(sentence)
                self.eager = False
        return out

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if len(rest) >= MIN_CHARS else []

    def _find_cut(self) -> int | None:
        for m in _END.finditer(self.buf):
            head = self.buf[: m.start() + len(m.group(1) or "")]
            if m.group(1) and m.group(1).startswith(".") and _ABBREV.search(head):
                continue
            return m.end()
        if self.eager:
            # A short unquoted reaction ending in a strong stop is already speakable. Don't
            # wait an extra decoding step for the first word of the following sentence.
            if (
                2 <= len(self.buf) <= 32
                and self.buf.endswith(("!", "।"))
                and not any(q in self.buf for q in ('"', "“", "‘", "(", "["))
            ):
                return len(self.buf)
            for m in _SOFT.finditer(self.buf):
                if m.end() >= len(self.buf):
                    continue
                # A one- or two-word opening reaction ("Oh," · "Aww," · "Arre haan," · "अरे,") is a chunk of its own:
                # it is usually already cached (tts_cache.WARM_PHRASES), so her voice starts at once while the rest
                # of the sentence is synthesised.
                # Only when the sentence clearly goes on (two more words and no end yet): "Oh, nice!" stays whole.
                reaction = (
                    m.group(0).startswith(",")
                    and self.buf[: m.start()].count(" ") <= 1
                    and len(self.buf[m.end() :].split(" ")) >= 3
                )
                if m.start() >= FIRST_SOFT_MIN or reaction:
                    return m.end()
            if len(self.buf) > FIRST_MAX_CHARS:
                i = self.buf.rfind(" ", 0, FIRST_MAX_CHARS)
                if i >= FIRST_MAX_CHARS // 2:
                    return i + 1
        if len(self.buf) > self.max_chars:
            window = self.buf[: self.max_chars]
            for sep in (", ", "; ", ": ", " — ", " "):
                i = window.rfind(sep)
                if i > self.max_chars // 3:
                    return i + len(sep)
            return self.max_chars
        return None
