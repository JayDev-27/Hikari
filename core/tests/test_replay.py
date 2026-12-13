"""Recorded turns replay through the normal WebSocket routes without speech models."""

from __future__ import annotations

import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hikari_core.audio import encode_pcm16
from hikari_core.config import Config
from hikari_core.replay import Recording
from hikari_core.server import create_app

from .test_server import env, hello, make_client, until_done


def send_voice(ws) -> None:
    ws.send_json(
        env(
            "audio.in.chunk",
            {
                "seq": 0,
                "sampleRate": 16000,
                "encoding": "pcm_s16le",
                "data": encode_pcm16(np.zeros(3200, dtype=np.float32)),
                "pushToTalk": True,
            },
        )
    )
    ws.send_json(env("turn.end", {"reason": "push_to_talk"}))


@pytest.fixture
def recorded_turn(tmp_path):
    client, _ = make_client()
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        send_voice(ws)
        frames = until_done(ws)
    path = tmp_path / "turn.jsonl"
    path.write_text("\n".join(map(json.dumps, frames)), encoding="utf-8")
    return path, frames


def test_replay_reuses_audio_and_cues_with_a_fresh_turn_id(recorded_turn, assert_valid):
    path, original = recorded_turn
    client = TestClient(create_app(Config(replay_turn=path), warmup=False))
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        send_voice(ws)
        voice = until_done(ws)
        ws.send_json(env("text.in", {"text": "Replay the same reply"}))
        typed = until_done(ws)

    assert_valid([*voice, *typed])
    assert [(f["type"], f["payload"]) for f in voice] == [(f["type"], f["payload"]) for f in original]
    assert typed[0]["payload"]["reason"] == "text"
    assert not any(f["type"].startswith("stt.") for f in typed)
    assert {f["turnId"] for f in voice} == {voice[0]["turnId"]}
    assert len({original[0]["turnId"], voice[0]["turnId"], typed[0]["turnId"]}) == 3


def test_barge_in_interrupts_waiting_replay_frames(recorded_turn):
    path, frames = recorded_turn
    for frame in frames[1:]:
        frame["ts"] += 60_000
    path.write_text("\n".join(map(json.dumps, frames)), encoding="utf-8")
    client = TestClient(create_app(Config(replay_turn=path), warmup=False))
    with client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "Play"}))
        started = ws.receive_json()
        assert started["type"] == "turn.start"
        ws.send_json(env("barge_in", {"source": "ui"}))
        stopped = ws.receive_json()
    assert stopped["type"] == "tts.end"
    assert stopped["payload"]["reason"] == "barge_in"
    assert stopped["turnId"] == started["turnId"]


def test_replay_rejects_truncated_recording(recorded_turn):
    _, frames = recorded_turn
    with pytest.raises(ValueError, match="one complete turn"):
        Recording.parse([json.dumps(f) for f in frames[:-1]])
