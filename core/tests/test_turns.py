"""Always-listening turn-taking: the detector state machine, and open-mic turns through the WebSocket hub."""

from __future__ import annotations

import time as _time

import numpy as np
import pytest

from hikari_core.audio import encode_pcm16
from hikari_core.turns import EnergyVAD, TurnDetector

RATE = 16000


def tone(seconds: float, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * RATE), np.float32)


def run(detector: TurnDetector, audio: np.ndarray, chunk: int = 320) -> list:
    events = []
    for i in range(0, len(audio), chunk):  # 20 ms chunks, like the app
        events += detector.feed(audio[i : i + chunk])
    return events


def test_smart_turn_input_is_left_padded_like_the_reference():
    from hikari_core.turns import last_seconds

    short = tone(2.0)
    x = last_seconds(short, 8)
    assert len(x) == 8 * RATE
    assert not x[: 6 * RATE].any()  # silence first…
    assert np.array_equal(x[-2 * RATE :], short)  # …and the utterance ends the window
    long = np.arange(10 * RATE, dtype=np.float32)
    assert np.array_equal(last_seconds(long, 8), long[-8 * RATE :])  # longer: keep the most recent 8 s


class TestDetector:
    def test_silence_only_endpoint(self):
        d = TurnDetector(vad=EnergyVAD())
        ev = run(d, np.concatenate([silence(0.5), tone(1.0), silence(1.5)]))
        assert [e.kind for e in ev] == ["speech_start", "turn_end"]
        end = ev[1]
        assert end.reason == "silence" and 700 <= end.silence_ms < 740
        # utterance = pre-roll + speech + the silence waited for
        assert 1.0 + 0.3 <= len(end.audio) / RATE <= 1.0 + 0.4 + 0.75

    def test_smart_turn_complete_ends_after_short_pause(self):
        calls = []
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: calls.append(len(a)) or 0.9)
        ev = run(d, np.concatenate([tone(1.0), silence(1.0)]))
        assert [e.kind for e in ev] == ["speech_start", "turn_end"]
        assert ev[1].reason == "complete" and 200 <= ev[1].silence_ms < 260
        assert len(calls) == 1

    def test_incomplete_waits_then_forces_end(self):
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: 0.1)
        ev = run(d, np.concatenate([tone(1.0), silence(2.0)]))
        assert ev[-1].kind == "turn_end" and ev[-1].reason == "silence" and ev[-1].silence_ms >= 1500

    def test_weak_smart_turn_score_ends_sooner_for_hinglish(self):
        # Hinglish-like weak score (e.g. 0.11): only with Hinglish language hint,
        # end sooner than full force_ms. Score alone overlaps unfinished speech.
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: 0.11, language="hinglish")
        ev = run(d, np.concatenate([tone(1.0), silence(2.0)]))
        end = ev[-1]
        assert end.kind == "turn_end"
        assert end.reason == "silence"
        assert 480 <= end.silence_ms < 540

    def test_weak_score_without_hinglish_language_waits_full_force(self):
        # Same weak score, but no Hinglish language hint: unfinished speech must wait.
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: 0.11, language="en")
        ev = run(d, np.concatenate([tone(1.0), silence(2.0)]))
        end = ev[-1]
        assert end.kind == "turn_end"
        assert end.reason == "silence"
        assert end.silence_ms >= 1500

    def test_weak_score_without_language_hint_waits_full_force(self):
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: 0.11)
        ev = run(d, np.concatenate([tone(1.0), silence(2.0)]))
        assert ev[-1].reason == "silence" and ev[-1].silence_ms >= 1500

    def test_strong_smart_turn_still_ends_promptly(self):
        # English/Hindi (> 0.5) is unaffected: ends at the check_ms pause.
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: 0.9)
        ev = run(d, np.concatenate([tone(1.0), silence(1.0)]))
        end = ev[-1]
        assert end.reason == "complete"
        assert end.silence_ms < 300

    def test_zero_smart_turn_still_forces_full_wait(self):
        # A score of 0 still waits the full force_ms (1500 ms).
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: 0.0)
        ev = run(d, np.concatenate([tone(1.0), silence(2.0)]))
        end = ev[-1]
        assert end.reason == "silence"
        assert end.silence_ms >= 1500

    def test_mid_sentence_pause_then_more_speech_is_one_turn(self):
        answers = iter([0.2, 0.9])  # "I want to…" (pause) "…order pizza." (pause)
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: next(answers))
        ev = run(d, np.concatenate([tone(0.8), silence(0.4), tone(0.8), silence(0.6)]))
        assert [e.kind for e in ev] == ["speech_start", "turn_end"]
        assert len(ev[1].audio) / RATE > 1.8

    def test_two_blips_with_a_gap_do_not_add_up_to_speech(self):
        d = TurnDetector(vad=EnergyVAD())
        ev = run(d, np.concatenate([tone(0.15), silence(0.5), tone(0.15), silence(1.0)]))
        assert ev == []  # neither sound qualifies on its own; nothing is announced or ended

    def test_a_short_dip_inside_real_speech_still_counts(self):
        d = TurnDetector(vad=EnergyVAD())
        ev = run(d, np.concatenate([tone(0.15), silence(0.06), tone(0.4), silence(1.0)]))  # a dip between syllables
        assert [e.kind for e in ev] == ["speech_start", "turn_end"]

    def test_short_blip_produces_no_events_at_all(self):
        d = TurnDetector(vad=EnergyVAD())
        assert run(d, np.concatenate([tone(0.15), silence(1.0)])) == []  # no speech_start, no turn_end

    def test_speech_start_waits_for_the_minimum_duration(self):
        d = TurnDetector(vad=EnergyVAD())
        events, fed = [], 0
        audio = np.concatenate([silence(0.2), tone(1.0)])
        for i in range(0, len(audio), 320):
            got = d.feed(audio[i : i + 320])
            fed = i + 320
            if got:
                events += got
                break
        assert [e.kind for e in events] == ["speech_start"]
        assert fed / RATE - 0.2 >= 0.25  # announced only after ≥ 250 ms of sound

    def test_noise_under_threshold_never_starts(self):
        d = TurnDetector(vad=EnergyVAD())
        assert run(d, tone(2.0, amp=0.005)) == []


