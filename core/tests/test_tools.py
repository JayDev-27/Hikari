"""Agent tools: requests recognised in what the user says, the app's confirm round trip, timers she announces."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from hikari_core.config import Config
from hikari_core.engines import Engines
from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
from hikari_core.protocol import PROTOCOL_VERSION
from hikari_core.tools import detect, find_app, label

APPS = {
    n.lower(): n
    for n in ("Visual Studio Code", "Google Chrome", "Safari", "Spotify", "System Settings", "Notes", "Finder")
}


def calls(text, timers=0):
    d = detect(text, APPS, timers=timers)
    return [(c.tool, c.tier, c.args) for c in d.calls], d.notes


def test_open_app_requests_in_english_and_hinglish():
    assert calls("Open VS Code and set a 25-min timer")[0] == [
        ("timer.set", "read", {"seconds": 1500}),
        ("open_app", "act", {"app": "Visual Studio Code"}),
    ]
    assert calls("can you launch spotify please?")[0] == [("open_app", "act", {"app": "Spotify"})]
    assert calls("zara Chrome kholo")[0] == [("open_app", "act", {"app": "Google Chrome"})]
    assert calls("open settings")[0] == [("open_app", "act", {"app": "System Settings"})]
    assert calls("pull up my notes app")[0] == [("open_app", "act", {"app": "Notes"})]


def test_not_requests():
    for text in (
        "I want to start working on my essay",
        "don't open Safari yet",
        "did you open Spotify?",
        "I'm open to anything",
        "let's start over",
        "run, it's raining!",
    ):
        assert calls(text)[0] == [], text
    # a clear request for an app that isn't installed gets a note, not a call
    found, notes = calls("open Photoshop")
    assert found == [] and "no app by that name" in notes[0]


def test_timers():
    assert calls("set a timer for 10 minutes")[0] == [("timer.set", "read", {"seconds": 600})]
    assert calls("remind me in 5 minutes to check the oven")[0] == [
        ("timer.set", "read", {"seconds": 300, "label": "check the oven"})
    ]
    assert calls("25 minute ka timer laga do")[0] == [("timer.set", "read", {"seconds": 1500})]
    assert calls("start a half an hour timer")[0] == [("timer.set", "read", {"seconds": 1800})]
    assert calls("two hour timer")[0] == [("timer.set", "read", {"seconds": 7200})]
    found, notes = calls("set a 30 hour timer")
    assert found == [] and "24 hours" in notes[0]
    found, notes = calls("cancel the timer", timers=1)
    assert found == [("timer.cancel", "read", {})] and "cancelled" in notes[0]
    assert "none is running" in calls("stop my timer")[1][0]
    assert label(1500) == "25-minute" and label(5400) == "1-hour 30-minute" and label(45) == "45-second"


def test_find_app():
    assert find_app("visual studio", APPS) == "Visual Studio Code"
    assert find_app("the Finder", APPS) == "Finder"
    assert find_app("xyz", APPS) is None


def env(type_, payload, **kw):
    return {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload, **kw}


class Recorder(MockLLM):
    def __init__(self):
        super().__init__(reply="Okay!")
        self.requests: list[str] = []

    async def stream(self, messages):
        self.requests.append(messages[-1]["content"])
        async for d in super().stream(messages):
            yield d


def hub_app(monkeypatch, opened):
    import hikari_core.server as server
    from hikari_core.server import create_app

    async def fake_open(name):
        opened.append(name)

    monkeypatch.setattr(server, "installed_apps", lambda: APPS)
    monkeypatch.setattr(server, "open_app", fake_open)
    llm = Recorder()
    app = create_app(
        Config(engines="mock", memory=False), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False
    )
    return app, llm


def until(ws, pred, frames, limit=400):
    for _ in range(limit):
        f = ws.receive_json()
        frames.append(f)
        if pred(f):
            return f
    raise AssertionError("frame never came")


def test_hub_open_app_waits_for_the_users_yes(monkeypatch, assert_valid):
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        until(ws, lambda f: f["type"] == "tts.end", frames)
        assert req["tier"] == "act" and req["needsConfirmation"] and req["summary"] == "Open Safari"
        assert opened == []  # nothing happens before the user allows it
        ws.send_json(env("tool.confirm", {"callId": req["callId"], "approved": True, "via": "click"}))
        res = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res == {"callId": req["callId"], "ok": True, "result": {"opened": "Safari"}}
        assert opened == ["Safari"]
        # refused, and the panic hotkey refuses everything waiting
        ws.send_json(env("text.in", {"text": "open Spotify"}))
        req2 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        until(ws, lambda f: f["type"] == "tts.end", frames)
        ws.send_json(env("tool.confirm", {"callId": "*", "approved": False, "via": "click"}))
        res2 = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res2 == {"callId": req2["callId"], "ok": False, "error": "not allowed"} and opened == ["Safari"]
    assert "click Allow in the confirm dialog" in llm.requests[0]
    assert_valid(frames)


def test_hub_timer_rings_with_a_turn_of_her_own(monkeypatch, assert_valid):
    app, llm = hub_app(monkeypatch, [])
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "set a 1 second timer"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        res = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert req["tier"] == "read" and not req["needsConfirmation"]
        assert res["ok"] and res["result"]["seconds"] == 1
        until(ws, lambda f: f["type"] == "tts.end", frames)
        start = until(ws, lambda f: f["type"] == "turn.start", frames)  # her own turn when it rings
        until(ws, lambda f: f["type"] == "tts.end", frames)
    assert start["payload"]["reason"] == "text"
    assert "a 1-second timer is running" in llm.requests[0]
    assert llm.requests[1].startswith("(Your 1-second timer just went off:")
    # her own "timer went off" turn is never read as a new timer request (it would ring forever)
    assert [f["type"] for f in frames].count("tool.request") == 1 and not app.state.hub._timers
    assert_valid(frames)


def test_dropped_tags_and_emoji_leave_no_double_space():
    from hikari_core.server import create_app

    llm = MockLLM(reply="Got it! [joy] Just tap Allow. 😊 Then we start.")
    app = create_app(
        Config(engines="mock", memory=False), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False
    )
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "hi"}))
        until(ws, lambda f: f["type"] == "tts.end", frames)
    said = "".join(f["payload"]["delta"] for f in frames if f["type"] == "llm.token")
    assert said == "Got it! Just tap Allow. Then we start."


class Deltas(MockLLM):
    """Streams exactly these deltas (how a real model splits commas and tags into tokens)."""

    def __init__(self, deltas):
        super().__init__(reply="")
        self.deltas = deltas

    async def stream(self, messages):
        for d in self.deltas:
            yield d


def said_for(deltas):
    from hikari_core.server import create_app

    app = create_app(
        Config(engines="mock", memory=False),
        engines=Engines(stt=MockSTT(), llm=Deltas(deltas), tts=MockTTS()),
        warmup=False,
    )
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "hi"}))
        until(ws, lambda f: f["type"] == "tts.end", frames)
    return "".join(f["payload"]["delta"] for f in frames if f["type"] == "llm.token")


def test_a_dropped_name_placeholder_leaves_no_dangling_comma():
    # "Welcome back, [name]!" with the unknown tag dropped used to read "Welcome back, !"
    assert said_for(["Welcome back", ",", " ", "[name]", "!", " Missed you."]) == "Welcome back! Missed you."
    assert said_for(["Up at 3 a.m., [user]. Fun", "."]) == "Up at 3 a.m.. Fun."
    # ordinary commas are untouched, whether streamed alone or inside a token
    assert said_for(["Oh", ",", " nice", "! Well,", " sure", ",", "maybe."]) == "Oh, nice! Well, sure,maybe."
    assert said_for(["Oh, [joy] nice."]) == "Oh, nice."
    assert said_for(["It ends on a comma", ","]) == "It ends on a comma,"
