"""End-to-end over the real WebSocket endpoint with mock engines (no models)."""

from __future__ import annotations

import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hikari_core.audio import encode_pcm16
from hikari_core.config import Config
from hikari_core.engines import Engines
from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
from hikari_core.protocol import PROTOCOL_VERSION
from hikari_core.server import create_app

TERMINAL = {"tts.end", "turn.end"}


def env(type_: str, payload: dict, **kw) -> dict:
    return {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload, **kw}


class RecordingLLM(MockLLM):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.calls: list[list[dict]] = []

    async def stream(self, messages):
        self.calls.append(messages)
        async for d in super().stream(messages):
            yield d


class SlowTTS(MockTTS):
    """Takes long enough per sentence that a barge-in lands mid-reply."""

    def synthesize(self, text, language, voice=None):
        time.sleep(0.15)
        return super().synthesize(text, language, voice)


def make_client(llm=None, tts=None, stt=None) -> tuple[TestClient, RecordingLLM]:
    llm = llm or RecordingLLM()
    engines = Engines(stt=stt or MockSTT(), llm=llm, tts=tts or MockTTS())
    app = create_app(Config(engines="mock"), engines=engines, warmup=False)
    return TestClient(app), llm


def hello(ws, role="ui", version=PROTOCOL_VERSION) -> dict:
    ws.send_json(env("hello", {"role": role, "protocolVersion": version}))
    return ws.receive_json()


def until_done(ws, limit: int = 500) -> list[dict]:
    frames = []
    for _ in range(limit):
        f = ws.receive_json()
        frames.append(f)
        if f["type"] in TERMINAL:
            # the state:idle that follows tts.end
            if f["type"] == "tts.end" and f["payload"].get("reason") in ("complete", "error"):
                frames.append(ws.receive_json())
            return frames
    raise AssertionError("turn never finished")


def test_hello_handshake(assert_valid):
    client, _ = make_client()
    with client.websocket_connect("/ws") as ws:
        h = hello(ws)
        assert h["type"] == "hello" and h["payload"]["role"] == "core"
        assert h["payload"]["protocolVersion"] == PROTOCOL_VERSION
        assert_valid([h])


class VoiceRecordingTTS(MockTTS):
    def __init__(self):
        super().__init__()
        self.voices: list[str | None] = []

    def synthesize(self, text, language, voice=None):
        self.voices.append(voice)
        return super().synthesize(text, language)


def test_character_select_voice_reaches_tts(assert_valid):
    """Issue #132: the pack voice sent with character.select must reach synthesis instead of
    being dropped, so switching characters can change the spoken voice."""
    tts = VoiceRecordingTTS()
    client, _ = make_client(tts=tts)
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(
            env(
                "character.select",
                {
                    "id": "mao",
                    "displayName": "Mao",
                    "persona": "You are Mao.",
                    "defaultLanguage": "hinglish",
                    "voice": {"engine": "hima", "voiceId": "Nandini"},
                },
            )
        )
        ws.send_json(env("text.in", {"text": "hello"}))
        frames = until_done(ws)
        seen = list(tts.voices)
        # a character whose pack has no voice keeps the engine default (no voice requested)
        ws.send_json(
            env(
                "character.select",
                {"id": "hikari", "displayName": "Hikari", "persona": "You are Hikari."},
            )
        )
        ws.send_json(env("text.in", {"text": "hello again"}))
        until_done(ws)
    assert seen and all(v == "Nandini" for v in seen)
    assert tts.voices[len(seen) :] and all(v is None for v in tts.voices[len(seen) :])
    assert_valid(frames)


def test_major_version_mismatch_is_rejected():
    client, _ = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws, version="1.0.0")
        err = ws.receive_json()
        assert err["type"] == "error" and err["payload"]["code"] == "protocol_mismatch"


