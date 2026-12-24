"""Exercise Voice Lab with generated PCM. Tests never open a microphone or download models."""

import asyncio
import base64
import io
import wave

import numpy as np
import pytest

from hikari_core.engines import Speech
from hikari_core.engines.tts_cache import CachedTTS
from hikari_core.voicelab import MIN_CLIPS, VoiceLab, script


def wav(hz=180, seconds=1, rate=24000, volume=0.2):
    audio = io.BytesIO()
    with wave.open(audio, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "NONE"))
        tone = volume * np.sin(2 * np.pi * hz * np.arange(seconds * rate) / rate)
        w.writeframes((tone * 32767).astype("<i2").tobytes())
    return base64.b64encode(audio.getvalue()).decode()


def agreement(other=False):
    keys = ("present", "adult", "private", "withdraw", "noDeception") if other else ("own", "private")
    return dict(
        version=1, owner="other" if other else "self", attestations=[dict(key=k, text=k, agreed=True) for k in keys]
    )


class Engine:
    name = "test"
    voice_revision = 0
    adapter = None

    def select_adapter(self, w):
        self.voice_revision += 1
        self.adapter = w

    def synthesize(self, text, language, voice=None):
        return Speech(np.ones(10) * (1 if self.adapter else 0), 24000)


class Trainer:
    def step(self, engine, text, audio):
        assert audio.shape == (24000,)
        return 0.5

    def weights(self):
        return [0.1] * 256


async def discard(_):
    pass


@pytest.fixture
async def lab(tmp_path):
    lab = VoiceLab(str(tmp_path / "lab.db"), Engine(), discard)
    lab.request("voice.create", "one", {"name": "One", "language": "en"})
    yield lab
    await lab.close()


async def test_consent_and_dataset(lab):
    with pytest.raises(ValueError, match="consent"):
        lab.request("clip.saved", "one", {})
    with pytest.raises(ValueError, match="consent"):
        lab.request("train.start", "one", {})
    with pytest.raises(ValueError, match="consent"):
        lab.request("consent.record", "one", {**agreement(), "attestations": []})
    other = dict(**agreement(True), speakerName="Test", relationship="Friend")
    with pytest.raises(ValueError, match="statement"):
        lab.request("consent.record", "one", other)
    other["statement"] = dict(text="Test", audio=wav(), durationMs=8000)
    with pytest.raises(ValueError, match="length"):
        lab.request("consent.record", "one", other)
    other["statement"]["audio"] = wav(seconds=6)
    lab.request("consent.record", "one", other)
    assert lab.request("consent.record", "one", agreement())[0][1]["owner"] == "other"
    lab.db.commit()
    data = dict(lineId="en-1", text=script("en")["en-1"], take=1)
    for bad in ("!", "AAAA", wav(volume=1), wav(volume=0), wav(rate=16000)):
        replies = []

        async def send(body, replies=replies):
            replies.append(body)

        await lab.handle("clip.saved", "one", dict(**data, audio=bad), send)
        assert replies[0]["op"] == "clip.ack" and replies[0]["data"]["ok"] is False
    lab.request("clip.saved", "one", dict(**data, audio=wav()))
    lab.request("clip.saved", "one", dict(**data, audio=wav(210)))
    assert lab.listing()["voices"][0]["clips"] == 1
    with pytest.raises(ValueError, match="separately"):
        lab.request("clip.saved", "one", dict(lineId="en-2", text=script("en")["en-2"], audio=wav(210)))
    with pytest.raises(ValueError, match="at least"):
        lab.request("train.start", "one", {})


def populate(lab):
    lab.request("consent.record", "one", agreement())
    for i, (line, text) in enumerate(list(script("en").items())[:MIN_CLIPS]):
        lab.request("clip.saved", "one", dict(lineId=line, text=text, audio=wav(220 + i)))


async def test_fit_select_restore_delete(lab, monkeypatch, tmp_path):
    populate(lab)
    events = []

    async def publish(event):
        events.append(event)

    lab.publish = publish
    monkeypatch.setattr("hikari_core.voicelab.Fit", Trainer)
    monkeypatch.setattr("hikari_core.voicelab.evaluation", lambda *_: {"samples": [{"text": "test"}], "metrics": []})
    lab.request("train.start", "one", {})
    await lab.jobs["one"]
    assert sum(e["data"].get("stage") == "training" for e in events) == MIN_CLIPS - 1
    assert lab.listing()["voices"][0]["status"] == "ready"
    pair = lab.request("ab.next", "one", {})[0][1]
    vote = dict(pairId=pair["pairId"], shown=dict(A="adapter", B="base"), choice="A", preferred="adapter")
    with pytest.raises(ValueError):
        lab.request("ab.result", "one", vote)
    lab.request("ab.result", "one", dict(**vote, listened=dict(A=True, B=True)))
    tts = CachedTTS(lab.engine)
    assert tts.synthesize("hi", "en").samples.sum() == 0
    with lab.db:
        lab.request("voice.select", "one", {"selected": True})
    assert tts.synthesize("hi", "en").samples.sum() == 10
    restored = VoiceLab(str(tmp_path / "lab.db"), Engine(), discard)
    assert restored.engine.adapter == Trainer().weights()
    await restored.close()
    lab.request("voice.delete", "one", {})
    for table in ("voices", "clips", "comparisons"):
        assert lab.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert tts.synthesize("hi", "en").samples.sum() == 0


async def test_queued_cancel_then_delete(lab):
    populate(lab)
    for op in ("train.cancel", "voice.delete"):
        lab.request("train.start", "one", {})
        lab.request(op, "one", {})
        await asyncio.sleep(0)
        assert not lab.jobs
    assert not lab.listing()["voices"]
