"""Platform-independent part of a bridge: one incoming message from an allowed chat → one core turn → the reply."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Protocol

import numpy as np

from .commands import HELP, VOICE_ARGS, Pack, load_packs, parse_command
from .core_client import CoreClient, CoreError
from .voice import VoiceUnavailable, decode_voice, encode_voice

log = logging.getLogger("hikari.bridge")

VOICE_REPLY_MODES = ("off", "mirror", "always")  # mirror: a voice note gets a voice note back (plus the text)
DEFAULT_CHARACTER = "hikari"  # the core's default character id (server.Character), and so its default memory namespace
MEMORIES_LIMIT = 10  # /memories shows at most this many, and /forget only reaches what it showed
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def short_date(ms: object) -> str:
    """A memory's `updatedAt` in ms as '2 Dec'; empty when the item carries no usable timestamp."""
    if not isinstance(ms, (int, float)) or ms <= 0:
        return ""
    t = time.gmtime(ms / 1000)
    return f"{t.tm_mday} {MONTHS[t.tm_mon - 1]}"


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
        packs: Callable[[], dict[str, Pack]] = load_packs,
    ) -> None:
        if voice_replies not in VOICE_REPLY_MODES:
            raise ValueError(f"voice replies must be one of {VOICE_REPLY_MODES}")
        self.core = core
        self.voice_replies = voice_replies
        self.decode = decode
        self.encode = encode
        self.packs = packs
        self.chat_voice: dict[tuple[str, str], str] = {}  # /voice per chat, overriding voice_replies
        self.persona: str | None = None  # the character this bridge last selected (None: whatever the core has)
        self.character_id = DEFAULT_CHARACTER  # whose memories /memories reads; /persona moves it
        # The last /memories list per chat: (memory id, shown text) in the order shown. Kept per platform and chat, so
        # one chat can't delete what another chat picked, and /forget reaches the id, never the number.
        self.memory_picks: dict[tuple[str, str], list[tuple[str, str]]] = {}
        # Serialize list presentation, deletion, and persona changes across concurrent WhatsApp callbacks.
        self._memory_lock = asyncio.Lock()

    def voice_mode(self, channel: Channel, chat: str) -> str:
        return self.chat_voice.get((channel.name, chat), self.voice_replies)

    async def handle(self, channel: Channel, chat: str, *, text: str | None = None, voice: bytes | None = None) -> None:
        """Answer one message. Never raises: a failure becomes a short note in the chat (the owner is the only one
        who can reach this, so the note may say what broke)."""
        try:
            await self._handle(channel, chat, text, voice)
        except Exception:  # noqa: BLE001 — one bad message must not stop the bridge
            log.exception("[%s] failed to answer a message", channel.name)

    async def _handle(self, channel: Channel, chat: str, text: str | None, voice: bytes | None) -> None:
        cmd = parse_command(text) if voice is None else None
        if cmd is not None and await self._command(channel, chat, *cmd):
            return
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
        mode = self.voice_mode(channel, chat)
        want_voice = mode == "always" or (mode == "mirror" and voice is not None)
        if want_voice and reply.pcm:
            try:
                ogg = await self.encode(b"".join(reply.pcm), reply.sample_rate)
            except VoiceUnavailable as e:
                log.warning("[%s] no voice reply: %s", channel.name, e)
                return
            await channel.send_voice(chat, ogg)

    async def _command(self, channel: Channel, chat: str, name: str, arg: str) -> bool:
        """Answer a bridge command; False if `name` isn't one (the text then goes to Hikari as usual)."""
        match name:
            case "start":  # Telegram sends /start when a chat opens the bot
                await channel.send_text(chat, "Hi, it's Hikari! Just talk to me: text or voice notes.\n\n" + HELP)
            case "help":
                await channel.send_text(chat, HELP)
            case "status":
                await channel.send_text(chat, await self._status(channel, chat))
            case "voice":
                mode = VOICE_ARGS.get(arg.lower())
                if mode is None:
                    await channel.send_text(
                        chat, f"Voice replies: {self.voice_mode(channel, chat)}. Use /voice on, off or mirror."
                    )
                else:
                    self.chat_voice[(channel.name, chat)] = mode
                    await channel.send_text(chat, f"Voice replies: {mode}.")
            case "persona" | "character":
                async with self._memory_lock:
                    await channel.send_text(chat, await self._persona(arg))
            case "memories":
                async with self._memory_lock:
                    message, pending_picks = await self._memories(channel, chat, arg)
                    # A successful query supersedes the old list. Publish new picks only after every chunk sends.
                    if pending_picks is not None:
                        self.memory_picks.pop((channel.name, chat), None)
                    for part in split_message(message, channel.max_len):
                        await channel.send_text(chat, part)
                    if pending_picks:
                        self.memory_picks[(channel.name, chat)] = pending_picks
            case "forget":
                async with self._memory_lock:
                    message, deleted_id = await self._forget(channel, chat, arg)
                    for part in split_message(message, channel.max_len):
                        await channel.send_text(chat, part)
                    # Consume only after the confirmation was delivered. If sending fails, retrying
                    # the same number still targets the same ID rather than the next memory.
                    if deleted_id is not None:
                        key = (channel.name, chat)
                        self.memory_picks[key] = [
                            pick for pick in self.memory_picks.get(key, []) if pick[0] != deleted_id
                        ]
                        if not self.memory_picks[key]:
                            self.memory_picks.pop(key, None)
            case _:
                return False
        return True

    async def _status(self, channel: Channel, chat: str) -> str:
        try:
            caps = await self.core.ping()
            core = f"Mac: online ({', '.join(c for c in caps if c in ('stt', 'llm', 'tts'))})"
        except CoreError as e:
            log.warning("[%s] status: %s", channel.name, e)
            core = "Mac: the core isn't answering (start it with `pnpm core`)"
        persona = self.persona or "whatever the desktop app picked"
        return f"{core}\nCharacter: {persona}\nVoice replies: {self.voice_mode(channel, chat)}"

    async def _persona(self, arg: str) -> str:
        packs = self.packs()
        if not arg:
            if not packs:
                return "No characters found on the Mac."
            names = ", ".join(
                f"{p.id} ({p.display_name})" if p.display_name.lower() != p.id else p.id for p in packs.values()
            )
            return f"Characters: {names}\nSwitch with /persona <id>."
        key = arg.lower()
        pack = packs.get(key) or next((p for p in packs.values() if p.display_name.lower() == key), None)
        if pack is None:
            return f"No character called {arg!r}. /persona lists them."
        try:
            await self.core.select_character(pack.id, pack.display_name, pack.persona, pack.default_language)
        except CoreError as e:
            log.warning("persona: %s", e)
            return "(Hikari isn't answering right now. Is the core running on the Mac? `pnpm core`)"
        self.persona = pack.display_name
        self.character_id = pack.id  # memory is namespaced by character id
        self.memory_picks.clear()  # the list a chat may /forget from belonged to the previous character
        return f"Switched to {pack.display_name}."

    async def _memories(self, channel: Channel, chat: str, arg: str) -> tuple[str, list[tuple[str, str]] | None]:
        """`/memories [words]`: the current character's memories, newest first or best match first, numbered."""
        search = arg.strip()
        try:
            items, total = await self.core.query_memories(search, namespace=self.character_id, limit=MEMORIES_LIMIT)
        except CoreError as e:
            log.warning("[%s] memories: %s", channel.name, e)
            return self._memory_note(e), None
        if not items:
            if search:
                return f"No memories match {search!r}.", []
            return "Nothing remembered for this character yet. She saves things as you talk.", []
        header = f"Memories matching {search!r} ({total}):" if search else f"Memories ({total}):"
        picks: list[tuple[str, str]] = []
        lines = [header]
        for number, item in enumerate(items, 1):
            text = str(item.get("text") or "").strip()
            picks.append((str(item.get("id") or ""), text))
            meta = ", ".join(part for part in (str(item.get("kind") or ""), short_date(item.get("updatedAt"))) if part)
            lines.append(f"{number}. {text}" + (f" — {meta}" if meta else ""))
        if total > len(picks):
            lines.append(f"Showing {len(picks)} of {total}. Search with /memories <words>.")
        lines.append("Delete one with /forget <number>.")
        return "\n".join(lines), picks

    async def _forget(self, channel: Channel, chat: str, arg: str) -> tuple[str, str | None]:
        """`/forget <number>`: deletes that entry of this chat's last /memories list, by its memory id."""
        key = (channel.name, chat)
        picks = self.memory_picks.get(key)
        if not picks:
            return "Run /memories first, then /forget <number> from that list.", None
        number = arg.strip().lstrip("#")
        if not number.isdigit():
            return f"Use /forget <number>: 1 to {len(picks)} from the last /memories list.", None
        index = int(number)
        if not 1 <= index <= len(picks):
            return f"Only {len(picks)} in that list: pick 1 to {len(picks)}, or run /memories again.", None
        memory_id, text = picks[index - 1]
        try:
            await self.core.delete_memories([memory_id])
        except CoreError as e:
            log.warning("[%s] forget: %s", channel.name, e)
            return self._memory_note(e), None  # keep the list, so the owner can retry the same number
        forgotten = f"Forgotten: {text}" if text else "Forgotten."
        remaining = len(picks) - 1
        suffix = (
            f"\n{remaining} left in that list." if remaining else "\nThat was the last one in the list."
        )
        return forgotten + suffix, memory_id

    @staticmethod
    def _memory_note(error: CoreError) -> str:
        """A short note for the owner (only allowlisted chats get here, so it may say what broke)."""
        return f"(I couldn't reach her memories on the Mac: {error})"