def test_text_turn_full_sequence(assert_valid):
    client, _ = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "hello"}))
        frames = until_done(ws)
    assert_valid(frames)
    types = [f["type"] for f in frames]
    assert types[0] == "turn.start" and frames[0]["payload"]["reason"] == "text"
    assert types[-2:] == ["tts.end", "state"] and frames[-1]["payload"]["state"] == "idle"
    assert len({f["turnId"] for f in frames}) == 1

    chunks = [f["payload"] for f in frames if f["type"] == "tts.chunk"]
    assert [c["seq"] for c in chunks] == [0, 1, 2]
    assert [c["text"] for c in chunks] == ["Hi!", "It's really nice to hear your voice.", "What are we doing today?"]
    assert all(c["phonemes"] and c["sampleRate"] == 24000 for c in chunks)
    # captions/transcript never contain cue tags
    tokens = "".join(f["payload"]["delta"] for f in frames if f["type"] == "llm.token")
    assert "[" not in tokens and "<" not in tokens

    emotions = [f["payload"] for f in frames if f["type"] == "avatar.emotion"]
    gestures = [f["payload"] for f in frames if f["type"] == "avatar.gesture"]
    assert {(e["name"], e["seq"]) for e in emotions} == {("joy", 0), ("teasing", 2)}
    assert gestures and gestures[0]["tag"] == "wave" and gestures[0]["seq"] in (0, 1)
    # cues for a chunk arrive before the chunk itself (the app schedules them on its clock)
    first_chunk = types.index("tts.chunk")
    assert types.index("avatar.emotion") < first_chunk
    assert types.index("state") < first_chunk
    marks = {f["payload"]["stage"] for f in frames if f["type"] == "latency.mark"}
    assert {"llm_first_token", "tts_first_chunk"} <= marks


def test_push_to_talk_turn(assert_valid):
    client, _ = make_client()
    rate = 16000
    audio = (0.3 * np.sin(2 * np.pi * 180 * np.arange(rate) / rate)).astype(np.float32)
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        for seq, i in enumerate(range(0, rate, 320)):  # 20 ms frames, like the app
            ws.send_json(
                env(
                    "audio.in.chunk",
                    {
                        "seq": seq,
                        "sampleRate": rate,
                        "encoding": "pcm_s16le",
                        "data": encode_pcm16(audio[i : i + 320]),
                        "pushToTalk": True,
                    },
                )
            )
        ws.send_json(env("turn.end", {"reason": "push_to_talk"}))
        frames = until_done(ws)
    assert_valid(frames)
    assert frames[0]["payload"]["reason"] == "push_to_talk"
    stt = next(f for f in frames if f["type"] == "stt.final")
    assert stt["payload"]["text"] == "(mock) 1.0 seconds of speech"
    assert any(f["type"] == "tts.chunk" for f in frames)


def test_silent_ptt_release_does_not_start_turn(assert_valid):
    client, llm = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("turn.end", {"reason": "push_to_talk"}))
        ws.send_json(env("memory.query", {"q": "x"}, id="ping"))
        frames = []
        while True:
            f = ws.receive_json()
            frames.append(f)
            if f.get("replyTo") == "ping":
                break
    assert_valid(frames)
    types = [f["type"] for f in frames]
    assert "turn.start" not in types
    assert "tts.chunk" not in types
    assert "stt.final" not in types
    assert frames[-1]["type"] == "memory.results"
    assert llm.calls == []


def test_too_short_utterance_is_ignored_and_open_mic_audio_too():
    client, llm = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(
            env(
                "audio.in.chunk",
                {
                    "seq": 0,
                    "sampleRate": 16000,
                    "encoding": "pcm_s16le",
                    "data": encode_pcm16(np.zeros(320, np.float32)),
                    "pushToTalk": True,
                },
            )
        )
        ws.send_json(
            env(
                "audio.in.chunk",
                {
                    "seq": 1,
                    "sampleRate": 16000,
                    "encoding": "pcm_s16le",
                    "data": encode_pcm16(np.zeros(16000, np.float32)),
                    "pushToTalk": False,
                },
            )
        )
        ws.send_json(env("turn.end", {"reason": "push_to_talk"}))
        ws.send_json(env("memory.query", {"q": "x"}, id="ping"))
        assert ws.receive_json()["replyTo"] == "ping"  # nothing was emitted before this reply
    assert llm.calls == []


def test_character_persona_and_history_reach_the_llm():
    client, llm = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        persona = "# Mao\n\n## Identity\nA cat girl."
        ws.send_json(
            env(
                "character.select",
                {"id": "mao", "displayName": "Mao", "persona": persona, "defaultLanguage": "hinglish"},
            )
        )
        ws.send_json(env("text.in", {"text": "echo: First reply."}))
        until_done(ws)
        ws.send_json(env("text.in", {"text": "Kya haal hai yaar?"}))
        until_done(ws)
    system, *rest = llm.calls[1]
    assert "You are Mao" in system["content"] and "A cat girl." in system["content"]
    assert "Hinglish" in system["content"]
    assert rest[0] == {"role": "user", "content": "echo: First reply."}
    # the echo LLM repeats the English reminder Mao (default Hinglish) gets with an English turn
    assert rest[1]["role"] == "assistant" and rest[1]["content"].startswith("First reply. (Reply in English only")
    # per-turn language reminder goes to the model, not into history
    assert rest[2]["content"].startswith("Kya haal hai yaar?") and "Hinglish" in rest[2]["content"]


