"""She speaks first now and then (proactive.py): the rules, and a welcome-back turn through the hub."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from hikari_core import proactive
from hikari_core.config import Config
from hikari_core.engines import Engines
from hikari_core.engines.mock import MockSTT, MockTTS
from hikari_core.proactive import AWAY_S, CHECK_IN_QUIET_S, MIN_GAP_S, Nudge, Proactive, instruction
from hikari_core.protocol import PROTOCOL_VERSION
from tests.test_tools import Recorder, env, until

H = 3600.0


def test_welcome_back_after_being_away():
    p = Proactive(now=0)
    t = 10 * H
    assert p.step(t, idle=AWAY_S + 60, hour=15, can_speak=True) is None  # away
    assert p.step(t + 1200, idle=AWAY_S + 1260, hour=15, can_speak=True) is None  # still away
    n = p.step(t + 1500, idle=5, hour=15, can_speak=True)  # back
    assert n == Nudge("welcome_back", round((1500 - 5 + AWAY_S + 60) / 60))
    assert p.step(t + 1515, idle=2, hour=15, can_speak=True) is None  # once per return


def test_welcome_back_when_they_left_before_the_core_started():
    p = Proactive(now=100.0)  # the core starts while they're away (the app launched at login, say)
    assert p.step(101.0, idle=AWAY_S + 300, hour=10, can_speak=True) is None
    n = p.step(400.0, idle=2, hour=10, can_speak=True)
    assert n is not None and n.kind == "welcome_back"


def test_no_welcome_at_night_busy_or_after_a_short_break():
    for hour, can in ((2, True), (15, False)):
        p = Proactive(now=0)
        p.step(5 * H, idle=AWAY_S + 1, hour=hour, can_speak=can)
        assert p.step(5 * H + 60, idle=3, hour=hour, can_speak=can) is None
        assert p.away_since is None  # that return is used up, not saved for later
    p = Proactive(now=0)
    p.talked(5 * H - AWAY_S)  # (so no check-in is due either)
    assert p.step(5 * H, idle=AWAY_S - 60, hour=15, can_speak=True) is None  # a 19-minute break isn't away
    assert p.step(5 * H + 15, idle=2, hour=15, can_speak=True) is None


def test_no_welcome_after_a_stray_mouse_nudge_or_when_they_talked_meanwhile():
    p = Proactive(now=0)
    p.step(5 * H, idle=AWAY_S + 1, hour=15, can_speak=True)
    assert p.step(5 * H + 60, idle=45, hour=15, can_speak=True) is None  # input 45 s ago, not "just now"
    p = Proactive(now=0)
    p.step(5 * H, idle=AWAY_S + 1, hour=15, can_speak=True)
    p.talked(5 * H + 30)  # e.g. on the phone bridge
    assert p.step(5 * H + 60, idle=3, hour=15, can_speak=True) is None


def test_check_in_after_a_long_quiet_while_at_the_mac():
    p = Proactive(now=0)
    assert p.step(CHECK_IN_QUIET_S - 60, idle=5, hour=14, can_speak=True) is None  # not quiet long enough
    assert p.step(CHECK_IN_QUIET_S + 1, idle=200, hour=14, can_speak=True) is None  # not at the Mac right now
    assert p.step(CHECK_IN_QUIET_S + 2, idle=5, hour=23, can_speak=True) is None  # too late
    n = p.step(CHECK_IN_QUIET_S + 3, idle=5, hour=14, can_speak=True)
    assert n is not None and n.kind == "check_in" and n.minutes == round((CHECK_IN_QUIET_S + 3) / 60)
    assert p.step(CHECK_IN_QUIET_S + 600, idle=5, hour=14, can_speak=True) is None  # not again soon
    p.talked(2 * CHECK_IN_QUIET_S)
    assert p.step(2 * CHECK_IN_QUIET_S + 60, idle=5, hour=14, can_speak=True) is None


def test_two_lines_never_within_the_minimum_gap():
    p = Proactive(now=0)
    p.step(CHECK_IN_QUIET_S + 1, idle=5, hour=14, can_speak=True)  # a check-in
    t = CHECK_IN_QUIET_S + 1
    p.step(t + 1, idle=AWAY_S + 1, hour=14, can_speak=True)  # went away right after (idle counted from before)
    assert p.step(t + MIN_GAP_S / 2, idle=2, hour=14, can_speak=True) is None


def test_no_idle_time_means_she_never_speaks_first():
    p = Proactive(now=0)
    assert p.step(10 * H, idle=None, hour=14, can_speak=True) is None


def test_idle_seconds_parses_ioreg(monkeypatch):
    class Out:
        stdout = b'  | |   "HIDIdleTime" = 385522875\n'

    monkeypatch.setattr(proactive.subprocess, "run", lambda *a, **k: Out())
    assert abs(proactive.idle_seconds() - 0.385522875) < 1e-9
    Out.stdout = b"nothing"
    assert proactive.idle_seconds() is None


def test_instructions_are_notes_not_user_words():
    w = instruction(Nudge("welcome_back", 47), clock="09:12")
    assert w.startswith("(") and w.endswith(")") and "about 47 minutes" in w and "09:12" in w
    c = instruction(Nudge("check_in", 185), clock="16:00")
    assert "about 3 hours" in c and "break" in c


def test_hub_welcome_back_is_her_own_turn_and_not_a_memory(monkeypatch, assert_valid):
    import hikari_core.server as server
    from hikari_core.server import create_app

    idle = [AWAY_S + 100.0]  # away when the core first looks
    monkeypatch.setattr(server, "POLL_S", 0.05)
    monkeypatch.setattr(server, "idle_seconds", lambda: idle[0])
    llm = Recorder()
    app = create_app(
        Config(engines="mock", proactive=True), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False
    )
    hub = app.state.hub
    monkeypatch.setattr(hub, "_hour", lambda: 15)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        deadline = time.monotonic() + 5
        while hub.proactive.away_since is None and time.monotonic() < deadline:  # the core sees them away
            time.sleep(0.02)
        assert hub.proactive.away_since is not None
        idle[0] = 1.0  # back at the Mac
        start = until(ws, lambda f: f["type"] == "turn.start", frames)
        until(ws, lambda f: f["type"] == "tts.end", frames)
    assert start["payload"]["reason"] == "text"
    assert llm.requests[0].startswith("(They just came back to the computer after about")
    assert "tool.request" not in [f["type"] for f in frames]
    assert hub.history[hub.character.id][0]["content"].startswith("(They just came back")  # in the conversation
    assert not hub.memory_pending  # but never turned into a memory
    assert_valid(frames)


def test_speaking_first_gives_way_to_a_turn_already_running():
    import asyncio

    from hikari_core.server import create_app

    llm = Recorder()
    app = create_app(Config(engines="mock"), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False)
    hub = app.state.hub

    async def run():
        running = asyncio.create_task(asyncio.sleep(10))  # stands in for the user's turn, mid-reply
        hub.turn_task = running
        await hub.start_turn(None, "text", text="(check-in)", own=True, if_quiet=True)
        assert hub.turn_task is running and not running.cancelled()
        running.cancel()

    asyncio.run(run())
    assert llm.requests == []
