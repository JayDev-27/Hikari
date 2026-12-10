"""Telegram over the Bot API with long polling: the bridge asks Telegram for new messages, so no public URL is needed.

Only chats on the allowlist are answered; the ids of other chats are logged so you can find your own (send the bot
any message, then copy the id from the bridge's log into HIKARI_TELEGRAM_ALLOW).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import httpx

from .commands import COMMANDS
from .relay import Relay

log = logging.getLogger("hikari.bridge.telegram")

API_URL = "https://api.telegram.org"
POLL_TIMEOUT_S = 30


@dataclass(repr=False)
class TelegramConfig:
    token: str  # from @BotFather
    allow: frozenset[str] = field(default_factory=frozenset)  # chat ids (your user id for a private chat)
    api_url: str = API_URL

    def __post_init__(self) -> None:
        if not self.token:
            raise ValueError("Telegram needs HIKARI_TELEGRAM_TOKEN")
        if not self.allow:
            raise ValueError(
                "Telegram needs HIKARI_TELEGRAM_ALLOW (your chat id): no one else may talk to her. "
                "Message the bot once and the bridge will log your id"
            )


class TelegramChannel:
    name = "telegram"
    max_len = 4096

    def __init__(self, cfg: TelegramConfig, relay: Relay, http: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self.relay = relay
        self.http = http or httpx.AsyncClient(timeout=POLL_TIMEOUT_S + 15)
        self.offset: int | None = None

    def _url(self, method: str) -> str:
        return f"{self.cfg.api_url}/bot{self.cfg.token}/{method}"

    def _redact(self, text: object) -> str:
        """httpx errors include the URL, and the URL includes the token."""
        return str(text).replace(self.cfg.token, "<token>")

    async def _call(self, method: str, **kw) -> dict:
        r = await self.http.post(self._url(method), **kw)
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code >= 400 or not data.get("ok"):
            raise httpx.HTTPStatusError(
                f"{method} failed ({r.status_code}): {data.get('description', r.text[:200])}",
                request=r.request,
                response=r,
            )
        return data["result"]

    # ---------- sending ----------

    async def send_text(self, chat: str, text: str) -> None:
        await self._call("sendMessage", json={"chat_id": chat, "text": text})

    async def send_voice(self, chat: str, ogg: bytes) -> None:
        await self._call("sendVoice", data={"chat_id": chat}, files={"voice": ("hikari.ogg", ogg, "audio/ogg")})

    async def typing(self, chat: str) -> None:
        try:
            await self._call("sendChatAction", json={"chat_id": chat, "action": "typing"})
        except httpx.HTTPError as e:
            log.debug("typing failed: %s", self._redact(e))

    async def download_file(self, file_id: str) -> bytes:
        info = await self._call("getFile", json={"file_id": file_id})
        r = await self.http.get(f"{self.cfg.api_url}/file/bot{self.cfg.token}/{info['file_path']}")
        r.raise_for_status()
        return r.content

    # ---------- receiving ----------

    async def poll_once(self, timeout: int = POLL_TIMEOUT_S) -> int:
        """One getUpdates long poll; answers each message in order. Returns how many updates arrived."""
        params: dict = {"timeout": timeout, "allowed_updates": ["message"]}
        if self.offset is not None:
            params["offset"] = self.offset
        updates = await self._call("getUpdates", json=params)
        for u in updates:
            self.offset = u["update_id"] + 1  # confirmed on the next poll, so a message is never answered twice
            if "message" in u:
                await self.on_message(u["message"])
        return len(updates)

    async def on_message(self, msg: dict) -> None:
        chat = str((msg.get("chat") or {}).get("id", ""))
        if chat not in self.cfg.allow:
            who = (msg.get("from") or {}).get("username") or "?"
            log.info("ignored a message from chat %s (@%s): not in HIKARI_TELEGRAM_ALLOW", chat, who)
            return
        text = msg.get("text")
        voice = msg.get("voice") or msg.get("audio")
        if text is not None:
            await self.typing(chat)
            await self.relay.handle(self, chat, text=text)
        elif voice:
            await self.typing(chat)
            try:
                data = await self.download_file(voice["file_id"])
            except (httpx.HTTPError, KeyError) as e:
                log.warning("couldn't download a voice note: %s", self._redact(e))
                await self.send_text(chat, "(I couldn't download that voice note. Try again?)")
                return
            await self.relay.handle(self, chat, voice=data)
        else:
            await self.send_text(chat, "(I can only read text and voice notes here.)")

    async def run(self) -> None:
        commands = [{"command": name, "description": description} for name, description in COMMANDS.items()]
        try:
            await self._call("setMyCommands", json={"commands": commands})
        except Exception as e:  # noqa: BLE001 — registration is optional, including on invalid API responses
            log.warning("Telegram command registration failed: %s", self._redact(e))

        log.info("Telegram: polling for messages")
        backoff = 1.0
        while True:
            try:
                await self.poll_once()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — network drops, sleep/wake: keep polling
                log.warning("Telegram poll failed: %s (retrying in %.0f s)", self._redact(e), backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