def test_barge_in_cancels_and_trims_history(assert_valid):
    client, llm = make_client(tts=SlowTTS())
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "tell me something"}))
        frames = []
        while True:
            f = ws.receive_json()
            frames.append(f)
            if f["type"] == "tts.chunk":
                break
        ws.send_json(env("barge_in", {"source": "ui", "playedUntilSeq": 0, "playedMsInSeq": 10_000}))
        while frames[-1]["type"] != "tts.end":
            frames.append(ws.receive_json())
        assert frames[-1]["payload"]["reason"] == "barge_in"
        assert sum(f["type"] == "tts.chunk" for f in frames) < 3
        ws.send_json(env("text.in", {"text": "echo: ok"}))
        until_done(ws)
    assert_valid(frames)
    history = llm.calls[1][1:-1]
    assert history == [{"role": "user", "content": "tell me something"}, {"role": "assistant", "content": "Hi!"}]


def test_late_barge_in_after_generation_trims_history():
    """Generation is done but the app is still playing: a barge-in still trims what she 'said'."""
    client, llm = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "tell me something"}))
        until_done(ws)
        ws.send_json(env("barge_in", {"source": "ui", "playedUntilSeq": 1, "playedMsInSeq": 0}))
        ws.send_json(env("text.in", {"text": "echo: ok"}))
        frames = until_done(ws)
    assert not any(f["payload"].get("reason") == "barge_in" for f in frames)  # nothing left to stop
    assert llm.calls[1][1:-1] == [
        {"role": "user", "content": "tell me something"},
        {"role": "assistant", "content": "Hi!"},
    ]


def test_late_barge_in_before_any_audio_drops_the_reply():
    client, llm = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "tell me something"}))
        until_done(ws)
        ws.send_json(env("barge_in", {"source": "ui", "playedUntilSeq": 0, "playedMsInSeq": 0}))
        ws.send_json(env("text.in", {"text": "echo: ok"}))
        until_done(ws)
    assert llm.calls[1][1:-1] == [{"role": "user", "content": "tell me something"}]


def test_character_switch_cancels_running_turn():
    client, llm = make_client(tts=SlowTTS())
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "hi"}))
        first = ws.receive_json()
        ws.send_json(env("character.select", {"id": "mao", "displayName": "Mao", "persona": "# Mao"}))
        frames = [first]
        while frames[-1]["type"] != "tts.end":
            frames.append(ws.receive_json())
        assert frames[-1]["payload"]["reason"] == "barge_in"
        ws.send_json(env("text.in", {"text": "echo: hello Mao"}))
        until_done(ws)
    assert "You are Mao" in llm.calls[-1][0]["content"]


def test_first_turn_after_character_switch_waits_for_priming():
    """text.in right after character.select: the turn's LLM request starts only after priming finished."""
    import asyncio

    order: list[str] = []

    class SlowPrimeLLM(RecordingLLM):
        async def prime(self, system: str, history=None) -> None:
            order.append("prime start")
            await asyncio.sleep(0.3)
            order.append("prime done")

        async def stream(self, messages):
            order.append("turn request")
            async for d in super().stream(messages):
                yield d

    client, _ = make_client(llm=SlowPrimeLLM())
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("character.select", {"id": "mao", "displayName": "Mao", "persona": "# Mao"}))
        ws.send_json(env("text.in", {"text": "echo: hi"}))
        until_done(ws)
    assert order[:3] == ["prime start", "prime done", "turn request"]  # then the next turn is primed


def test_a_failing_prime_never_blocks_or_breaks_the_turn():
    class BrokenPrimeLLM(RecordingLLM):
        async def prime(self, system: str, history=None) -> None:
            raise RuntimeError("ollama down")

    client, llm = make_client(llm=BrokenPrimeLLM())
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("character.select", {"id": "mao", "displayName": "Mao", "persona": "# Mao"}))
        ws.send_json(env("text.in", {"text": "echo: still works"}))
        frames = until_done(ws)
    assert frames[-2]["payload"] == {"reason": "complete"} and len(llm.calls) == 1


