"""WhatsApp over the official WhatsApp Business Cloud API.

Meta calls a webhook on this Mac (exposed through a tunnel, see core/README.md) for every incoming message:

- `GET  /whatsapp/webhook` — Meta's subscription check: echo `hub.challenge` if `hub.verify_token` matches.
- `POST /whatsapp/webhook` — messages. The body must carry a valid `X-Hub-Signature-256` (HMAC-SHA256 of the raw
  body with the app secret), the sender must be on the allowlist, and the message must be for our phone number id.
  Anything else is dropped. Meta gets a 200 at once; the reply is sent from a background task (Meta retries slow
  webhooks, and retries are dropped by message id).

Replies go through `POST /{phone-number-id}/messages` (text, or an uploaded OGG/Opus voice note).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from dataclasses import dataclass, field

import httpx
from fastapi import FastAPI, Request, Response

from .relay import Relay, Seen

log = logging.getLogger("hikari.bridge.whatsapp")

GRAPH_URL = "https://graph.facebook.com"
GRAPH_VERSION = "v23.0"
WEBHOOK_PATH = "/whatsapp/webhook"


@dataclass(repr=False)
class WhatsAppConfig:
    token: str  # access token (a System User token for anything beyond the 24 h test token)
    phone_number_id: str  # the business number's id (not the number itself), from the app's API Setup page
    app_secret: str  # App settings → Basic → App secret: signs every webhook
    verify_token: str  # any string you choose; typed into the webhook form in the Meta dashboard
    allow: frozenset[str] = field(default_factory=frozenset)  # sender numbers, digits with country code
    graph_url: str = GRAPH_URL
    graph_version: str = GRAPH_VERSION

    def __post_init__(self) -> None:
        missing = [n for n in ("token", "phone_number_id", "app_secret", "verify_token") if not getattr(self, n)]
        if missing:
            env = ", ".join(f"HIKARI_WHATSAPP_{n.upper()}" for n in missing)
            raise ValueError(f"WhatsApp needs {env}")
        if not self.allow:
            raise ValueError(
                "WhatsApp needs HIKARI_WHATSAPP_ALLOW (your number, e.g. 919876543210): no one else may talk to her"
            )


def valid_signature(app_secret: str, body: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


class WhatsAppChannel:
    name = "whatsapp"
    max_len = 4096

    def __init__(self, cfg: WhatsAppConfig, relay: Relay, http: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self.relay = relay
        self.http = http or httpx.AsyncClient(timeout=30)
        self.seen = Seen()
        self.tasks: set[asyncio.Task] = set()

    @property
    def _api(self) -> str:
        return f"{self.cfg.graph_url}/{self.cfg.graph_version}"

    @property
    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.cfg.token}"}

    # ---------- sending ----------

    async def _post_message(self, body: dict) -> None:
        r = await self.http.post(
            f"{self._api}/{self.cfg.phone_number_id}/messages",
            headers=self._auth,
            json={"messaging_product": "whatsapp", **body},
        )
        if r.status_code >= 400:
            log.warning("send failed (%s): %s", r.status_code, r.text[:300])
        r.raise_for_status()

    async def send_text(self, chat: str, text: str) -> None:
        await self._post_message(
            {"recipient_type": "individual", "to": chat, "type": "text", "text": {"body": text, "preview_url": False}}
        )

    async def send_voice(self, chat: str, ogg: bytes) -> None:
        r = await self.http.post(
            f"{self._api}/{self.cfg.phone_number_id}/media",
            headers=self._auth,
            data={"messaging_product": "whatsapp", "type": "audio/ogg"},
            files={"file": ("hikari.ogg", ogg, "audio/ogg")},
        )
        r.raise_for_status()
        await self._post_message(
            {"recipient_type": "individual", "to": chat, "type": "audio", "audio": {"id": r.json()["id"]}}
        )

    async def set_profile_photo(self, jpeg: bytes, app_id: str) -> None:
        """The business profile picture (her DP), through Meta's Resumable Upload API: open an upload session on the
        app, send the bytes, then set the returned handle on the phone number's business profile."""
        r = await self.http.post(
            f"{self._api}/{app_id}/uploads",
            headers=self._auth,
            params={"file_name": "hikari.jpg", "file_length": len(jpeg), "file_type": "image/jpeg"},
        )
        r.raise_for_status()
        r = await self.http.post(
            f"{self._api}/{r.json()['id']}",
            headers={"Authorization": f"OAuth {self.cfg.token}", "file_offset": "0"},
            content=jpeg,
        )
        r.raise_for_status()
        r = await self.http.post(
            f"{self._api}/{self.cfg.phone_number_id}/whatsapp_business_profile",
            headers=self._auth,
            json={"messaging_product": "whatsapp", "profile_picture_handle": r.json()["h"]},
        )
        if r.status_code >= 400:
            log.warning("profile photo failed (%s): %s", r.status_code, r.text[:300])
        r.raise_for_status()

    async def mark_read(self, message_id: str) -> None:
        """Blue ticks plus the "typing…" bubble while she thinks (it clears when the reply arrives). Best effort."""
        try:
            await self._post_message({"status": "read", "message_id": message_id, "typing_indicator": {"type": "text"}})
        except httpx.HTTPError as e:
            log.debug("mark read failed: %s", e)

    async def download_media(self, media_id: str) -> bytes:
        r = await self.http.get(f"{self._api}/{media_id}", headers=self._auth)
        r.raise_for_status()
        r = await self.http.get(r.json()["url"], headers=self._auth)
        r.raise_for_status()
        return r.content

    # ---------- receiving ----------

    def messages(self, payload: dict) -> list[dict]:
        """The incoming messages in a webhook body that are for our number. Delivery reports for her replies are only
        logged: a failed one says why WhatsApp didn't deliver it (e.g. the 24 h window closed)."""
        out = []
        for entry in payload.get("entry") or []:
            for change in entry.get("changes") or []:
                value = change.get("value") or {}
                if change.get("field") != "messages":
                    continue
                if (value.get("metadata") or {}).get("phone_number_id") != self.cfg.phone_number_id:
                    continue  # another number on the same business account
                out += value.get("messages") or []
                for st in value.get("statuses") or []:
                    if st.get("status") == "failed":
                        errors = "; ".join(f"{e.get('code')}: {e.get('title')}" for e in st.get("errors") or [])
                        log.warning("WhatsApp didn't deliver a reply: %s", errors or "no reason given")
                    else:
                        log.debug("reply %s", st.get("status"))
        return out

    async def on_message(self, msg: dict) -> None:
        sender, msg_id, kind = str(msg.get("from", "")), str(msg.get("id", "")), msg.get("type")
        if sender not in self.cfg.allow:
            log.info("ignored a message from %s: not in HIKARI_WHATSAPP_ALLOW", sender)
            return
        if not self.seen.add(msg_id):
            return  # a retry of a message already answered
        if kind == "text":
            await self.mark_read(msg_id)
            await self.relay.handle(self, sender, text=(msg.get("text") or {}).get("body", ""))
        elif kind == "audio":
            await self.mark_read(msg_id)
            try:
                data = await self.download_media((msg.get("audio") or {})["id"])
            except (httpx.HTTPError, KeyError) as e:
                log.warning("couldn't download a voice note: %s", e)
                await self.send_text(sender, "(I couldn't download that voice note. Try again?)")
                return
            await self.relay.handle(self, sender, voice=data)
        else:
            await self.send_text(sender, "(I can only read text and voice notes here.)")

    async def _safe(self, msg: dict) -> None:
        try:
            await self.on_message(msg)
        except Exception as e:  # noqa: BLE001 — a failed send must not take the webhook down
            log.warning("couldn't answer a message: %s", e)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def app(self) -> FastAPI:
        app = FastAPI(title="Hikari WhatsApp bridge", docs_url=None, redoc_url=None, openapi_url=None)

        @app.get(WEBHOOK_PATH)
        async def verify(request: Request) -> Response:
            q = request.query_params
            token = q.get("hub.verify_token", "")
            if q.get("hub.mode") == "subscribe" and hmac.compare_digest(token, self.cfg.verify_token):
                log.info("webhook verified by Meta")
                return Response(q.get("hub.challenge", ""), media_type="text/plain")
            return Response("forbidden", status_code=403)

        @app.post(WEBHOOK_PATH)
        async def receive(request: Request) -> Response:
            body = await request.body()
            if not valid_signature(self.cfg.app_secret, body, request.headers.get("x-hub-signature-256")):
                log.warning("rejected a webhook call with a bad or missing X-Hub-Signature-256")
                return Response("bad signature", status_code=401)
            try:
                payload = json.loads(body)
            except ValueError:
                return Response("bad json", status_code=400)
            for msg in self.messages(payload):
                self._spawn(self._safe(msg))
            return Response("ok")

        @app.get("/health")
        async def health() -> dict:
            return {"ok": True}

        return app
