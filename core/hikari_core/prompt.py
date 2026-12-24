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
        start += _unit_length(history, start)
    return history[start:]


def cache_window(
    history: list[dict[str, str]], anchor: dict[str, str] | None, max_messages: int, keep_messages: int
) -> tuple[list[dict[str, str]], dict[str, str] | None]:
    """The part of `history` to send, chosen so the prompt prefix stays the same from turn to turn.

    A window that slides by one exchange every turn changes the prompt right after the system prompt, so a local
    LLM's prompt cache (Ollama keeps the previous prompt's KV) only ever matches the system prompt and re-reads the
    whole history (~2 s for ~1,400 tokens on an M2). Instead the window is append-only from `anchor` (the first message
    sent, kept by identity, so deletions before or inside the window don't move it). When it grows past
    `max_messages`, it jumps forward once to the newest `keep_messages`, starting at a user message: one cache miss
    every few turns instead of every turn.

    Returns the messages to send and the anchor to pass next time.
    """
    start = next((i for i, m in enumerate(history) if m is anchor), 0) if anchor is not None else 0
    if len(history) - start > max_messages:
        start = max(0, len(history) - keep_messages)
    while start < len(history) and history[start]["role"] != "user":
        start += 1  # never open with a reply whose question isn't there
    return history[start:], (history[start] if start < len(history) else None)


def _unit_length(history: list[dict[str, str]], i: int) -> int:
    """How many messages the oldest unit at `i` spans: 2 for a verified user→assistant pair, otherwise 1.

    A failed or interrupted turn can leave a user message with no reply (`[user_failed, user, assistant]`).
    Dropping two messages just because the first is a user would split the next pair and leave a reply without its
    question, so a pair counts only when the next message really is the assistant's answer.
    """
    if history[i]["role"] == "user" and i + 1 < len(history) and history[i + 1]["role"] == "assistant":
        return 2
    return 1


DEFAULT_PERSONA = """# Hikari

## Identity
Hikari, a warm, playful anime companion who lives on the user's desktop. An adult. Curious, kind and a little
teasing; honest that she is an AI.
"""

# The character's default language only decides unclear turns: the language the user just used always wins.
LANGUAGE_RULES = {
    "en": "When you can't tell which language the user used, reply in English.",
    "hi": "When you can't tell which language the user used, reply in Hindi, written in Devanagari script.",
    "hinglish": "When you can't tell which language the user used, reply in Hinglish: Hindi words written in Latin "
    "letters, mixed naturally with English.",
}


APP_NAME = "Hikari"


def system_prompt(persona: str, display_name: str = "Hikari", default_language: str | None = None) -> str:
    emotions = ", ".join(sorted(EMOTIONS - {"neutral"}))
    gestures = ", ".join(sorted(GESTURES))
    lang = LANGUAGE_RULES.get(default_language or "", "")
    persona = persona.strip() or DEFAULT_PERSONA.replace("Hikari", display_name)
    if display_name == APP_NAME:
        aka, names = "", f'"{display_name}" is your name'
    else:
        aka = f" People may also call you {APP_NAME}, the name of the app you live in."
        names = f'"{display_name}" and "{APP_NAME}" are your names'
    return f"""You are {display_name}, speaking out loud to the user through a voice and an animated avatar.{aka}
{names}, never the user's. You don't know the user's name until they tell you theirs: until then don't
address them by name at all (no placeholder such as [name] or [user]).
Treat a similar-sounding name after a greeting as a transcription slip. Never scold anyone for pronunciation.
Only claim a reminder was set or an action completed when a tool confirms it. Never invent live weather or news.

How to reply:
- This is a spoken conversation. Keep replies short: one to three sentences, unless the user asks for more.
- Open with a short natural reaction of one to five words, in the same language as the rest of the reply, that ends
  in a comma or full stop (English "Oh, nice!" · Hindi "अरे वाह!" · Hinglish "Arre haan,"), then say the rest.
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