def test_character_select_primes_the_llm_prompt_cache():
    class PrimingLLM(RecordingLLM):
        def __init__(self):
            super().__init__()
            self.primed: list[str] = []

        async def prime(self, system: str, history=None) -> None:
            self.primed.append(system)

    llm = PrimingLLM()
    client, _ = make_client(llm=llm)
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("character.select", {"id": "mao", "displayName": "Mao", "persona": "# Mao\nA cat girl."}))
        ws.send_json(env("text.in", {"text": "echo: hi"}))
        until_done(ws)
    assert llm.primed and "You are Mao" in llm.primed[-1]
    assert llm.primed[-1] == llm.calls[-1][0]["content"]  # exactly the prompt the turn then used


def test_after_each_turn_the_next_turns_prefix_is_primed():
    """After a turn, the LLM is primed with exactly the system prompt + history the next turn sends, so a window jump
    is paid while her reply plays rather than when the user speaks next."""

    class PrimingLLM(RecordingLLM):
        def __init__(self):
            super().__init__()
            self.primed: list[list[dict]] = []

        async def prime(self, system: str, history=None) -> None:
            self.primed.append([{"role": "system", "content": system}, *(history or [])])

    llm = PrimingLLM()
    client, _ = make_client(llm=llm)
    n = Config().history_turns
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        for i in range(n + 2):  # far enough to cross a window jump
            ws.send_json(env("text.in", {"text": f"echo: Reply {i}."}))
            until_done(ws)
            ws.send_json(env("memory.query", {"q": "x"}, id=f"sync{i}"))  # let the prime task run
            assert ws.receive_json()["replyTo"] == f"sync{i}"
    for i, call in enumerate(llm.calls[1:], 1):
        assert call[:-1] in llm.primed, f"turn {i}'s prefix was never primed"


def test_zero_intensity_cue_is_kept(assert_valid):
    client, _ = make_client(llm=RecordingLLM(reply="[joy:0] Hello there."))
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "hi"}))
        frames = until_done(ws)
    assert_valid(frames)
    emotion = next(f["payload"] for f in frames if f["type"] == "avatar.emotion")
    assert {k: emotion[k] for k in ("name", "intensity", "seq")} == {"name": "joy", "intensity": 0.0, "seq": 0}
    assert -1 <= emotion["valence"] <= 1 and 0 <= emotion["arousal"] <= 1  # her mood rides along (mood.py)


def test_new_text_interrupts_running_turn():
    client, _ = make_client(tts=SlowTTS())
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "first"}))
        first_id = ws.receive_json()["turnId"]
        ws.send_json(env("text.in", {"text": "echo: second"}))
        frames = []
        while not (
            frames
            and frames[-1]["type"] == "state"
            and frames[-1]["payload"]["state"] == "idle"
            and frames[-1]["turnId"] != first_id
        ):
            frames.append(ws.receive_json())
    old = [f for f in frames if f["turnId"] == first_id]
    new = [f for f in frames if f["turnId"] != first_id]
    # the old turn is closed before the new one starts, so the app never mixes them
    assert old[-1]["type"] == "tts.end" and old[-1]["payload"]["reason"] == "barge_in"
    assert frames.index(old[-1]) < frames.index(new[0])
    assert [f["payload"]["text"] for f in new if f["type"] == "tts.chunk"] == ["second"]


def test_llm_failure_reports_error_and_ends_turn(assert_valid):
    from hikari_core.engines.llm import LLMError

    class Broken(MockLLM):
        async def stream(self, messages):
            raise LLMError("can't reach Ollama")
            yield ""  # pragma: no cover

    client, _ = make_client(llm=Broken())
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "hi"}))
        frames = until_done(ws)
    assert_valid(frames)
    err = next(f for f in frames if f["type"] == "error")
    assert err["payload"]["code"] == "llm_failed" and err["payload"]["recoverable"] is True
    assert frames[-2]["payload"] == {"reason": "error"}