def test_fetch_script_pins_the_same_turn_models():
    import importlib.util
    from pathlib import Path

    from hikari_core.turns import SILERO, SMART_TURN

    path = Path(__file__).resolve().parents[2] / "scripts" / "fetch_models.py"
    spec = importlib.util.spec_from_file_location("fetch_models", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.TURN_MODELS == [SILERO, SMART_TURN]


# ---------- through the hub (mock engines + loudness VAD) ----------

from tests.test_server import env, hello, make_client, until_done  # noqa: E402


def stream(ws, audio: np.ndarray, start_seq: int = 0) -> int:
    seq = start_seq
    for i in range(0, len(audio), 320):
        ws.send_json(
            env(
                "audio.in.chunk",
                {
                    "seq": seq,
                    "sampleRate": RATE,
                    "encoding": "pcm_s16le",
                    "data": encode_pcm16(audio[i : i + 320]),
                    "pushToTalk": False,
                },
            )
        )
        seq += 1
    return seq


def test_open_mic_turn(assert_valid):
    client, llm = make_client()
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        stream(ws, np.concatenate([silence(0.3), tone(1.0), silence(1.0)]))
        frames = until_done(ws)
    assert_valid(frames)
    assert frames[0]["type"] == "state" and frames[0]["payload"]["state"] == "listening"
    start = next(f for f in frames if f["type"] == "turn.start")
    assert start["payload"]["reason"] == "vad"
    stt = next(f for f in frames if f["type"] == "stt.final")
    assert stt["payload"]["text"].startswith("(mock)")
    # the VAD wait (700 ms of silence) is counted in the latency marks
    mark = next(f for f in frames if f["type"] == "latency.mark" and f["payload"]["stage"] == "stt_final")
    assert mark["payload"]["ms"] >= 700


def test_speech_during_playback_without_barge_in_is_ignored():
    client, llm = make_client()
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "hi"}))  # her reply: several seconds of audio queued in the app
        until_done(ws)
        # Her voice is audible after the 30 ms lead + 160 ms output latency. The test streams faster than real time,
        # so the onset the core computes lies ~250 ms before "now": wait until that is well inside her playback.
        _time.sleep(0.6)
        stream(ws, np.concatenate([tone(1.0), silence(1.0)]))  # her voice leaking back into the mic
        ws.send_json(env("memory.query", {}, id="probe"))
        assert ws.receive_json()["replyTo"] == "probe"  # no turn frames were sent before the probe reply
    assert len(llm.calls) == 1


