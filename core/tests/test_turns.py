"""Always-listening turn-taking: the detector state machine, and open-mic turns through the WebSocket hub."""

from __future__ import annotations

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

    def test_mid_sentence_pause_then_more_speech_is_one_turn(self):
        answers = iter([0.2, 0.9])  # "I want to…" (pause) "…order pizza." (pause)
        d = TurnDetector(vad=EnergyVAD(), is_complete=lambda a: next(answers))
        ev = run(d, np.concatenate([tone(0.8), silence(0.4), tone(0.8), silence(0.6)]))
        assert [e.kind for e in ev] == ["speech_start", "turn_end"]
        assert len(ev[1].audio) / RATE > 1.8

    def test_short_blip_is_dropped(self):
        d = TurnDetector(vad=EnergyVAD())
        assert [e.kind for e in run(d, np.concatenate([tone(0.15), silence(1.0)]))] == ["speech_start"]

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
        ws.send_json(env("audio.in.chunk", {"seq": seq, "sampleRate": RATE, "encoding": "pcm_s16le",
                                            "data": encode_pcm16(audio[i : i + 320]), "pushToTalk": False}))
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
        stream(ws, np.concatenate([tone(1.0), silence(1.0)]))  # her voice leaking back into the mic
        ws.send_json(env("memory.query", {}, id="probe"))
        assert ws.receive_json()["replyTo"] == "probe"  # no turn frames were sent before the probe reply
    assert len(llm.calls) == 1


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
    import time as _time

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
        while not (frames and frames[-1]["type"] == "state" and frames[-1]["payload"]["state"] == "idle"
                   and any(f["type"] == "stt.final" for f in frames)):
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
            ws.send_json(env("audio.in.chunk", {"seq": i, "sampleRate": rate, "encoding": "pcm_s16le",
                                                "data": encode_pcm16(audio[s : s + rate // 50]), "pushToTalk": False}))
        frames = until_done(ws)
    assert any(f["type"] == "turn.start" for f in frames)