def test_replies_go_to_app_and_requester_only():
    client, _ = make_client()
    # `with client`: one event loop for all three sockets (they share the hub, like real clients do)
    with (
        client,
        client.websocket_connect("/ws") as app,
        client.websocket_connect("/ws") as console,
        client.websocket_connect("/ws") as other,
    ):
        hello(app, "ui")
        hello(console, "console")
        hello(other, "console")
        console.send_json(env("text.in", {"text": "hi"}))
        assert any(f["type"] == "tts.chunk" for f in until_done(app))
        assert any(f["type"] == "tts.chunk" for f in until_done(console))
        other.send_json(env("memory.query", {}, id="m"))
        assert other.receive_json()["type"] == "memory.results"  # got no turn frames


def test_bad_messages_and_panel_ops(assert_valid):
    client, _ = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_text("not json")
        e1 = ws.receive_json()
        ws.send_json(env("tts.chunk", {"seq": -1}))
        e2 = ws.receive_json()
        ws.send_json(env("memory.delete", {"ids": ["unknown"]}, id="d1"))  # nothing to delete: no reply, no error
        ws.send_json(env("memory.query", {"q": ""}, id="q1"))
        e3 = ws.receive_json()
        ws.send_json(env("voice_lab.event", {"op": "voices.list"}, id="v1"))
        e4 = ws.receive_json()
    assert e1["payload"]["code"] == e2["payload"]["code"] == "bad_message"
    assert e3["type"] == "memory.results" and e3["replyTo"] == "q1"
    assert e4["payload"]["data"] == {"voices": []} and e4["replyTo"] == "v1"
    assert_valid([e1, e2, e3, e4])


def test_fit_history_drops_oldest_pairs_and_keeps_system_and_message():
    from hikari_core.prompt import estimate_tokens, fit_history

    history = []
    for i in range(12):
        history += [
            {"role": "user", "content": f"question {i} " + "word " * 200},
            {"role": "assistant", "content": f"answer {i} " + "word " * 200},
        ]
    system, user = "system " * 100, "the new message"
    kept = fit_history(system, history, user, budget=2000)
    assert kept and len(kept) % 2 == 0 and kept[0]["role"] == "user"
    assert kept == history[-len(kept) :]  # the newest context is what stays
    assert kept[-1]["content"].startswith("answer 11")
    assert fit_history(system, history, user, budget=10**6) == history
    assert fit_history(system, history, "x " * 50_000, budget=2000) == []  # a huge message: no history at all
    assert estimate_tokens("नमस्ते") >= 5  # Devanagari is counted generously


@pytest.mark.parametrize("budget", range(200, 1200, 40))
def test_fit_history_never_splits_a_pair_after_an_unanswered_message(budget):
    """`[user_failed, user, assistant, …]`: whatever gets trimmed, every kept assistant reply keeps its question."""
    from hikari_core.prompt import fit_history

    words = "word " * 60
    history = [
        {"role": "user", "content": "failed turn " + words},  # no reply was stored
        {"role": "user", "content": "q1 " + words},
        {"role": "assistant", "content": "a1 " + words},
        {"role": "user", "content": "q2 " + words},
        {"role": "assistant", "content": "a2 " + words},
        {"role": "user", "content": "interrupted " + words},  # cut off before a reply
        {"role": "user", "content": "q3 " + words},
        {"role": "assistant", "content": "a3 " + words},
    ]
    kept = fit_history("system", history, "now", budget)
    assert kept == history[len(history) - len(kept) :]  # a suffix: only the oldest messages go
    for i, m in enumerate(kept):
        if m["role"] == "assistant":
            assert i > 0 and kept[i - 1]["role"] == "user" and kept[i - 1]["content"][1:2] == m["content"][1:2]


def test_long_conversation_is_trimmed_before_it_reaches_the_llm():
    from hikari_core.config import Config
    from hikari_core.engines import Engines
    from hikari_core.server import create_app

    llm = RecordingLLM()
    app = create_app(
        Config(engines="mock", llm_num_ctx=1500, llm_max_tokens=300),
        engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()),
        warmup=False,
    )
    with TestClient(app).websocket_connect("/ws") as ws:
        hello(ws)
        for i in range(8):
            ws.send_json(env("text.in", {"text": f"echo: reply {i}. " + "more words here " * 40}))
            until_done(ws)
    last = llm.calls[-1]
    assert last[0]["role"] == "system" and last[-1]["content"].startswith("echo: reply 7")
    assert len(last) < 2 + 2 * 7  # some of the 7 earlier exchanges were dropped to fit 1,200 prompt tokens