def test_playback_timeline_counts_lead_and_output_latency():
    """Speech just before her voice is audible is the user's; her audible tail (after the data ends) is echo."""
    from hikari_core.config import Config
    from hikari_core.engines import Engines
    from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
    from hikari_core.server import Hub

    hub = Hub(Config(engines="mock", output_latency_ms=160), Engines(MockSTT(), MockLLM(), MockTTS()))
    t0 = _time.monotonic()
    hub._queue_playback(0.5)
    assert not hub.playing()  # sent, but not audible yet (lead + output latency)
    ((start, end),) = hub.audible
    assert start == pytest.approx(t0 + 0.19, abs=0.02)
    assert end == pytest.approx(t0 + 0.69, abs=0.02)  # audible tail ends 160 ms after the data
    assert hub.sched_until == pytest.approx(t0 + 0.53, abs=0.02)  # the app's own cursor has no output latency
    hub._queue_playback(0.5)  # arrives before the cursor: appended gaplessly to the same run
    assert len(hub.audible) == 1 and hub.audible[0][1] == pytest.approx(t0 + 1.19, abs=0.02)
    _time.sleep(0.2)
    assert hub.playing()


def test_chunk_after_the_queue_ran_dry_starts_a_new_run_with_its_own_lead():
    """The app's queue ran dry but the last chunk's tail is still in the output buffer when the next chunk comes:
    the app schedules it with a fresh 30 ms lead, so there's a real gap; it is not one continuous run."""
    from hikari_core.config import Config
    from hikari_core.engines import Engines
    from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
    from hikari_core.server import Hub

    hub = Hub(Config(engines="mock", output_latency_ms=160), Engines(MockSTT(), MockLLM(), MockTTS()))
    hub._queue_playback(0.1)  # cursor at +0.13 s; audible +0.19 → +0.29 s
    _time.sleep(0.2)  # past the cursor, inside the audible tail
    assert hub.playing()
    t1 = _time.monotonic()
    hub._queue_playback(0.3)
    assert len(hub.audible) == 2  # two runs, not one stretched run
    first, second = hub.audible
    assert second[0] == pytest.approx(t1 + 0.19, abs=0.02)  # new lead + output latency
    assert second[0] > first[1]  # a real gap between the first run's tail and the second run
    _time.sleep(first[1] - _time.monotonic() + 0.02)  # inside the gap
    assert not hub.playing()  # speech here is the user's, not echo
    hub._stop_playback()
    assert hub.audible == [] and not hub.playing()


def test_turn_models_load_lazily_not_before_the_server_starts():
    from hikari_core.config import Config
    from hikari_core.engines import Engines
    from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
    from hikari_core.server import Hub

    hub = Hub(Config(engines="auto"), Engines(MockSTT(), MockLLM(), MockTTS()))
    assert hub.make_detector is None  # nothing loaded or downloaded in the constructor


def test_speech_start_reports_when_the_sound_began():
    d = TurnDetector(vad=EnergyVAD())
    events = []
    for i in range(0, RATE, 320):  # one second of speech, 20 ms at a time
        events += d.feed(tone(1.0)[i : i + 320])
        if events:
            break
    (ev,) = events
    assert ev.kind == "speech_start"
    assert 250 <= ev.onset_ago_ms <= 300  # announced after the 250 ms minimum, about that long after onset


def test_echo_is_judged_at_speech_onset_not_at_announcement():
    """User speaks just before her voice becomes audible; by the time it qualifies (250 ms later) she is audible."""
    from hikari_core.config import Config
    from hikari_core.engines import Engines
    from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
    from hikari_core.server import Hub

    hub = Hub(Config(engines="mock", output_latency_ms=160), Engines(MockSTT(), MockLLM(), MockTTS()))
    t0 = _time.monotonic()
    hub._queue_playback(1.0)  # audible from t0 + 0.19 s
    assert not hub.playing(at=t0 + 0.05)  # onset before she was audible: the user's
    assert hub.playing(at=t0 + 0.3)  # inside her audible run
    assert not hub.playing(at=t0 + 1.3)  # after her audible tail


