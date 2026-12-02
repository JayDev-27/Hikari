"""System prompt: spoken-reply rules + cue-tag syntax + the active character's persona.md.

persona.md follows characters/PERSONA_FORMAT.md; it is passed through whole (unknown headings are fine).
"""

from __future__ import annotations

from .text.tags import EMOTIONS, GESTURES

PER_MESSAGE_TOKENS = 8  # chat-template overhead per message, generously
RESERVE_TOKENS = 64  # the per-turn language hint and the assistant header


def estimate_tokens(text: str) -> int:
    """A deliberately high token estimate (no tokenizer needed): ~3.5 Latin chars per token, while Devanagari and
    other scripts often take a token per one or two characters."""
    ascii_chars = sum(1 for c in text if ord(c) < 128)
    return int(ascii_chars / 3.5 + (len(text) - ascii_chars) / 1.2) + 1


def fit_history(system: str, history: list[dict[str, str]], user: str, budget: int) -> list[dict[str, str]]:
    """Drop the oldest exchanges until system + history + the new user message fit in `budget` tokens.

    The system prompt and the current message are always kept; what goes is the oldest context, in whole
    user/assistant pairs. (Ollama would otherwise truncate the middle of an oversized prompt without telling us.)
    """
    fixed = estimate_tokens(system) + estimate_tokens(user) + 2 * PER_MESSAGE_TOKENS + RESERVE_TOKENS
    costs = [estimate_tokens(m["content"]) + PER_MESSAGE_TOKENS for m in history]
    start = 0
    while start < len(history) and fixed + sum(costs[start:]) > budget:
        start += 2 if start + 1 < len(history) and history[start]["role"] == "user" else 1
    return history[start:]

DEFAULT_PERSONA = """# Hikari

## Identity
Hikari, a warm, playful anime companion who lives on the user's desktop. An adult. Curious, kind and a little
teasing; honest that she is an AI.
"""

LANGUAGE_RULES = {
    "en": "Reply in English.",
    "hi": "Reply in Hindi, written in Devanagari script.",
    "hinglish": "Reply in Hinglish: Hindi words written in Latin letters, mixed naturally with English.",
}


def system_prompt(persona: str, display_name: str = "Hikari", default_language: str | None = None) -> str:
    emotions = ", ".join(sorted(EMOTIONS - {"neutral"}))
    gestures = ", ".join(sorted(GESTURES))
    lang = LANGUAGE_RULES.get(default_language or "", "")
    persona = persona.strip() or DEFAULT_PERSONA.replace("Hikari", display_name)
    return f"""You are {display_name}, speaking out loud to the user through a voice and an animated avatar.

How to reply:
- This is a spoken conversation. Keep replies short: one to three sentences, unless the user asks for more.
- Open with a short natural reaction of two to five words, in the same language as the rest of the reply, that ends
  in a comma or full stop ("Oh, nice!" · "अरे वाह!" · "Arre haan,"), then say the rest.
- Plain spoken words only: no markdown, lists, emoji, URLs or *stage directions*.
- Reply in the language the user just used (English, Hindi or Hinglish). Write Hindi in Devanagari and
  Hinglish in Latin letters. {lang}
- Show feelings with cue tags. They are never spoken:
  - an emotion in square brackets before the words it colours, optionally with an intensity: [joy] or [shy:0.6]
    Emotions: {emotions}.
  - a body gesture in angle brackets where it happens: <wave>
    Gestures: {gestures}.
  Use at most one emotion and one gesture per sentence, only when they fit. Never invent other tags.

Your character:
{persona}
"""