def _exchanges(n: int, start: int = 0) -> list[dict]:
    out = []
    for i in range(start, start + n):
        out += [{"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": f"a{i}"}]
    return out


def test_cache_window_is_append_only_until_it_jumps():
    from hikari_core.prompt import cache_window

    history = _exchanges(3)
    window, anchor = cache_window(history, None, max_messages=8, keep_messages=4)
    assert window == history and anchor is history[0]
    history += _exchanges(1, 3)  # 8 messages: still fits, same start
    window, anchor = cache_window(history, anchor, 8, 4)
    assert window == history and anchor is history[0]
    history += _exchanges(1, 4)  # 10 > 8: jump to the newest 4
    window, anchor = cache_window(history, anchor, 8, 4)
    assert [m["content"] for m in window] == ["u3", "a3", "u4", "a4"] and anchor is window[0]
    history += _exchanges(1, 5)  # append-only again from the new start
    window, anchor = cache_window(history, anchor, 8, 4)
    assert [m["content"] for m in window] == ["u3", "a3", "u4", "a4", "u5", "a5"]


def test_cache_window_survives_deletions_and_starts_at_a_user_message():
    from hikari_core.prompt import cache_window

    history = _exchanges(4)
    _, anchor = cache_window(history, None, 8, 4)
    assert anchor is history[0]
    history.pop(0)  # the anchor itself was trimmed away: start from the first question left
    window, anchor = cache_window(history, anchor, 8, 4)
    assert window == history[1:] and anchor is history[1]
    del history[:1]  # trimmed in front of the anchor: it doesn't move
    history[:0] = [{"role": "user", "content": "old"}]
    window, _ = cache_window(history, anchor, 8, 4)
    assert window[0] is anchor
    # a lone user message (a failed turn) shifts the pairs, so the newest 4 would start at an assistant reply
    history = [*_exchanges(6), {"role": "user", "content": "failed"}]
    window, _ = cache_window(history, history[0], 8, 4)
    assert [m["content"] for m in window] == ["u5", "a5", "failed"]


def test_prompt_prefix_stays_stable_between_window_jumps():
    """Once a conversation is longer than the window, the history sent must not slide every turn: each prompt
    should extend the previous one (so Ollama's prompt cache matches), except at the occasional jump."""
    client, llm = make_client()
    turns = 30
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        for i in range(turns):
            ws.send_json(env("text.in", {"text": f"echo: Reply {i}."}))
            until_done(ws)
    n = Config().history_turns
    prompts = [call[:-1] for call in llm.calls]  # without the new user message
    jumps = sum(1 for a, b in zip(prompts, prompts[1:], strict=False) if b[: len(a)] != a)
    assert 1 <= jumps <= turns // (n // 2), f"{jumps} prefix changes in {turns} turns"
    assert all(len(p) - 1 <= 2 * n for p in prompts)  # never more than the window allows
    assert len(prompts[-1]) - 1 >= n  # still a real amount of context


def test_stt_language_drives_the_reply_hint():
    """A Hima-style transcript tagged hinglish (Devanagari + English words) gets the Devanagari-Hinglish hint, even
    though Devanagari outnumbers Latin letters (a script count alone would say Hindi)."""
    from hikari_core.engines import Transcript

    class HinglishSTT(MockSTT):
        def transcribe(self, samples, rate):
            # Not a reminder ask: those are answered locally without the LLM (local_answers), which would
            # leave no LLM call carrying the hint this test checks.
            return Transcript(text="यार कल मेरी meeting है, क्या plan है?", language="hinglish")

    client, llm = make_client(stt=HinglishSTT())
    rate = 16000
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(
            env(
                "audio.in.chunk",
                {
                    "seq": 0,
                    "sampleRate": rate,
                    "encoding": "pcm_s16le",
                    "data": encode_pcm16(np.full(rate, 0.1, np.float32)),
                    "pushToTalk": True,
                },
            )
        )
        ws.send_json(env("turn.end", {"reason": "push_to_talk"}))
        until_done(ws)
        ws.send_json(env("text.in", {"text": "Aaj ka plan kya hai yaar?"}))  # typed, romanised
        until_done(ws)
    spoken, typed = llm.calls[0][-1]["content"], llm.calls[1][-1]["content"]
    assert "Devanagari script, with English words in Latin letters" in spoken
    assert "romanised Hindi" in typed