def test_cancelling_after_audio_was_sent_tells_the_app_to_stop_it():
    """User goes on talking after her first chunk was sent, but before her voice is audible (inside the lead and
    output latency): the core cancels the reply and must stop the app's queued audio itself."""
    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        stream(ws, np.concatenate([tone(0.6), silence(0.75)]))  # a turn ends on a pause…
        while ws.receive_json()["type"] != "tts.chunk":  # …and her first chunk is sent
            pass
        stream(ws, np.concatenate([tone(1.0), silence(1.0)]), 200)  # the user goes on at once
        frames = []
        while not any(f["type"] == "tts.end" for f in frames):
            frames.append(ws.receive_json())
    kinds = [f["type"] for f in frames]
    assert "barge_in" in kinds and kinds.index("barge_in") < kinds.index("tts.end")
    barge = next(f for f in frames if f["type"] == "barge_in")
    assert barge["payload"] == {"source": "core"}


def test_new_turn_clears_the_playback_estimate():
    """Her previous reply finished generating but its audio is still queued; a new turn starts. The app resets its
    queue on turn.start, so the core must stop treating that audio as audible too."""
    client, llm = make_client()
    hub = client.app.state.hub
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "hi"}))
        until_done(ws)  # generation done; several seconds of audio still "queued"
        assert hub.audible  # the core still expects her voice to be audible
        ws.send_json(env("text.in", {"text": "echo: next"}))
        assert ws.receive_json()["type"] == "turn.start"
        assert not hub.audible or hub.audible[0][0] > _time.monotonic()  # only the new turn's audio, if any yet
        until_done(ws)


def test_cough_while_she_is_thinking_does_not_cancel_her_reply():
    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "tell me something"}))
        assert ws.receive_json()["type"] == "turn.start"
        stream(ws, np.concatenate([tone(0.15), silence(0.8)]))  # a cough
        frames = until_done(ws)
    assert not any(f["type"] == "state" and f["payload"]["state"] == "listening" for f in frames)
    assert frames[-2]["payload"] == {"reason": "complete"}  # her reply finished; nothing interrupted it
    assert len(llm.calls) == 1


def _sentence_then_continuation(ws):
    """A sentence ends (700 ms pause), its reply starts, and the user goes on talking: the reply is cancelled and the
    sentence is held to be joined with what follows."""
    seq = stream(ws, np.concatenate([tone(0.8), silence(0.75)]))
    while ws.receive_json()["type"] != "turn.start":
        pass
    _time.sleep(0.05)
    stream(ws, tone(0.6), seq)  # the continuation starts (qualifies as speech)…
    frames = []
    while not any(f["type"] == "tts.end" and f["payload"]["reason"] == "barge_in" for f in frames):
        frames.append(ws.receive_json())
    return seq + 100


def test_mute_during_a_continuation_answers_the_earlier_sentence():
    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        _sentence_then_continuation(ws)
        _time.sleep(0.9)  # …then the stream stops (mute): the continuation is abandoned
        frames = until_done(ws)
    stt = next(f["payload"]["text"] for f in frames if f["type"] == "stt.final")
    assert 1.0 <= float(stt.split()[1]) < 2.0  # the earlier sentence (~0.8 s + pre-roll + pause), answered
    assert frames[-2]["payload"] == {"reason": "complete"}


def test_push_to_talk_during_a_continuation_keeps_the_earlier_sentence_in_front():
    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        _sentence_then_continuation(ws)
        ws.send_json(
            env(
                "audio.in.chunk",
                {
                    "seq": 0,
                    "sampleRate": RATE,
                    "encoding": "pcm_s16le",
                    "data": encode_pcm16(tone(1.0)),
                    "pushToTalk": True,
                },
            )
        )
        ws.send_json(env("turn.end", {"reason": "push_to_talk"}))
        frames = []
        while not any(f["type"] == "stt.final" for f in frames):
            frames.append(ws.receive_json())
    stt = next(f["payload"]["text"] for f in frames if f["type"] == "stt.final")
    assert float(stt.split()[1]) >= 2.0  # earlier sentence (~1.4 s) + the 1 s push-to-talk recording


