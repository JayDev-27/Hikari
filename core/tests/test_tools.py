"""Agent tools: requests recognised in what the user says, the app's confirm round trip, timers she announces."""

from __future__ import annotations

import asyncio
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


def test_hub_queued_confirm_gets_its_full_window_after_the_first_answer(monkeypatch, assert_valid):
    """Issue #128: the app's 60 s clock starts when a request reaches the front of its queue
    (activity/queue.ts), so the core's wait for a queued request must restart when the previous
    answer lands — running it from spawn denied the second dialog mid-countdown."""
    import hikari_core.server as server

    monkeypatch.setattr(server.Hub, "CONFIRM_WAIT_S", 2.0)  # scaled stand-in for 75 s
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari and open Spotify"}))
        req1 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        req2 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        until(ws, lambda f: f["type"] == "tts.end", frames)
        time.sleep(1.4)  # answer the first dialog late in its window
        ws.send_json(env("tool.confirm", {"callId": req1["callId"], "approved": True, "via": "click"}))
        res1 = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res1 == {"callId": req1["callId"], "ok": True, "result": {"opened": "Safari"}}
        time.sleep(1.2)  # past spawn + CONFIRM_WAIT_S, where the second request used to be denied untouched
        ws.send_json(env("tool.confirm", {"callId": req2["callId"], "approved": True, "via": "click"}))
        res2 = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res2 == {"callId": req2["callId"], "ok": True, "result": {"opened": "Spotify"}}
        assert opened == ["Safari", "Spotify"]
    assert_valid(frames)


def test_hub_answer_after_the_deadline_does_not_approve(monkeypatch, assert_valid):
    """Expiry is terminal: an answer landing after a request's deadline must not settle it,
    even if the waiter has not resumed yet to remove the entry."""
    import hikari_core.server as server

    monkeypatch.setattr(server.Hub, "CONFIRM_WAIT_S", 1.0)
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        hub = app.state.hub
        deadline_hit = time.time() + 2
        while req["callId"] not in hub._confirms and time.time() < deadline_hit:
            time.sleep(0.01)
        hub._confirms[req["callId"]].deadline = time.monotonic() - 1  # deadline already passed
        ws.send_json(env("tool.confirm", {"callId": req["callId"], "approved": True, "via": "click"}))
        res = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res == {"callId": req["callId"], "ok": False, "error": "not allowed"} and opened == []
    assert_valid(frames)


def test_hub_answer_does_not_renew_calls_spawned_before_it(monkeypatch, assert_valid):
    """Renewal belongs to queue successors only: answering a later dialog (the earlier one's
    answer was lost, or the app dropped its queue on disconnect) must not extend the earlier
    call, which then expires on its own original wait."""
    import hikari_core.server as server

    monkeypatch.setattr(server.Hub, "CONFIRM_WAIT_S", 1.5)
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari and open Spotify"}))
        req1 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        req2 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        until(ws, lambda f: f["type"] == "tts.end", frames)
        time.sleep(0.9)  # answer the second dialog late, so a renewal would move req1's deadline well past its own
        ws.send_json(env("tool.confirm", {"callId": req2["callId"], "approved": True, "via": "click"}))
        res2 = until(ws, lambda f: f["type"] == "tool.result" and f["payload"]["callId"] == req2["callId"], frames)[
            "payload"
        ]
        assert res2["ok"] and opened == ["Spotify"]
        time.sleep(0.75)  # past req1's own wait (spawn + 1.5 s), well inside where a renewal would put it (~2.4 s)
        ws.send_json(env("tool.confirm", {"callId": req1["callId"], "approved": True, "via": "click"}))
        res1 = until(ws, lambda f: f["type"] == "tool.result" and f["payload"]["callId"] == req1["callId"], frames)[
            "payload"
        ]
        assert res1 == {"callId": req1["callId"], "ok": False, "error": "not allowed"}
        assert opened == ["Spotify"]  # the abandoned first call never ran
    assert_valid(frames)


def test_hub_unanswered_confirm_is_still_denied_after_the_wait(monkeypatch, assert_valid):
    """The lost-answer cover must survive the queue fix: no answer at all still ends in a denial."""
    import hikari_core.server as server

    monkeypatch.setattr(server.Hub, "CONFIRM_WAIT_S", 0.5)
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        res = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res == {"callId": req["callId"], "ok": False, "error": "not allowed"} and opened == []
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
    assert not llm.requests  # timers work even when the selected model is unavailable
    said = " ".join(f["payload"]["text"] for f in frames if f["type"] == "tts.chunk")
    assert "Timer started." in said and "1 second" in said and "Time’s up!" in said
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


