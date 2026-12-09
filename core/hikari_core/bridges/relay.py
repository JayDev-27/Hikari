"""Platform-independent part of a bridge: one incoming message from an allowed chat → one core turn → the reply."""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Protocol

import numpy as np

from .core_client import CoreClient, CoreError
from .voice import VoiceUnavailable, decode_voice, encode_voice

log = logging.getLogger("hikari.bridge")

VOICE_REPLY_MODES = ("off", "mirror", "always")  # mirror: a voice note gets a voice note back (plus the text)


class Channel(Protocol):
    name: str
    max_len: int  # longest text message the platform accepts

    async def send_text(self, chat: str, text: str) -> None: ...

    async def send_voice(self, chat: str, ogg: bytes) -> None: ...


def split_message(text: str, limit: int) -> list[str]:
    """Split a long reply into messages of at most `limit` characters, at paragraph, line, sentence or word ends."""
    parts: list[str] = []
    text = text.strip()
    while len(text) > limit:
        window = text[:limit]
        cut = max(window.rfind(sep) for sep in ("\n\n", "\n", ". ", "! ", "? ", "। "))
        if cut < limit // 2:
            cut = window.rfind(" ")
        cut = cut + 1 if cut >= limit // 4 else limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        parts.append(text)
    return parts


class Seen:
    """The last `size` message ids, to drop platform retries (Meta resends a webhook it thinks we missed)."""

    def __init__(self, size: int = 1024) -> None:
        self.size = size
        self._ids: OrderedDict[str, None] = OrderedDict()

    def add(self, key: str) -> bool:
        """True the first time `key` is seen."""
        if key in self._ids:
            return False
        self._ids[key] = None
        while len(self._ids) > self.size:
            self._ids.popitem(last=False)
        return True


def parse_allowlist(raw: str | None) -> frozenset[str]:
    """Comma/space separated ids; phone numbers lose '+', spaces and dashes ("+91 98765-43210" → "919876543210")."""
    items = (raw or "").replace(";", ",").replace("\n", ",").split(",")
    return frozenset(i.strip().replace(" ", "").replace("-", "").lstrip("+") for i in items if i.strip())


class Relay:
    def __init__(
        self,
        core: CoreClient,
        voice_replies: str = "mirror",
        decode: Callable[[bytes], Awaitable[np.ndarray]] = decode_voice,
        encode: Callable[[bytes, int], Awaitable[bytes]] = encode_voice,
    ) -> None:
        if voice_replies not in VOICE_REPLY_MODES:
            raise ValueError(f"voice replies must be one of {VOICE_REPLY_MODES}")
        self.core = core
        self.voice_replies = voice_replies
        self.decode = decode
        self.encode = encode

    async def handle(self, channel: Channel, chat: str, *, text: str | None = None, voice: bytes | None = None) -> None:
        """Answer one message. Never raises: a failure becomes a short note in the chat (the owner is the only one
        who can reach this, so the note may say what broke)."""
        try:
            await self._handle(channel, chat, text, voice)
        except Exception:  # noqa: BLE001 — one bad message must not stop the bridge
            log.exception("[%s] failed to answer a message", channel.name)

    async def _handle(self, channel: Channel, chat: str, text: str | None, voice: bytes | None) -> None:
        try:
            if voice is not None:
                try:
                    samples = await self.decode(voice)
                except VoiceUnavailable as e:
                    await channel.send_text(chat, f"(I can't listen to voice notes on this Mac yet: {e}. Type to me?)")
                    return
                reply = await self.core.ask_audio(samples)
            else:
                reply = await self.core.ask_text(text or "")
        except CoreError as e:
            log.warning("[%s] core: %s", channel.name, e)
            await channel.send_text(
                chat, "(Hikari isn't answering right now. Is the core running on the Mac? `pnpm core`)"
            )
            return

        if reply.heard is not None:
            log.info("[%s] heard: %s", channel.name, reply.heard)
        if not reply.text:
            if reply.error:
                await channel.send_text(chat, f"(Something went wrong on the Mac: {reply.error[:300]})")
            elif reply.reason == "cancelled" and voice is not None:
                await channel.send_text(chat, "(I couldn't make out that voice note. Try again?)")
            elif reply.reason == "barge_in":
                await channel.send_text(chat, "(I got interrupted on the Mac. Say that again?)")
            return
        for part in split_message(reply.text, channel.max_len):
            await channel.send_text(chat, part)
        want_voice = self.voice_replies == "always" or (self.voice_replies == "mirror" and voice is not None)
        if want_voice and reply.pcm:
            try:
                ogg = await self.encode(b"".join(reply.pcm), reply.sample_rate)
            except VoiceUnavailable as e:
                log.warning("[%s] no voice reply: %s", channel.name, e)
                return
            await channel.send_voice(chat, ogg)