def test_a_fragment_before_a_mute_cannot_combine_with_sound_after_it():
    client, llm = make_client()
    hub = client.app.state.hub
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        stream(ws, tone(0.07))  # two frames of sound, then the stream stops (mute)
        _time.sleep(0.9)
        det = next(iter(hub.clients.values())).detector
        assert det.idle  # the watchdog cleared the sub-threshold candidate and leftover audio
        stream(ws, np.concatenate([tone(0.2), silence(1.0)]), 50)  # 200 ms after unmuting: still only a blip
        ws.send_json(env("memory.query", {}, id="probe"))
        assert ws.receive_json()["replyTo"] == "probe"  # no listening, no turn
    assert llm.calls == []


def test_disconnect_during_a_continuation_still_answers_the_held_sentence():
    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    with client:
        with client.websocket_connect("/ws") as ws:
            hello(ws)
            _sentence_then_continuation(ws)  # sentence held, its reply cancelled unremembered
        # the app's socket closes here
        deadline = _time.monotonic() + 5
        while _time.monotonic() < deadline and not llm.calls[1:]:
            _time.sleep(0.05)
    assert len(llm.calls) >= 2  # the held sentence got its own reply after the disconnect
    assert llm.calls[-1][-1]["content"].startswith("(mock) 1.")


def test_muting_mid_utterance_drops_it_and_leaves_listening():
    """The app stops streaming (mute / switch to push-to-talk) after speech started, without telling the core."""
    client, llm = make_client()
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        stream(ws, tone(0.8))  # speech starts…
        assert ws.receive_json()["payload"]["state"] == "listening"
        _time.sleep(0.9)  # …and the stream just stops (no silence, no turn_end)
        idle = ws.receive_json()
        assert idle["type"] == "state" and idle["payload"]["state"] == "idle"
        # Open mic again later: the old partial utterance must not come back.
        stream(ws, np.concatenate([tone(0.5), silence(1.0)]), 100)
        frames = until_done(ws)
    stt = next(f["payload"]["text"] for f in frames if f["type"] == "stt.final")
    assert float(stt.split()[1]) < 2.0  # only the new ~0.5 s utterance (+ pre-roll + silence), not 0.8 s + it
    assert len(llm.calls) == 1


def test_push_to_talk_audio_resets_a_pending_open_mic_utterance():
    client, llm = make_client()
    hub = client.app.state.hub
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        stream(ws, tone(0.8))
        assert ws.receive_json()["payload"]["state"] == "listening"
        ws.send_json(
            env(
                "audio.in.chunk",
                {
                    "seq": 0,
                    "sampleRate": RATE,
                    "encoding": "pcm_s16le",
                    "data": encode_pcm16(tone(0.5)),
                    "pushToTalk": True,
                },
            )
        )
        assert ws.receive_json()["payload"]["state"] == "idle"
        assert not any(c.detector and c.detector.in_speech for c in hub.clients.values())  # nothing pending
        ws.send_json(env("turn.end", {"reason": "push_to_talk"}))
        frames = until_done(ws)
    assert frames[0]["payload"]["reason"] == "push_to_talk"
    assert len(llm.calls) == 1  # one push-to-talk turn; the open-mic fragment never became one


def test_text_turn_after_a_voice_turn_never_joins_old_audio():
    """Earlier voice turns must not be glued to new speech that interrupts a text turn."""
    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        stream(ws, np.concatenate([tone(1.0), silence(1.0)]))  # a finished voice turn
        until_done(ws)
        _time.sleep(5)  # let her reply "play" so the next speech isn't treated as echo
        ws.send_json(env("text.in", {"text": "a typed question"}))
        while ws.receive_json()["type"] != "turn.start":
            pass
        stream(ws, np.concatenate([tone(0.6), silence(1.0)]))  # user speaks while the text reply is thinking
        frames = []
        while not any(f["type"] == "stt.final" for f in frames):
            frames.append(ws.receive_json())
    stt = next(f["payload"]["text"] for f in frames if f["type"] == "stt.final")
    assert float(stt.split()[1]) < 2.0  # only the new speech (~0.6 s + pre-roll + silence), not the old 2 s turn