def test_her_own_turns_follow_the_conversation_language_not_the_instruction():
    """A timer or check-in turn's text is an English instruction: it must not earn a Hinglish character the
    English-only reminder (pipeline.language_hint)."""
    from hikari_core.pipeline import Turn

    async def emit(*_):
        pass

    seen: list[str] = []

    class Recording(MockLLM):
        async def stream(self, messages):
            seen.append(messages[-1]["content"])
            async for d in super().stream(messages):
                yield d

    instruction = "(Your 5 minute timer just went off: the time they asked for is up. Tell them now, in character.)"
    engines = Engines(stt=None, llm=Recording(), tts=MockTTS())
    msgs = [{"role": "system", "content": "You are Mao."}]
    asyncio.run(
        Turn(engines, emit, "t", msgs, default_language="hinglish", conversation_language="unknown").run_text(
            instruction
        )
    )
    asyncio.run(
        Turn(engines, emit, "t", msgs, default_language="hinglish", conversation_language="hi").run_text(instruction)
    )
    asyncio.run(Turn(engines, emit, "t", msgs, default_language="hinglish").run_text("tell me a short joke please"))
    assert "English only" not in seen[0] and "Reply in" not in seen[0]
    assert "Reply in Hindi" in seen[1]
    assert "English only" in seen[2]  # a user's own English still gets it


def test_application_scan_only_when_relevant():
    from hikari_core.tools import needs_app_lookup

    for message in ("Hey, how are you?", "set a timer for 5 minutes", "don't open Safari", "start a 5 minute timer"):
        assert not needs_app_lookup(message)
    for message in ("Open VS Code and set a timer", "zara Chrome kholo", "launch Notes"):
        assert needs_app_lookup(message)


def test_unavailable_live_requests_never_report_success():
    assert "No reminder was created" in detect("Remind me about tomorrow at ten", {}).notes[0]
    assert "No live weather" in detect("आज मौसम कैसा है", {}).notes[0]


def test_standalone_status_is_grounded_and_leaves_conversation_alone():
    from datetime import datetime

    from hikari_core.local_answers import answer

    now = datetime(2026, 12, 13, 17, 3)

    def respond(text, lang="en"):
        return answer(text, lang, detect(text, APPS), now=now)

    assert "5:03 PM" in respond("Hey Hikari, what time is it?")
    assert "रविवार" in respond("आज कौन सा दिन है?", "hi")
    assert "December" in respond("Aaj date kya hai?", "hinglish")
    assert "can't check" in respond("How's the weather in Pune?")
    assert "ताज़ा" in respond("नमस्ते हिकारी आज मौसम कैसा है", "hi")
    assert "कितनी देर" in respond("कल मेरी meeting है मुझे reminder चाहिए", "hinglish")
    assert "How long" in respond("Hey, could you remind me to phone someone?")
    assert respond("Explain how to forecast weather") is None
    assert respond("What time is it in Tokyo?") is None
    assert respond("What time is it and why are you awake?") is None
    assert respond("Open Safari") is None
    assert respond("set a 5 minute timer") is None  # no success without an outcome


def test_timer_recognition_and_negation():
    assert calls("५ मिनट का टाइमर लगा दो")[0] == [("timer.set", "read", {"seconds": 300})]
    assert calls("set a timer for 1 hour 15 minutes")[0] == [("timer.set", "read", {"seconds": 4500})]
    assert calls("remind me in 2 minutes to open Safari")[0] == [
        ("timer.set", "read", {"seconds": 120, "label": "open Safari"})
    ]
    for text in (
        "Don't cancel my timer",
        "don’t set a 5 minute timer",
        "5 मिनट का टाइमर मत लगाओ",
        "Did you set a timer for 5 minutes?",
        "remind me to open Safari tomorrow",
    ):
        assert not calls(text)[0]


def test_follow_up_creates_one_countdown_only_for_the_same_client(monkeypatch, assert_valid):
    app, llm = hub_app(monkeypatch, [])
    frames = []
    with TestClient(app) as client, client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        for ws in (a, b):
            ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
            ws.receive_json()

        def ask(ws, message):
            ws.send_json(env("text.in", {"text": message}))
            start = len(frames)
            # A barge_in tts.end from cancelling the previous (already finished speaking) turn can arrive
            # before this turn's own frames; only this turn's complete end ends the wait.
            until(a, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") == "complete", frames)
            return [f["payload"] for f in frames[start:] if f["type"] == "tool.request"]

        assert not ask(a, "Remind me about my meeting tomorrow at 10")
        assert not llm.requests
        assert not ask(b, "five minutes")
        calls = ask(a, "in five minutes")
        assert len(calls) == 1 and calls[0]["args"]["seconds"] == 300
        assert "meeting" in calls[0]["args"]["label"]
        assert not ask(a, "ten minutes")
        assert len(llm.requests) == 2
        assert not ask(a, "Remind me to eat")
        assert not ask(a, "Never mind.")
        assert not ask(a, "ten minutes")
        assert len(app.state.hub._timers) == 1
    assert_valid(frames)