def test_heard_language_follows_stt_not_the_character():
    """The weak-score Hinglish turn end is gated on what the user spoke (STT), never on the character's reply
    language (every pack defaults to hinglish)."""
    from hikari_core.engines import Transcript

    langs = iter(["en", "hinglish"])

    class LangSTT(MockSTT):
        def transcribe(self, samples, rate):
            return Transcript(text="kal meeting hai yaar", language=next(langs))

    client, _ = make_client(stt=LangSTT())
    hub = client.app.state.hub
    rate = 16000
    chunk = {
        "seq": 0,
        "sampleRate": rate,
        "encoding": "pcm_s16le",
        "pushToTalk": True,
        "data": encode_pcm16(np.full(rate, 0.1, np.float32)),
    }
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        assert hub.heard_language is None
        for expected in ("en", "hinglish"):
            ws.send_json(env("audio.in.chunk", chunk))
            ws.send_json(env("turn.end", {"reason": "push_to_talk"}))
            until_done(ws)
            assert hub.heard_language == expected


def test_legacy_whisper_model_override_keeps_whisper(monkeypatch):
    """Before Hima-ASR, HIKARI_STT_MODEL always named a Whisper repo; it must not be handed to Hima-ASR."""
    from hikari_core.config import from_env_and_args

    monkeypatch.delenv("HIKARI_STT", raising=False)
    monkeypatch.setenv("HIKARI_STT_MODEL", "mlx-community/whisper-large-v3-turbo")
    cfg = from_env_and_args([])
    assert cfg.stt == "whisper" and cfg.stt_model == "mlx-community/whisper-large-v3-turbo"
    monkeypatch.delenv("HIKARI_STT_MODEL")
    assert from_env_and_args([]).stt == "hima"  # nothing set: Hima-ASR
    assert from_env_and_args(["--stt-model", "Prahaladha/hima-asr-mlx-8bit"]).stt == "hima"
    assert from_env_and_args(["--stt", "hima", "--stt-model", "x/whisper-y"]).stt == "hima"  # explicit wins


def test_stt_flag_selects_engine_and_falls_back(monkeypatch):
    """--stt hima falls back to Whisper when Hima can't be imported; with neither, voice turns report an error."""
    import builtins

    from hikari_core.config import from_env_and_args
    from hikari_core.engines import build_stt

    real_import = builtins.__import__
    blocked: set[str] = set()

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if any(b in name for b in blocked) or any(f"{name}.{f}" in blocked for f in fromlist or ()):
            raise ImportError(f"blocked {name}")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    cfg = from_env_and_args(["--stt", "hima"])
    blocked |= {"stt_hima", "stt_whisper"}
    assert build_stt(cfg) is None
    assert from_env_and_args(["--stt", "whisper"]).stt == "whisper"
    assert cfg.stt_model is None


@pytest.mark.parametrize("persona", ["", "# Reze\n\n## Identity\nAn adult café worker."])
def test_prompt_lists_every_protocol_cue(persona):
    from hikari_core.prompt import system_prompt
    from hikari_core.text.tags import EMOTIONS, GESTURES

    p = system_prompt(persona, "Reze")
    assert all(g in p for g in GESTURES) and all(e in p for e in EMOTIONS - {"neutral"})
    assert "Reze" in p


def test_real_persona_files_build_prompts():
    from pathlib import Path

    from hikari_core.prompt import system_prompt

    packs = sorted((Path(__file__).resolve().parents[2] / "characters").glob("*/persona.md"))
    assert packs, "no persona.md files found"
    for f in packs:
        assert f.read_text().strip() in system_prompt(f.read_text(), f.parent.name)


def test_live_preferences_do_not_change_endpoints():
    client, llm = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("settings.update", {"profile": "lite", "language": "hi", "url": "https://example.org"}))
        assert ws.receive_json()["payload"]["code"] == "bad_message"
        ws.send_json(env("settings.update", {"profile": "lite", "language": "hi"}))
        ws.send_json(env("text.in", {"text": "Hello there"}))
        until_done(ws)
        assert client.app.state.hub.profile == "lite"
        assert "Reply in Hindi" in llm.calls[-1][-1]["content"]


def test_random_websites_cannot_open_voice_lab():
    from starlette.websockets import WebSocketDisconnect

    client, _ = make_client()
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws", headers={"Origin": "https://example.org"}):
        pass