def test_capped_segment_is_not_cancelled_when_speech_continues():
    """Uninterrupted speech past the cap: the first segment's turn must be answered or remembered, never dropped."""
    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    hub = client.app.state.hub
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        hub.make_detector = lambda: TurnDetector(vad=EnergyVAD(), max_s=2)  # a short cap keeps the test fast
        stream(ws, np.concatenate([tone(4.5), silence(1.0)]))  # segment 1 hits the cap; speech goes on
        seen = []
        while sum(f["type"] == "tts.end" and f["payload"]["reason"] == "complete" for f in seen) < 1:
            seen.append(ws.receive_json())
        ws.send_json(env("text.in", {"text": "echo: done"}))  # settle, then inspect history
        until_done(ws)
    # Without the fix, each capped segment was cancelled unremembered when speech went on, and only the final
    # short segment (~1 s) reached history. Now the capped ~2 s segments are answered or remembered.
    users = [m["content"] for m in llm.calls[-1] if m["role"] == "user"]
    assert any(u.startswith("(mock) 2.") for u in users)


def test_max_length_turns_are_not_joined():
    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    hub = client.app.state.hub
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        hub.make_detector = lambda: TurnDetector(vad=EnergyVAD(), max_s=2)  # a short cap keeps the test fast
        stream(ws, tone(7.0))  # one long uninterrupted stretch: 3 capped segments
        stream(ws, silence(1.0), 400)
        seen = []
        while len([f for f in seen if f["type"] == "stt.final"]) < 1 or seen[-1]["type"] != "tts.end":
            seen.append(ws.receive_json())
    lengths = [float(f["payload"]["text"].split()[1]) for f in seen if f["type"] == "stt.final"]
    assert lengths and max(lengths) <= 2.5  # every segment stays at the cap; none were concatenated


def test_speech_during_playback_with_barge_in_becomes_a_turn():
    client, llm = make_client()
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "hi"}))
        until_done(ws)
        seq = stream(ws, tone(0.5))  # user talks over her…
        ws.send_json(env("barge_in", {"source": "ui", "playedUntilSeq": 0, "playedMsInSeq": 500}))  # …the app cuts her
        stream(ws, np.concatenate([tone(0.5), silence(1.0)]), seq)
        frames = until_done(ws)
    assert any(f["type"] == "turn.start" and f["payload"]["reason"] == "vad" for f in frames)
    assert len(llm.calls) == 2


def test_turn_ended_too_early_is_joined_with_what_follows():
    """The user pauses mid-sentence, the turn ends, they go on: one reply to the whole sentence, nothing lost."""

    from tests.test_server import SlowTTS

    client, llm = make_client(tts=SlowTTS())
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        seq = stream(ws, np.concatenate([tone(0.6), silence(0.75)]))  # "यार," → turn ends (700 ms silence)
        while ws.receive_json()["type"] != "turn.start":
            pass
        _time.sleep(0.05)
        stream(ws, np.concatenate([tone(1.0), silence(1.0)]), seq)  # "…कल मेरी meeting है"
        frames = []
        while not (
            frames
            and frames[-1]["type"] == "state"
            and frames[-1]["payload"]["state"] == "idle"
            and any(f["type"] == "stt.final" for f in frames)
        ):
            frames.append(ws.receive_json())
        ws.send_json(env("text.in", {"text": "echo: next"}))
        until_done(ws)
    stt = [f["payload"]["text"] for f in frames if f["type"] == "stt.final"]
    # mock STT reports the duration it was given: the joined audio (≈0.6 + 0.75 + pre-roll + 1.0 + 0.7 s)
    assert stt and float(stt[-1].split()[1]) >= 2.8
    # the cut-off first turn left no trace in the history
    history = llm.calls[-1][1:-1]
    assert [m["role"] for m in history] == ["user", "assistant"]


@pytest.mark.parametrize("rate", [16000, 48000])
def test_open_mic_resamples(rate):
    from hikari_core.audio import resample

    client, _ = make_client()
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        audio = resample(np.concatenate([tone(1.0), silence(1.0)]), RATE, rate)
        for i, s in enumerate(range(0, len(audio), rate // 50)):
            ws.send_json(
                env(
                    "audio.in.chunk",
                    {
                        "seq": i,
                        "sampleRate": rate,
                        "encoding": "pcm_s16le",
                        "data": encode_pcm16(audio[s : s + rate // 50]),
                        "pushToTalk": False,
                    },
                )
            )
        frames = until_done(ws)
    assert any(f["type"] == "turn.start" for f in frames)
