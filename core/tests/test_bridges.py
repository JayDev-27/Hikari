"""hikari-bridge: WhatsApp (Cloud API webhook) and Telegram (long polling) relayed through a real core.

The core runs in-process on a loopback port with mock engines, so the bridge speaks the real protocol. WhatsApp and
Telegram are fakes behind httpx.MockTransport: no network, no accounts.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import socket

import httpx
import numpy as np
import pytest
import uvicorn
from websockets.exceptions import ConnectionClosedError

import hikari_core.bridges.telegram as telegram_mod
from hikari_core.bridges.__main__ import build, load_env_file, parse_args
from hikari_core.bridges.commands import HELP, load_packs, parse_command
from hikari_core.bridges.core_client import CoreClient, CoreError, Reply
from hikari_core.bridges.relay import Relay, Seen, parse_allowlist, short_date, split_message
from hikari_core.bridges.telegram import TelegramChannel, TelegramConfig
from hikari_core.bridges.voice import VoiceUnavailable, decode_voice, encode_voice, ffmpeg_path
from hikari_core.bridges.whatsapp import WEBHOOK_PATH, WhatsAppChannel, WhatsAppConfig, valid_signature
from hikari_core.config import Config
from hikari_core.engines import Engines
from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
from hikari_core.server import create_app

OWNER = "919876543210"
STRANGER = "15550001111"
PHONE_ID = "1234567890"
SECRET = "app-secret-for-tests"
VERIFY = "verify-me"
TG_TOKEN = "123456:TEST-token"
TG_OWNER = "424242"


# ---------- fixtures ----------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CountingLLM(MockLLM):
    def __init__(self) -> None:
        super().__init__(delay=0.001)
        self.calls: list[list[dict]] = []

    async def stream(self, messages):
        self.calls.append(messages)
        async for d in super().stream(messages):
            yield d


@pytest.fixture
async def core():
    """A real core (mock engines) on a free loopback port; yields (ws url, llm, hub)."""
    llm = CountingLLM()
    app = create_app(Config(engines="mock"), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.02)
    yield f"ws://127.0.0.1:{port}/ws", llm, app.state.hub
    server.should_exit = True
    await task


class FakeAPI:
    """Records every request; answers with `handler(request)` or a generic success."""

    def __init__(self, handler=None) -> None:
        self.requests: list[httpx.Request] = []
        self.handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.handler:
            r = self.handler(request)
            if r is not None:
                return r
        return httpx.Response(200, json={"ok": True, "result": True, "messages": [{"id": "wamid.out"}]})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))

    def json_bodies(self, path_end: str) -> list[dict]:
        return [json.loads(r.content) for r in self.requests if r.url.path.endswith(path_end) and r.content[:1] == b"{"]


async def fake_decode(data: bytes) -> np.ndarray:
    assert data == b"OGG-VOICE"
    return np.zeros(16000 * 2, dtype=np.float32)  # 2 s of "speech": MockSTT hears "(mock) 2.0 seconds of speech"


async def fake_encode(pcm: bytes, rate: int) -> bytes:
    assert len(pcm) > 0 and rate > 0
    return b"OGG-REPLY"


def whatsapp(api: FakeAPI, core_url: str, **kw) -> WhatsAppChannel:
    cfg = WhatsAppConfig(
        token="wa-token", phone_number_id=PHONE_ID, app_secret=SECRET, verify_token=VERIFY, allow=frozenset({OWNER})
    )
    relay = Relay(CoreClient(core_url, timeout_s=20), decode=fake_decode, encode=fake_encode, **kw)
    return WhatsAppChannel(cfg, relay, http=api.client())


def telegram(api: FakeAPI, core_url: str, **kw) -> TelegramChannel:
    relay = Relay(CoreClient(core_url, timeout_s=20), decode=fake_decode, encode=fake_encode, **kw)
    return TelegramChannel(TelegramConfig(token=TG_TOKEN, allow=frozenset({TG_OWNER})), relay, http=api.client())


def wa_body(sender: str, message: dict, phone_id: str = PHONE_ID, msg_id: str = "wamid.in1") -> bytes:
    msg = {"from": sender, "id": msg_id, "timestamp": "1765280000", **message}
    return json.dumps(
        {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "WABA",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messaging_product": "whatsapp",
                                "metadata": {"display_phone_number": "15550009999", "phone_number_id": phone_id},
                                "contacts": [{"wa_id": sender, "profile": {"name": "x"}}],
                                "messages": [msg],
                            },
                        }
                    ],
                }
            ],
        }
    ).encode()


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def post_webhook(ch: WhatsAppChannel, body: bytes, signature: str | None) -> httpx.Response:
    headers = {"content-type": "application/json"}
    if signature is not None:
        headers["x-hub-signature-256"] = signature
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ch.app()), base_url="http://bridge") as c:
        r = await c.post(WEBHOOK_PATH, content=body, headers=headers)
    if ch.tasks:
        await asyncio.wait_for(asyncio.gather(*ch.tasks), 20)
    return r


def sent_texts(api: FakeAPI) -> list[str]:
    return [b["text"]["body"] for b in api.json_bodies("/messages") if b.get("type") == "text"]


# ---------- WhatsApp ----------


async def test_whatsapp_webhook_verification():
    ch = whatsapp(FakeAPI(), "ws://127.0.0.1:1/ws")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ch.app()), base_url="http://bridge") as c:
        ok = await c.get(
            WEBHOOK_PATH, params={"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "1158201444"}
        )
        bad = await c.get(
            WEBHOOK_PATH, params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "1158201444"}
        )
        wrong_mode = await c.get(
            WEBHOOK_PATH, params={"hub.mode": "x", "hub.verify_token": VERIFY, "hub.challenge": "1"}
        )
    assert ok.status_code == 200 and ok.text == "1158201444"
    assert bad.status_code == 403 and "1158201444" not in bad.text
    assert wrong_mode.status_code == 403


def test_signature_check():
    body = b'{"a":1}'
    assert valid_signature(SECRET, body, sign(body))
    assert not valid_signature(SECRET, body, sign(body, "other-secret"))
    assert not valid_signature(SECRET, body + b" ", sign(body))
    assert not valid_signature(SECRET, body, None)
    assert not valid_signature(SECRET, body, hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest())  # no prefix


@pytest.mark.parametrize("signature", [None, "sha256=deadbeef", "forged"])
async def test_whatsapp_rejects_bad_signature(core, signature):
    url, llm, _ = core
    api = FakeAPI()
    ch = whatsapp(api, url)
    r = await post_webhook(ch, wa_body(OWNER, {"type": "text", "text": {"body": "hi"}}), signature)
    assert r.status_code == 401
    assert not llm.calls and not api.requests


async def test_whatsapp_signed_with_wrong_secret_is_rejected(core):
    url, llm, _ = core
    api = FakeAPI()
    body = wa_body(OWNER, {"type": "text", "text": {"body": "hi"}})
    r = await post_webhook(whatsapp(api, url), body, sign(body, "not-the-app-secret"))
    assert r.status_code == 401 and not llm.calls and not api.requests


async def test_whatsapp_ignores_senders_not_on_the_allowlist(core, caplog):
    url, llm, _ = core
    api = FakeAPI()
    body = wa_body(STRANGER, {"type": "text", "text": {"body": "hi"}})
    with caplog.at_level(logging.INFO, "hikari.bridge.whatsapp"):
        r = await post_webhook(whatsapp(api, url), body, sign(body))
    assert r.status_code == 200  # acknowledged, so Meta doesn't retry, but never answered
    assert not llm.calls and not api.requests
    assert STRANGER in caplog.text


async def test_whatsapp_ignores_other_phone_numbers(core):
    url, llm, _ = core
    api = FakeAPI()
    body = wa_body(OWNER, {"type": "text", "text": {"body": "hi"}}, phone_id="999")
    r = await post_webhook(whatsapp(api, url), body, sign(body))
    assert r.status_code == 200 and not llm.calls and not api.requests


async def test_whatsapp_text_round_trip(core):
    url, llm, hub = core
    api = FakeAPI()
    ch = whatsapp(api, url)
    body = wa_body(OWNER, {"type": "text", "text": {"body": "echo: Hello from my phone!"}})
    r = await post_webhook(ch, body, sign(body))
    assert r.status_code == 200
    assert llm.calls[-1][-1]["content"].startswith("echo: Hello from my phone!")
    assert sent_texts(api) == ["Hello from my phone!"]
    sent = api.json_bodies("/messages")
    assert sent[0] == {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": "wamid.in1",
        "typing_indicator": {"type": "text"},
    }
    reply = sent[-1]
    assert reply["to"] == OWNER and reply["messaging_product"] == "whatsapp"
    assert all(req.headers["authorization"] == "Bearer wa-token" for req in api.requests)
    assert api.requests[-1].url.path == f"/v23.0/{PHONE_ID}/messages"
    # The exchange is in the core's history, shared with the desktop app.
    assert hub.history["hikari"][-2:] == [
        {"role": "user", "content": "echo: Hello from my phone!"},
        {"role": "assistant", "content": "Hello from my phone!"},
    ]


async def test_whatsapp_answers_a_retried_message_once(core):
    url, llm, _ = core
    api = FakeAPI()
    ch = whatsapp(api, url)
    body = wa_body(OWNER, {"type": "text", "text": {"body": "echo: once"}})
    await post_webhook(ch, body, sign(body))
    await post_webhook(ch, body, sign(body))
    assert len(llm.calls) == 1 and sent_texts(api) == ["once"]


async def test_whatsapp_ignores_status_updates(core):
    url, llm, _ = core
    api = FakeAPI()
    body = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {"metadata": {"phone_number_id": PHONE_ID}, "statuses": [{"status": "read"}]},
                        }
                    ]
                }
            ]
        }
    ).encode()
    r = await post_webhook(whatsapp(api, url), body, sign(body))
    assert r.status_code == 200 and not llm.calls and not api.requests


async def test_whatsapp_voice_note_round_trip(core):
    url, llm, _ = core

    def media(request: httpx.Request):
        if request.url.path.endswith("/MEDIA42"):
            return httpx.Response(200, json={"url": "https://lookaside.example/voice?id=42"})
        if request.url.host == "lookaside.example":
            return httpx.Response(200, content=b"OGG-VOICE")
        if request.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "UPLOADED7"})
        return None

    api = FakeAPI(media)
    ch = whatsapp(api, url)
    body = wa_body(
        OWNER, {"type": "audio", "audio": {"id": "MEDIA42", "mime_type": "audio/ogg; codecs=opus", "voice": True}}
    )
    await post_webhook(ch, body, sign(body))
    assert llm.calls[-1][-1]["content"].startswith("(mock) 2.0 seconds of speech")
    assert sent_texts(api) == ["Hi! It's really nice to hear your voice. What are we doing today?"]
    upload = next(r for r in api.requests if r.url.path.endswith("/media"))
    assert b"OGG-REPLY" in upload.content and b"audio/ogg" in upload.content
    voice = [b for b in api.json_bodies("/messages") if b.get("type") == "audio"]
    assert voice == [
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": OWNER,
            "type": "audio",
            "audio": {"id": "UPLOADED7"},
        }
    ]
    # the media download carried the token (Meta's media URLs need it too)
    assert all(r.headers.get("authorization") == "Bearer wa-token" for r in api.requests)


async def test_whatsapp_tells_the_owner_when_the_core_is_down():
    api = FakeAPI()
    ch = whatsapp(api, f"ws://127.0.0.1:{_free_port()}/ws")
    body = wa_body(OWNER, {"type": "text", "text": {"body": "hello?"}})
    await post_webhook(ch, body, sign(body))
    assert len(sent_texts(api)) == 1 and "pnpm core" in sent_texts(api)[0]


def test_whatsapp_config_fails_closed():
    with pytest.raises(ValueError, match="HIKARI_WHATSAPP_ALLOW"):
        WhatsAppConfig(token="t", phone_number_id="1", app_secret="s", verify_token="v", allow=frozenset())
    with pytest.raises(ValueError, match="HIKARI_WHATSAPP_APP_SECRET"):
        WhatsAppConfig(token="t", phone_number_id="1", app_secret="", verify_token="v", allow=frozenset({OWNER}))
    assert "secret" not in repr(
        WhatsAppConfig(token="t", phone_number_id="1", app_secret="secret", verify_token="v", allow=frozenset({"1"}))
    )


# ---------- Telegram ----------


def tg_updates(*messages: dict, start: int = 100):
    """A getUpdates handler that returns `messages` once, then nothing."""
    state = {"served": False}

    def handler(request: httpx.Request):
        if request.url.path.endswith("/getUpdates"):
            if state["served"]:
                return httpx.Response(200, json={"ok": True, "result": []})
            state["served"] = True
            return httpx.Response(
                200,
                json={"ok": True, "result": [{"update_id": start + i, "message": m} for i, m in enumerate(messages)]},
            )
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_id": "F1", "file_path": "voice/file_7.oga"}})
        if "/file/bot" in request.url.path:
            return httpx.Response(200, content=b"OGG-VOICE")
        return None

    return handler


def tg_message(chat: str, **kw) -> dict:
    return {
        "message_id": 7,
        "date": 1765280000,
        "chat": {"id": int(chat), "type": "private"},
        "from": {"id": int(chat), "username": "u"},
        **kw,
    }


@pytest.mark.parametrize("registration_fails", [False, True])
async def test_telegram_registers_commands_once_before_polling(registration_fails, caplog):
    polls = 0

    def respond(request: httpx.Request):
        nonlocal polls
        if request.url.path.endswith("/setMyCommands"):
            if registration_fails:
                return httpx.Response(400, json={"ok": False, "description": f"Rejected {request.url}"})
            return None
        assert request.url.path.endswith("/getUpdates")
        polls += 1
        if polls == 2:
            raise asyncio.CancelledError
        return httpx.Response(200, json={"ok": True, "result": []})

    api = FakeAPI(respond)
    channel = telegram(api, "ws://127.0.0.1:1/ws")
    async with channel.http:
        with pytest.raises(asyncio.CancelledError):
            await channel.run()

    assert [request.url.path.rsplit("/", 1)[-1] for request in api.requests] == [
        "setMyCommands",
        "getUpdates",
        "getUpdates",
    ]
    [payload] = api.json_bodies("/setMyCommands")
    assert payload == {
        "commands": [
            {"command": name, "description": HELP.split(f"/{name}: ", 1)[1].splitlines()[0]}
            for name in ("status", "persona", "voice", "memories", "forget", "help")
        ]
    }
    if registration_fails:
        assert "Telegram command registration failed" in caplog.text
        assert "<token>" in caplog.text
        assert TG_TOKEN not in caplog.text
    else:
        assert "Telegram command registration failed" not in caplog.text


async def test_telegram_text_round_trip(core):
    url, llm, hub = core
    api = FakeAPI(tg_updates(tg_message(TG_OWNER, text="echo: Hi from Telegram")))
    ch = telegram(api, url)
    assert await ch.poll_once(timeout=0) == 1
    assert ch.offset == 101
    sent = api.json_bodies("/sendMessage")
    assert sent == [{"chat_id": TG_OWNER, "text": "Hi from Telegram"}]
    assert api.json_bodies("/sendChatAction") == [{"chat_id": TG_OWNER, "action": "typing"}]
    assert all(f"/bot{TG_TOKEN}/" in r.url.path for r in api.requests)
    # the next poll confirms the update with the offset
    await ch.poll_once(timeout=0)
    assert api.json_bodies("/getUpdates")[-1]["offset"] == 101
    assert hub.history["hikari"][-1] == {"role": "assistant", "content": "Hi from Telegram"}


async def test_telegram_ignores_chats_not_on_the_allowlist(core, caplog):
    url, llm, _ = core
    api = FakeAPI(tg_updates(tg_message("999", text="hello")))
    with caplog.at_level(logging.INFO, "hikari.bridge.telegram"):
        await telegram(api, url).poll_once(timeout=0)
    assert not llm.calls
    assert [r.url.path.rsplit("/", 1)[-1] for r in api.requests] == ["getUpdates"]
    assert "999" in caplog.text


async def test_telegram_voice_note_round_trip(core):
    url, llm, _ = core
    api = FakeAPI(tg_updates(tg_message(TG_OWNER, voice={"file_id": "F1", "duration": 2, "mime_type": "audio/ogg"})))
    await telegram(api, url).poll_once(timeout=0)
    assert llm.calls[-1][-1]["content"].startswith("(mock) 2.0 seconds of speech")
    assert api.json_bodies("/sendMessage")[0]["text"].startswith("Hi! It's really nice")
    voice = next(r for r in api.requests if r.url.path.endswith("/sendVoice"))
    assert b"OGG-REPLY" in voice.content and TG_OWNER.encode() in voice.content


async def test_telegram_voice_replies_off(core):
    url, _, _ = core
    api = FakeAPI(tg_updates(tg_message(TG_OWNER, voice={"file_id": "F1"})))
    await telegram(api, url, voice_replies="off").poll_once(timeout=0)
    assert api.json_bodies("/sendMessage") and not any(r.url.path.endswith("/sendVoice") for r in api.requests)


async def test_telegram_start_command_does_not_reach_the_core(core):
    url, llm, _ = core
    api = FakeAPI(tg_updates(tg_message(TG_OWNER, text="/start")))
    await telegram(api, url).poll_once(timeout=0)
    assert not llm.calls and "Hikari" in api.json_bodies("/sendMessage")[0]["text"]


async def test_telegram_errors_never_log_the_token(caplog):
    api = FakeAPI(lambda r: httpx.Response(401, json={"ok": False, "description": "Unauthorized"}))
    ch = telegram(api, "ws://127.0.0.1:1/ws")
    with pytest.raises(httpx.HTTPStatusError) as e:
        await ch.poll_once(timeout=0)
    assert TG_TOKEN not in ch._redact(e.value) and "Unauthorized" in str(e.value)
    assert ch._redact(f"https://api.telegram.org/bot{TG_TOKEN}/getMe") == "https://api.telegram.org/bot<token>/getMe"


def test_telegram_config_fails_closed():
    with pytest.raises(ValueError, match="HIKARI_TELEGRAM_ALLOW"):
        TelegramConfig(token="t")


class SlowFakeCore:
    """Lightweight fake core returning a canned Reply (or raising CoreError) once `release` is set."""

    def __init__(self, reply_text: str = "Ready!", error: CoreError | None = None) -> None:
        self.reply_text = reply_text
        self.error = error
        self.release = asyncio.Event()

    async def ask_text(self, text: str) -> Reply:
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return Reply(text=self.reply_text)


def telegram_with_core(api: FakeAPI, fake_core: SlowFakeCore, http: httpx.AsyncClient | None = None) -> TelegramChannel:
    relay = Relay(fake_core, decode=fake_decode, encode=fake_encode)  # type: ignore[arg-type]
    return TelegramChannel(
        TelegramConfig(token=TG_TOKEN, allow=frozenset({TG_OWNER})),
        relay,
        http=http or api.client(),
    )


async def test_telegram_keeps_typing_while_core_thinks_and_stops_after_reply(monkeypatch):
    monkeypatch.setattr(telegram_mod, "TYPING_INTERVAL_S", 0.02)
    fake_core = SlowFakeCore(reply_text="All done!")
    updates = tg_updates(tg_message(TG_OWNER, text="slow question"))
    typing_calls = 0

    def handler(request: httpx.Request):
        nonlocal typing_calls
        if request.url.path.endswith("/sendChatAction"):
            typing_calls += 1
            if typing_calls >= 3:
                fake_core.release.set()
            return None
        return updates(request)

    api = FakeAPI(handler)
    ch = telegram_with_core(api, fake_core)
    before_tasks = set(asyncio.all_tasks())
    async with ch.http:
        assert await asyncio.wait_for(ch.poll_once(timeout=0), timeout=5) == 1

    assert api.json_bodies("/sendMessage") == [{"chat_id": TG_OWNER, "text": "All done!"}]
    first_reply = next(i for i, request in enumerate(api.requests) if request.url.path.endswith("/sendMessage"))
    assert all(not request.url.path.endswith("/sendChatAction") for request in api.requests[first_reply + 1 :])
    typing_bodies = api.json_bodies("/sendChatAction")
    assert len(typing_bodies) >= 3
    assert all(body == {"chat_id": TG_OWNER, "action": "typing"} for body in typing_bodies)

    count_after = len(typing_bodies)
    await asyncio.sleep(telegram_mod.TYPING_INTERVAL_S * 5)
    assert len(api.json_bodies("/sendChatAction")) == count_after
    assert set(asyncio.all_tasks()) == before_tasks


async def test_telegram_typing_stops_after_core_error(monkeypatch):
    monkeypatch.setattr(telegram_mod, "TYPING_INTERVAL_S", 0.02)
    fake_core = SlowFakeCore(error=CoreError("core down"))
    updates = tg_updates(tg_message(TG_OWNER, text="hello?"))
    typing_calls = 0

    def handler(request: httpx.Request):
        nonlocal typing_calls
        if request.url.path.endswith("/sendChatAction"):
            typing_calls += 1
            if typing_calls >= 2:
                fake_core.release.set()
            return None
        return updates(request)

    api = FakeAPI(handler)
    ch = telegram_with_core(api, fake_core)
    before_tasks = set(asyncio.all_tasks())
    async with ch.http:
        assert await asyncio.wait_for(ch.poll_once(timeout=0), timeout=5) == 1

    sent = api.json_bodies("/sendMessage")
    assert len(sent) == 1 and "pnpm core" in sent[0]["text"]
    count_after = len(api.json_bodies("/sendChatAction"))
    assert count_after >= 2

    await asyncio.sleep(telegram_mod.TYPING_INTERVAL_S * 5)
    assert len(api.json_bodies("/sendChatAction")) == count_after
    assert set(asyncio.all_tasks()) == before_tasks


@pytest.mark.parametrize(
    "typing_response",
    [
        "http_500",
        "invalid_json",
    ],
)
async def test_telegram_failed_typing_does_not_affect_reply(monkeypatch, caplog, typing_response):
    monkeypatch.setattr(telegram_mod, "TYPING_INTERVAL_S", 0.02)
    fake_core = SlowFakeCore(reply_text="Still here!")
    updates = tg_updates(tg_message(TG_OWNER, text="ping"))
    typing_calls = 0

    def handler(request: httpx.Request):
        nonlocal typing_calls
        if request.url.path.endswith("/sendChatAction"):
            typing_calls += 1
            if typing_calls >= 2:
                fake_core.release.set()
            if typing_response == "http_500":
                return httpx.Response(500, json={"ok": False, "description": f"boom {request.url}"})
            return httpx.Response(200, headers={"content-type": "application/json"}, content=b"{not json")
        return updates(request)

    api = FakeAPI(handler)
    ch = telegram_with_core(api, fake_core)
    before_tasks = set(asyncio.all_tasks())
    with caplog.at_level(logging.DEBUG, "hikari.bridge.telegram"):
        async with ch.http:
            assert await asyncio.wait_for(ch.poll_once(timeout=0), timeout=5) == 1

    assert api.json_bodies("/sendMessage") == [{"chat_id": TG_OWNER, "text": "Still here!"}]
    count_after = len(api.json_bodies("/sendChatAction"))
    assert count_after >= 2
    assert "typing failed" in caplog.text
    assert TG_TOKEN not in caplog.text
    if typing_response == "http_500":
        assert "<token>" in caplog.text

    await asyncio.sleep(telegram_mod.TYPING_INTERVAL_S * 5)
    assert len(api.json_bodies("/sendChatAction")) == count_after
    assert set(asyncio.all_tasks()) == before_tasks


async def test_telegram_slow_typing_does_not_block_reply():
    fake_core = SlowFakeCore(reply_text="Instant!")
    fake_core.release.set()
    typing_started = asyncio.Event()
    never_finish = asyncio.Event()
    updates = tg_updates(tg_message(TG_OWNER, text="hi"))
    api = FakeAPI(updates)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendChatAction"):
            api.requests.append(request)
            typing_started.set()
            await never_finish.wait()
        return api(request)

    ch = telegram_with_core(api, fake_core, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    before_tasks = set(asyncio.all_tasks())
    async with ch.http:
        assert await asyncio.wait_for(ch.poll_once(timeout=0), timeout=5) == 1

    assert typing_started.is_set()
    assert api.json_bodies("/sendMessage") == [{"chat_id": TG_OWNER, "text": "Instant!"}]
    assert set(asyncio.all_tasks()) == before_tasks


async def test_telegram_stalled_typing_times_out_and_recovers(monkeypatch):
    monkeypatch.setattr(telegram_mod, "TYPING_INTERVAL_S", 0.06)
    monkeypatch.setattr(telegram_mod, "TYPING_TIMEOUT_S", 0.02)
    fake_core = SlowFakeCore(reply_text="Recovered!")
    updates = tg_updates(tg_message(TG_OWNER, text="still typing?"))
    api = FakeAPI(updates)
    never_finish = asyncio.Event()
    first_cancelled = asyncio.Event()
    typing_attempts = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal typing_attempts
        if request.url.path.endswith("/sendChatAction"):
            typing_attempts += 1
            if typing_attempts == 1:
                api.requests.append(request)
                try:
                    await never_finish.wait()
                except asyncio.CancelledError:
                    first_cancelled.set()
                    raise
            response = api(request)
            fake_core.release.set()
            return response
        return api(request)

    ch = telegram_with_core(api, fake_core, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    before_tasks = set(asyncio.all_tasks())
    async with ch.http:
        assert await asyncio.wait_for(ch.poll_once(timeout=0), timeout=5) == 1

    assert first_cancelled.is_set()
    assert typing_attempts >= 2
    assert api.json_bodies("/sendMessage") == [{"chat_id": TG_OWNER, "text": "Recovered!"}]
    assert set(asyncio.all_tasks()) == before_tasks


async def test_telegram_voice_download_keeps_typing_and_stops_on_error(monkeypatch):
    monkeypatch.setattr(telegram_mod, "TYPING_INTERVAL_S", 0.02)
    fake_core = SlowFakeCore()
    release_download = asyncio.Event()
    updates = tg_updates(tg_message(TG_OWNER, voice={"file_id": "F1"}))
    api = FakeAPI(updates)
    typing_calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal typing_calls
        if request.url.path.endswith("/sendChatAction"):
            typing_calls += 1
            if typing_calls >= 2:
                release_download.set()
            return api(request)
        if request.url.path.endswith("/getFile"):
            api.requests.append(request)
            await release_download.wait()
            return httpx.Response(500, json={"ok": False, "description": "file gone"})
        return api(request)

    ch = telegram_with_core(api, fake_core, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    before_tasks = set(asyncio.all_tasks())
    async with ch.http:
        assert await asyncio.wait_for(ch.poll_once(timeout=0), timeout=5) == 1

    assert api.json_bodies("/sendMessage") == [
        {"chat_id": TG_OWNER, "text": "(I couldn't download that voice note. Try again?)"}
    ]
    count_after = len(api.json_bodies("/sendChatAction"))
    assert count_after >= 2

    await asyncio.sleep(telegram_mod.TYPING_INTERVAL_S * 5)
    assert len(api.json_bodies("/sendChatAction")) == count_after
    assert set(asyncio.all_tasks()) == before_tasks


async def test_telegram_stops_typing_before_slow_voice_encoding(monkeypatch):
    monkeypatch.setattr(telegram_mod, "TYPING_INTERVAL_S", 0.01)
    fake_core = SlowFakeCore(reply_text="Here you go!")
    fake_core.release.set()

    async def ask_text(text: str) -> Reply:
        return Reply(text="Here you go!", pcm=[b"pcm"], sample_rate=24000)

    fake_core.ask_text = ask_text
    encode_started = asyncio.Event()
    finish_encode = asyncio.Event()

    async def slow_encode(pcm: bytes, rate: int) -> bytes:
        assert pcm == b"pcm" and rate == 24000
        encode_started.set()
        await finish_encode.wait()
        return b"OGG-REPLY"

    relay = Relay(fake_core, decode=fake_decode, encode=slow_encode, voice_replies="always")  # type: ignore[arg-type]
    api = FakeAPI(tg_updates(tg_message(TG_OWNER, text="say it")))
    ch = TelegramChannel(TelegramConfig(token=TG_TOKEN, allow=frozenset({TG_OWNER})), relay, http=api.client())
    before_tasks = set(asyncio.all_tasks())

    async with ch.http:
        poll_task = asyncio.create_task(ch.poll_once(timeout=0))
        await asyncio.wait_for(encode_started.wait(), timeout=5)
        await asyncio.sleep(telegram_mod.TYPING_INTERVAL_S * 3)
        finish_encode.set()
        assert await asyncio.wait_for(poll_task, timeout=5) == 1

    first_reply = next(i for i, request in enumerate(api.requests) if request.url.path.endswith("/sendMessage"))
    assert all(not request.url.path.endswith("/sendChatAction") for request in api.requests[first_reply + 1 :])
    assert api.json_bodies("/sendMessage") == [{"chat_id": TG_OWNER, "text": "Here you go!"}]
    assert len([request for request in api.requests if request.url.path.endswith("/sendVoice")]) == 1
    assert set(asyncio.all_tasks()) == before_tasks


async def test_telegram_cancellation_cleans_up_typing_task(monkeypatch):
    monkeypatch.setattr(telegram_mod, "TYPING_INTERVAL_S", 0.02)
    fake_core = SlowFakeCore()  # never released
    enough_typing = asyncio.Event()
    updates = tg_updates(tg_message(TG_OWNER, text="wait forever"))
    typing_calls = 0

    def handler(request: httpx.Request):
        nonlocal typing_calls
        if request.url.path.endswith("/sendChatAction"):
            typing_calls += 1
            if typing_calls >= 2:
                enough_typing.set()
            return None
        return updates(request)

    api = FakeAPI(handler)
    ch = telegram_with_core(api, fake_core)
    before_tasks = set(asyncio.all_tasks())
    async with ch.http:
        run_task = asyncio.create_task(ch.run())
        await asyncio.wait_for(enough_typing.wait(), timeout=5)
        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task

    count_after = len(api.json_bodies("/sendChatAction"))
    assert count_after >= 2
    assert not api.json_bodies("/sendMessage")

    await asyncio.sleep(telegram_mod.TYPING_INTERVAL_S * 5)
    assert len(api.json_bodies("/sendChatAction")) == count_after
    assert set(asyncio.all_tasks()) == before_tasks


async def test_telegram_cancellation_while_typing_context_exits_propagates():
    api = FakeAPI(tg_updates(tg_message(TG_OWNER, text="finish")))
    typing_started = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendChatAction"):
            api.requests.append(request)
            typing_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                run_task.cancel()
                raise
        return api(request)

    class ImmediateRelay:
        async def handle(self, channel, chat, *, text=None, voice=None):
            return None

    ch = TelegramChannel(
        TelegramConfig(token=TG_TOKEN, allow=frozenset({TG_OWNER})),
        ImmediateRelay(),  # type: ignore[arg-type]
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    async with ch.http:
        run_task = asyncio.create_task(ch.run())
        await asyncio.wait_for(typing_started.wait(), timeout=5)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run_task, timeout=5)


# ---------- shared ----------


async def test_messages_from_both_platforms_are_answered_in_order(core):
    url, llm, _ = core
    client = CoreClient(url, timeout_s=20)
    replies = await asyncio.gather(*(client.ask_text(f"echo: number {i}") for i in range(4)))
    assert [r.text for r in replies] == [f"number {i}" for i in range(4)]
    assert all(r.reason == "complete" for r in replies)


def test_split_message():
    text = ("This is a sentence. " * 30).strip()
    parts = split_message(text, 100)
    assert all(len(p) <= 100 for p in parts) and " ".join(parts) == text
    assert all(p.endswith(".") for p in parts)
    assert split_message("short", 100) == ["short"]
    assert split_message("x" * 250, 100) == ["x" * 100, "x" * 100, "x" * 50]


def test_parse_allowlist():
    assert parse_allowlist("+91 98765-43210, 15550001111;  ") == frozenset({OWNER, "15550001111"})
    assert parse_allowlist(None) == frozenset()


def test_seen_drops_repeats_and_forgets_old_ids():
    s = Seen(size=2)
    assert s.add("a") and not s.add("a") and s.add("b") and s.add("c") and s.add("a")


def test_cli_enables_platforms_by_token():
    env = {"HIKARI_TELEGRAM_TOKEN": TG_TOKEN}
    wa, tg = build(parse_args(["--telegram-allow", TG_OWNER]), env)
    assert wa is None and tg is not None and tg.cfg.allow == {TG_OWNER}
    with pytest.raises(ValueError, match="nothing to do"):
        build(parse_args([]), {})
    with pytest.raises(ValueError, match="HIKARI_WHATSAPP_APP_SECRET"):
        build(
            parse_args(["--whatsapp-allow", OWNER, "--whatsapp-phone-number-id", PHONE_ID]),
            {"HIKARI_WHATSAPP_TOKEN": "t"},
        )


@pytest.mark.skipif(ffmpeg_path() is None, reason="ffmpeg isn't installed")
async def test_voice_codec_round_trip():
    t = np.arange(24000) / 24000
    pcm = (0.3 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2").tobytes()
    ogg = await encode_voice(pcm, 24000)
    assert ogg[:4] == b"OggS" and b"OpusHead" in ogg[:200]
    back = await decode_voice(ogg)
    assert abs(len(back) - 16000) < 1600 and np.abs(back).max() > 0.1
    with pytest.raises(VoiceUnavailable):
        await decode_voice(b"not audio")


def test_env_file(tmp_path):
    f = tmp_path / ".env"
    f.write_text(
        "# comment\nexport HIKARI_TELEGRAM_TOKEN='123:abc'\nHIKARI_TELEGRAM_ALLOW = 42, 43\n"
        'HIKARI_CORE_URL="ws://x/ws"\nEMPTY=\nnot a line\n'
    )
    env = {"HIKARI_CORE_URL": "ws://already-set/ws"}
    assert load_env_file(f, env) == 2
    assert env == {
        "HIKARI_CORE_URL": "ws://already-set/ws",
        "HIKARI_TELEGRAM_TOKEN": "123:abc",
        "HIKARI_TELEGRAM_ALLOW": "42, 43",
    }
    assert load_env_file(tmp_path / "missing", env) == 0


async def test_whatsapp_profile_photo_upload():
    def meta(request: httpx.Request):
        if request.url.path.endswith("/APP1/uploads"):
            return httpx.Response(200, json={"id": "upload:SESSION"})
        if request.url.path.endswith("/upload:SESSION"):
            return httpx.Response(200, json={"h": "HANDLE"})
        return None

    api = FakeAPI(meta)
    await whatsapp(api, "ws://127.0.0.1:1/ws").set_profile_photo(b"\xff\xd8JPEG", "APP1")
    opened, sent, profile = api.requests
    assert opened.url.params["file_length"] == "6" and opened.url.params["file_type"] == "image/jpeg"
    assert "wa-token" not in str(opened.url)  # the token travels in a header, never in a URL
    assert sent.headers["authorization"] == "OAuth wa-token" and sent.headers["file_offset"] == "0"
    assert sent.content == b"\xff\xd8JPEG"
    assert profile.url.path == f"/v23.0/{PHONE_ID}/whatsapp_business_profile"
    assert json.loads(profile.content) == {"messaging_product": "whatsapp", "profile_picture_handle": "HANDLE"}


@pytest.mark.skipif(ffmpeg_path() is None, reason="ffmpeg isn't installed")
async def test_reze_avatar_becomes_a_square_jpeg():
    from hikari_core.bridges.__main__ import DEFAULT_PHOTO
    from hikari_core.bridges.voice import profile_jpeg

    jpeg = await profile_jpeg(DEFAULT_PHOTO.read_bytes())
    assert jpeg[:2] == b"\xff\xd8" and len(jpeg) > 10_000


async def test_whatsapp_logs_failed_deliveries(core, caplog):
    url, llm, _ = core
    status = {"status": "failed", "errors": [{"code": 131047, "title": "Re-engagement message"}]}
    body = json.dumps(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {"metadata": {"phone_number_id": PHONE_ID}, "statuses": [status]},
                        }
                    ]
                }
            ]
        }
    ).encode()
    with caplog.at_level(logging.WARNING, "hikari.bridge.whatsapp"):
        r = await post_webhook(whatsapp(FakeAPI(), url), body, sign(body))
    assert r.status_code == 200 and not llm.calls
    assert "131047: Re-engagement message" in caplog.text


# ---------- chat commands ----------


def test_parse_command():
    assert parse_command("/Persona  reze ") == ("persona", "reze")
    assert parse_command("/help@HikariBot") == ("help", "")
    assert parse_command("hello /help") is None
    assert parse_command("/") is None and parse_command("/123") is None and parse_command(None) is None


def make_packs(root) -> None:
    for pid, name, persona in (("reze", "Reze", "# Reze\nBomb girl."), ("makima", "Makima", "# Makima\nControl.")):
        (root / pid).mkdir()
        (root / pid / "character.json").write_text(
            json.dumps({"id": pid, "displayName": name, "persona": "persona.md", "defaultLanguage": "hinglish"})
        )
        (root / pid / "persona.md").write_text(persona)
    (root / "broken").mkdir()
    (root / "broken" / "character.json").write_text("{not json")


def test_load_packs_skips_broken(tmp_path):
    make_packs(tmp_path)
    packs = load_packs(tmp_path)
    assert sorted(packs) == ["makima", "reze"]
    assert packs["reze"].display_name == "Reze" and "Bomb girl" in packs["reze"].persona


def test_real_character_packs_load():
    packs = load_packs()
    assert "reze" in packs and packs["reze"].persona
    assert packs["reze"].voice == {"engine": "hima", "voiceId": "Meera"}


def wa_text(text: str, msg_id: str) -> bytes:
    return wa_body(OWNER, {"type": "text", "text": {"body": text}}, msg_id=msg_id)


async def test_help_and_unknown_commands(core):
    url, llm, _ = core
    api = FakeAPI()
    ch = whatsapp(api, url)
    body = wa_text("/help", "wamid.c1")
    await post_webhook(ch, body, sign(body))
    assert not llm.calls and "/persona" in sent_texts(api)[0]
    assert "/memories" in sent_texts(api)[0] and "/forget" in sent_texts(api)[0]
    body = wa_text("/shrug ok", "wamid.c2")  # not a bridge command: Hikari gets it
    await post_webhook(ch, body, sign(body))
    assert llm.calls[-1][-1]["content"] == "/shrug ok"


async def test_persona_lists_and_switches(core, tmp_path):
    url, llm, hub = core
    make_packs(tmp_path)
    api = FakeAPI()
    ch = whatsapp(api, url, packs=lambda: load_packs(tmp_path))
    for i, text in enumerate(("/persona", "/persona nobody", "/persona Makima", "/status", "echo: hi")):
        body = wa_text(text, f"wamid.p{i}")
        await post_webhook(ch, body, sign(body))
    listing, unknown, switched, status, reply = sent_texts(api)
    assert listing.startswith("Characters: makima, reze")
    assert "nobody" in unknown
    assert switched == "Switched to Makima."
    assert hub.character.id == "makima" and "Control." in hub.character.persona
    assert "online" in status and "Makima" in status
    # her next turn uses the new persona (the echo LLM repeats the English reminder a Hinglish character gets)
    assert reply.startswith("hi") and "Control." in llm.calls[-1][0]["content"]


async def test_persona_forwards_pack_voice(core, tmp_path):
    url, _, hub = core

    class RecordingTTS(MockTTS):
        def __init__(self) -> None:
            super().__init__()
            self.voices: list[str | None] = []

        def synthesize(self, text: str, language: str, voice: str | None = None):
            self.voices.append(voice)
            return super().synthesize(text, language, voice)

    tts = RecordingTTS()
    hub.engines.tts = tts

    voiced = tmp_path / "voiced"
    voiced.mkdir()
    (voiced / "character.json").write_text(
        json.dumps(
            {
                "id": "voiced",
                "displayName": "Voiced",
                "persona": "persona.md",
                "voice": {"engine": "kokoro", "voiceId": "af_heart"},
            }
        )
    )
    (voiced / "persona.md").write_text("# Voiced")

    silent = tmp_path / "silent"
    silent.mkdir()
    (silent / "character.json").write_text(
        json.dumps({"id": "silent", "displayName": "Silent", "persona": "p.md", "voice": "not-an-object"})
    )
    (silent / "p.md").write_text("# Silent")

    malformed = tmp_path / "malformed"
    malformed.mkdir()
    (malformed / "character.json").write_text(
        json.dumps(
            {
                "id": "malformed",
                "displayName": "Malformed",
                "persona": "p.md",
                "voice": {"engine": "kokoro", "voiceId": 123},
            }
        )
    )
    (malformed / "p.md").write_text("# Malformed")

    packs = load_packs(tmp_path)
    assert packs["voiced"].voice == {"engine": "kokoro", "voiceId": "af_heart"}
    assert packs["silent"].voice is None
    assert packs["malformed"].voice is None

    api = FakeAPI()
    ch = whatsapp(api, url, packs=lambda: load_packs(tmp_path))
    for i, text in enumerate(
        ("/persona voiced", "echo: hello", "/persona malformed", "echo: still works", "/persona silent")
    ):
        body = wa_text(text, f"wamid.pv{i}")
        await post_webhook(ch, body, sign(body))

    assert "Switched to Malformed." in sent_texts(api)
    assert hub.character.id == "silent" and hub.character.voice_id is None
    assert "af_heart" in tts.voices
    first_none = tts.voices.index(None)
    assert all(v == "af_heart" for v in tts.voices[:first_none])
    assert all(v is None for v in tts.voices[first_none:])


async def test_voice_command_overrides_per_chat(core):
    url, llm, _ = core
    api = FakeAPI(tg_updates(tg_message(TG_OWNER, text="/voice on"), tg_message(TG_OWNER, text="echo: hey")))
    ch = telegram(api, url, voice_replies="off")
    await ch.poll_once(timeout=0)
    assert api.json_bodies("/sendMessage")[0]["text"] == "Voice replies: always."
    assert any(r.url.path.endswith("/sendVoice") for r in api.requests)  # a text message got a voice note back
    assert ch.relay.voice_mode(ch, "other-chat") == "off"


async def test_status_when_core_is_down():
    api = FakeAPI()
    ch = whatsapp(api, "ws://127.0.0.1:1/ws")
    body = wa_text("/status", "wamid.s1")
    await post_webhook(ch, body, sign(body))
    assert "pnpm core" in sent_texts(api)[0] and "Voice replies: mirror" in sent_texts(api)[0]


# ---------- memories: /memories and /forget ----------

DAY = 1_765_000_000_000  # a fixed timestamp in ms, so "newest first" is deterministic


def remember(hub, text: str, *, when: int = DAY, namespace: str = "hikari", kind: str = "fact"):
    return hub.memory.upsert({"namespace": namespace, "kind": kind, "text": text, "updatedAt": when})


class FakeChannel:
    """A channel that keeps what the relay sends. A small `max_len` makes the splitting visible."""

    name = "fake"

    def __init__(self, max_len: int = 4096, fail_on_send: int | None = None) -> None:
        self.max_len = max_len
        self.sent: list[str] = []
        self.fail_on_send = fail_on_send

    async def send_text(self, chat: str, text: str) -> None:
        if self.fail_on_send == len(self.sent) + 1:
            raise RuntimeError("simulated channel delivery failure")
        self.sent.append(text)

    async def send_voice(self, chat: str, ogg: bytes) -> None:
        raise AssertionError("these tests never ask for voice")


def test_short_date_formats_and_ignores_missing_timestamps():
    assert short_date(DAY) == "6 Dec"
    assert short_date(0) == "" and short_date(None) == "" and short_date("soon") == ""


async def test_memories_lists_the_character_newest_first(core):
    url, llm, hub = core
    remember(hub, "lives in Delhi", when=DAY)
    remember(hub, "likes masala chai", when=DAY + 1000)
    remember(hub, "works at a hospital", when=DAY + 2000)
    api = FakeAPI()
    ch = whatsapp(api, url)
    body = wa_text("/memories", "wamid.mem1")
    await post_webhook(ch, body, sign(body))
    [text] = sent_texts(api)
    lines = text.splitlines()
    assert lines[0] == "Memories (3):"
    assert lines[1].startswith("1. works at a hospital — fact, 6 Dec")
    assert lines[2].startswith("2. likes masala chai")
    assert lines[3].startswith("3. lives in Delhi")
    assert lines[-1] == "Delete one with /forget <number>."
    assert not llm.calls  # a bridge command, never a turn


async def test_memories_shows_at_most_ten(core):
    url, _, hub = core
    for i in range(12):
        remember(hub, f"memory {i}", when=DAY + i)
    relay = Relay(CoreClient(url, timeout_s=20))
    ch = FakeChannel()
    await relay.handle(ch, "chat", text="/memories")
    lines = ch.sent[0].splitlines()
    assert lines[0] == "Memories (12):"
    assert [line.split(".", 1)[0] for line in lines[1:11]] == [str(n) for n in range(1, 11)]
    assert "Showing 10 of 12. Search with /memories <words>." in lines


async def test_memories_searches_with_the_words_after_the_command(core):
    url, _, hub = core
    remember(hub, "likes masala chai")
    remember(hub, "lives in Pune")
    api = FakeAPI()
    ch = whatsapp(api, url)
    body = wa_text("/memories chai", "wamid.mem2")
    await post_webhook(ch, body, sign(body))
    [text] = sent_texts(api)
    assert text.startswith("Memories matching 'chai' (1):")
    assert "masala chai" in text and "Pune" not in text


async def test_memories_when_there_is_nothing_to_show(core):
    url, _, hub = core
    api = FakeAPI()
    ch = whatsapp(api, url)
    for i, text in enumerate(("/memories", "/memories zzzz")):
        body = wa_text(text, f"wamid.mem3{i}")
        await post_webhook(ch, body, sign(body))
    empty, no_match = sent_texts(api)
    assert empty == "Nothing remembered for this character yet. She saves things as you talk."
    assert no_match == "No memories match 'zzzz'."


async def test_forget_deletes_the_numbered_memory_by_its_id(core):
    url, _, hub = core
    delhi = remember(hub, "lives in Delhi", when=DAY)
    chai = remember(hub, "likes masala chai", when=DAY + 1000)
    api = FakeAPI()
    ch = whatsapp(api, url)
    for i, text in enumerate(("/memories", "/forget 1")):
        body = wa_text(text, f"wamid.fg{i}")
        await post_webhook(ch, body, sign(body))
    listing, first = sent_texts(api)
    assert "1. likes masala chai" in listing  # newest first
    assert first == "Forgotten: likes masala chai\n1 left in that list."
    assert hub.memory.get(chai.id) is None and hub.memory.get(delhi.id) is not None
    # Keep the original displayed numbers.
    body = wa_text("/forget 2", "wamid.fg2")
    await post_webhook(ch, body, sign(body))
    assert sent_texts(api)[-1] == "Forgotten: lives in Delhi\nThat was the last one in the list."
    assert hub.memory.get(delhi.id) is None


async def test_forget_needs_the_list_and_a_number_from_it(core):
    url, _, hub = core
    kept = remember(hub, "the only memory")
    api = FakeAPI()
    ch = whatsapp(api, url)
    for i, text in enumerate(("/forget 1", "/memories", "/forget 2", "/forget ²", "/forget 0", "/forget #1")):
        body = wa_text(text, f"wamid.fb{i}")
        await post_webhook(ch, body, sign(body))
    no_list, _, too_high, not_a_number, zero, done = sent_texts(api)
    assert no_list == "Run /memories first, then /forget <number> from that list."
    assert too_high == "That number is unavailable. Run /memories again."
    assert not_a_number == "Use /forget <number> from the last /memories list."
    assert zero == too_high
    assert done.startswith("Forgotten: the only memory")
    assert hub.memory.get(kept.id) is None


async def test_forget_is_isolated_by_platform_and_chat(core):
    url, _, hub = core
    kept = remember(hub, "lives in Delhi")
    relay = Relay(CoreClient(url, timeout_s=20))
    wa, tg, other = FakeChannel(), FakeChannel(), FakeChannel()
    wa.name, tg.name, other.name = "whatsapp", "telegram", "whatsapp"
    await relay.handle(wa, "919876543210", text="/memories")
    await relay.handle(tg, "424242", text="/forget 1")
    await relay.handle(other, "15550001111", text="/forget 1")
    assert "Run /memories first" in tg.sent[-1] and "Run /memories first" in other.sent[-1]
    assert hub.memory.get(kept.id) is not None  # nothing deleted from another chat
    await relay.handle(wa, "919876543210", text="/forget 1")
    assert wa.sent[-1].startswith("Forgotten: lives in Delhi")
    assert hub.memory.get(kept.id) is None


async def test_memories_splits_a_long_list_to_fit_the_platform(core):
    url, _, hub = core
    markers = ("alpha-memory", "beta-memory", "gamma-memory")
    for i, marker in enumerate(markers):
        remember(hub, f"{marker} " + "with quite a few more words in it " * 2, when=DAY + i)
    relay = Relay(CoreClient(url, timeout_s=20))
    ch = FakeChannel(max_len=80)
    await relay.handle(ch, "chat", text="/memories")
    assert len(ch.sent) > 1  # it did not fit in one message
    assert all(0 < len(part) <= 80 for part in ch.sent)
    joined = " ".join(ch.sent)
    assert all(marker in joined for marker in markers)  # nothing lost


async def test_memories_follow_the_character_this_bridge_selected(core, tmp_path):
    url, _, hub = core
    make_packs(tmp_path)
    remember(hub, "likes masala chai", namespace="hikari")
    remember(hub, "hates the bomb", namespace="reze", when=DAY + 5000)
    api = FakeAPI()
    ch = whatsapp(api, url, packs=lambda: load_packs(tmp_path))
    for i, text in enumerate(("/memories", "/persona reze", "/memories")):
        body = wa_text(text, f"wamid.ns{i}")
        await post_webhook(ch, body, sign(body))
    hikari_list, switched, reze_list = sent_texts(api)
    assert "masala chai" in hikari_list and "hates the bomb" not in hikari_list
    assert switched == "Switched to Reze."
    assert "hates the bomb" in reze_list and "masala chai" not in reze_list


async def test_empty_memory_search_invalidates_the_previous_selection(core):
    url, _, hub = core
    item = remember(hub, "likes masala chai")
    relay = Relay(CoreClient(url, timeout_s=20))
    ch = FakeChannel()
    await relay.handle(ch, "chat", text="/memories")
    await relay.handle(ch, "chat", text="/memories no-such-memory")
    await relay.handle(ch, "chat", text="/forget 1")
    assert hub.memory.get(item.id) is not None
    assert "Run /memories first" in ch.sent[-1]


async def test_partial_memory_list_delivery_never_publishes_numbered_picks(core):
    url, _, hub = core
    remember(hub, "first memory " + "long text " * 8, when=DAY + 2)
    remember(hub, "second memory " + "long text " * 8, when=DAY + 1)
    relay = Relay(CoreClient(url, timeout_s=20))
    ch = FakeChannel(max_len=45, fail_on_send=2)
    await relay.handle(ch, "chat", text="/memories")
    assert len(ch.sent) == 1
    ch.fail_on_send = None
    await relay.handle(ch, "chat", text="/forget 1")
    assert any("Run /memories first" in s for s in ch.sent)


async def test_failed_confirmation_never_repeats_a_completed_delete(core):
    url, _, hub = core
    first = remember(hub, "first memory", when=DAY + 2)
    second = remember(hub, "second memory", when=DAY + 1)
    relay = Relay(CoreClient(url, timeout_s=20))
    ch = FakeChannel()
    await relay.handle(ch, "chat", text="/memories")
    ch.fail_on_send = len(ch.sent) + 1  # the next /forget confirmation fails once
    await relay.handle(ch, "chat", text="/forget 1")
    assert hub.memory.get(first.id) is None and hub.memory.get(second.id) is not None
    hub.memory.upsert(first.to_item())
    ch.fail_on_send = None
    await relay.handle(ch, "chat", text="/forget 1")
    assert hub.memory.get(first.id) is not None and hub.memory.get(second.id) is not None
    assert "unavailable" in ch.sent[-1]


async def test_concurrent_forgets_in_one_chat_preserve_other_selections(core):
    url, _, hub = core
    first = remember(hub, "first memory", when=DAY + 2)
    second = remember(hub, "second memory", when=DAY + 1)
    relay = Relay(CoreClient(url, timeout_s=20))
    ch = FakeChannel()
    await relay.handle(ch, "chat", text="/memories")
    await asyncio.gather(
        relay.handle(ch, "chat", text="/forget 1"),
        relay.handle(ch, "chat", text="/forget 1"),
    )
    assert hub.memory.get(first.id) is None and hub.memory.get(second.id) is not None
    assert sum(message.startswith("Forgotten:") for message in ch.sent) == 1


async def test_memories_explains_core_problems(core):
    url, _, hub = core
    api = FakeAPI()
    ch = whatsapp(api, url)
    hub.memory = None  # the core was started with --no-memory
    body = wa_text("/memories", "wamid.err1")
    await post_webhook(ch, body, sign(body))
    [text] = sent_texts(api)
    assert "couldn't reach her memories" in text and "memory.query_failed" in text


async def test_memories_and_forget_when_the_core_is_down():
    api = FakeAPI()
    ch = whatsapp(api, f"ws://127.0.0.1:{_free_port()}/ws")
    for i, text in enumerate(("/memories", "/forget 1")):
        body = wa_text(text, f"wamid.down{i}")
        await post_webhook(ch, body, sign(body))
    first, second = sent_texts(api)
    assert "couldn't reach her memories" in first
    assert second == "Run /memories first, then /forget <number> from that list."


async def test_telegram_answers_memories_and_forget(core):
    url, _, hub = core
    kept = remember(hub, "likes masala chai", when=DAY)
    gone = remember(hub, "lives in Delhi", when=DAY + 1000)
    api = FakeAPI(
        tg_updates(
            tg_message(TG_OWNER, text="/memories"),
            tg_message(TG_OWNER, text="/forget 1"),
        )
    )
    await telegram(api, url).poll_once(timeout=0)
    listing, forgotten = api.json_bodies("/sendMessage")
    assert listing["text"].startswith("Memories (2):")
    assert "1. lives in Delhi" in listing["text"]
    assert forgotten["text"].startswith("Forgotten: lives in Delhi")
    assert hub.memory.get(gone.id) is None and hub.memory.get(kept.id) is not None


async def test_external_character_switch_blocks_stale_delete_and_scopes_next_list(core):
    url, _, hub = core
    old = remember(hub, "original memory")
    remember(hub, "new character memory", namespace="reze")
    relay = Relay(CoreClient(url))
    ch = FakeChannel()
    await relay.handle(ch, "chat", text="/memories")
    await CoreClient(url).select_character("reze", "Reze", "Test character")
    await relay.handle(ch, "chat", text="/forget 1")
    assert "active character changed" in ch.sent[-1]
    assert hub.memory.get(old.id) is not None
    await relay.handle(ch, "chat", text="/memories")
    assert "new character memory" in ch.sent[-1] and "original memory" not in ch.sent[-1]


async def test_forget_disconnect_requires_fresh_list_before_retry(core, monkeypatch):
    url, _, hub = core
    first = remember(hub, "first", when=DAY + 1)
    second = remember(hub, "second")
    client = CoreClient(url)
    relay, ch = Relay(client), FakeChannel()
    await relay.handle(ch, "chat", text="/memories")

    async def disconnect(*args):
        raise ConnectionClosedError(None, None)

    with monkeypatch.context() as patch:
        patch.setattr(client, "_memory_run", disconnect)
        await relay.handle(ch, "chat", text="/forget 2")
    assert "connection closed" in ch.sent[-1] and "Run /memories" in ch.sent[-1]
    await relay.handle(ch, "chat", text="/forget 2")
    assert "Run /memories first" in ch.sent[-1]
    await relay.handle(ch, "chat", text="/memories")
    assert hub.memory.get(second.id) is not None
    await relay.handle(ch, "chat", text="/forget 2")
    assert hub.memory.get(first.id) is not None and hub.memory.get(second.id) is None


async def test_queued_forget_cannot_target_a_replacement_list(core):
    url, _, hub = core
    old = remember(hub, "old")
    relay, ch = Relay(CoreClient(url)), FakeChannel()
    await relay.handle(ch, "chat", text="/memories")
    new = remember(hub, "new", when=DAY + 1)
    await asyncio.gather(
        relay.handle(ch, "chat", text="/memories"),
        relay.handle(ch, "chat", text="/forget 1"),
    )
    assert "list changed" in ch.sent[-1]
    assert hub.memory.get(old.id) is not None and hub.memory.get(new.id) is not None


async def test_empty_character_never_queries_all_memories(core):
    url, _, hub = core
    remember(hub, "private memory")
    client = CoreClient(url)
    await client.select_character("", "Unnamed", "Empty id")
    ch = FakeChannel()
    await Relay(client).handle(ch, "chat", text="/memories")
    assert "Select a character" in ch.sent[-1] and "private memory" not in ch.sent[-1]


async def test_a_turn_that_fails_after_its_opening_words_still_sends_the_written_reply(core):
    """The first chunk can be just "Oh," (text/sentences.py): if the LLM then fails before the next sentence ends,
    the phone still gets everything she wrote, not only the opening word."""
    from hikari_core.engines.llm import LLMError

    url, _, hub = core

    class FailsMidSentence:
        name, model = "failing", "x"

        async def stream(self, messages):
            for piece in ["Oh, ", "the timer is ", "already running ", "for you"]:
                yield piece
            raise LLMError("connection lost")

    hub.engines.llm = FailsMidSentence()
    reply = await CoreClient(url, timeout_s=20).ask_text("how is my dinner coming along?")
    assert reply.reason == "error"
    assert reply.text == "Oh, the timer is already running for you"


async def test_core_client_translates_websocket_disconnects_and_handshake_errors(monkeypatch):
    """Abrupt WebSocket drops or handshake failures must surface as CoreError so Relay notifies the user
    instead of dropping the message silently."""
    from websockets.exceptions import InvalidHandshake

    client = CoreClient("ws://127.0.0.1:1/ws", timeout_s=5)
    relay = Relay(client)

    async def drop(*_args, **_kwargs):
        raise ConnectionClosedError(None, None)

    async def bad_handshake(*_args, **_kwargs):
        raise InvalidHandshake("HTTP 503")

    for fn in (drop, bad_handshake):
        with monkeypatch.context() as patch:
            patch.setattr(client, "_hello_only", fn)
            patch.setattr(client, "_run", fn)
            patch.setattr(client, "_memory_run", fn)

            with pytest.raises(CoreError):
                await client.ping()
            with pytest.raises(CoreError):
                await client.select_character("hikari", "Hikari", "Persona")
            with pytest.raises(CoreError):
                await client.ask_text("hello")
            with pytest.raises(CoreError):
                await client.query_memories()

            ch = FakeChannel()
            await relay.handle(ch, "chat", text="hello")
            assert ch.sent and "isn't answering right now" in ch.sent[-1]

            await relay.handle(ch, "chat", text="/status")
            assert "isn't answering" in ch.sent[-1]


async def test_core_client_rejects_malformed_json_frame():
    class BadWS:
        def __aiter__(self):
            return self

        async def __anext__(self):
            return "{not valid json"

    with pytest.raises(CoreError, match="invalid JSON frame"):
        await CoreClient._collect(BadWS())
