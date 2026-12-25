import base64
import io
import wave

import httpx
import numpy as np
import pytest

from hikari_core.engines import Engines
from hikari_core.engines.align import align
from hikari_core.engines.cloud_speech import STT_MODELS, TTS_MODELS, CloudSTT, CloudTTS
from hikari_core.engines.llm import OllamaLLM
from hikari_core.engines.mock import MockTTS
from hikari_core.engines.tts_cache import CachedTTS
from hikari_core.profiles import apply, choose, release


def test_alignment_keeps_closures_vowels_and_silence():
    sound = np.r_[np.zeros(2400), np.ones(4800) * 0.2, np.zeros(2400), np.ones(4800) * 0.25, np.zeros(2400)]
    spans = align(["a", "p", "i"], sound, 24000)
    assert [s["p"] for s in spans] == ["a", "p", "i"]
    assert spans[0]["start"] == 100 and spans[-1]["end"] == 600
    assert spans[1]["start"] <= 350 < spans[1]["end"]
    assert not align(["m"], np.zeros(16000), 16000)


@pytest.mark.parametrize("provider", STT_MODELS)
def test_remote_stt(monkeypatch, provider):
    monkeypatch.setenv(f"HIKARI_KEY_{provider.upper()}", "test-key")
    engine = CloudSTT(provider, next(iter(STT_MODELS[provider])))

    def respond(request):
        assert request.url.scheme == "https" and b"RIFF" in request.content
        assert any("test-key" in v for v in request.headers.values())
        return httpx.Response(200, json={"text": "hello", "transcript": "hello"})

    engine.client.close()
    engine.client = httpx.Client(transport=httpx.MockTransport(respond))
    assert engine.transcribe(np.zeros(24000), 24000).text == "hello"
    engine.close()


@pytest.mark.parametrize(("provider", "model"), [(p, m) for p, ms in TTS_MODELS.items() for m in ms])
def test_remote_tts(monkeypatch, provider, model):
    monkeypatch.setenv(f"HIKARI_KEY_{provider.upper()}", "test-key")
    engine = CloudTTS(provider, model)
    pcm = (np.sin(np.arange(24000) / 15) * 10000).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", "NONE"))
        w.writeframes(pcm)
    data = base64.b64encode(buf.getvalue()).decode()
    requests = []

    def respond(request):
        requests.append(request)
        assert request.url.scheme == "https" and b"Hello" in request.content
        if provider == "elevenlabs":
            return httpx.Response(200, content=pcm)
        if provider == "cartesia":
            return httpx.Response(200, content=buf.getvalue())
        if provider == "sarvam":
            return httpx.Response(200, json={"audios": [data]})
        return httpx.Response(
            200, json={"steps": [{"type": "model_output", "content": [{"type": "audio", "data": data}]}]}
        )

    engine.client.close()
    engine.client = httpx.Client(transport=httpx.MockTransport(respond))
    tts = CachedTTS(engine)
    tts.warmup()
    assert not requests
    reply = tts.synthesize("Hello", "en")
    assert reply.rate == 24000 and len(reply.samples) == 24000 and reply.phonemes
    assert len(requests) == 1
    engine.close()


def test_no_key_never_dispatches(monkeypatch):
    monkeypatch.delenv("HIKARI_KEY_GROQ", raising=False)
    engine = CloudSTT("groq", "whisper-large-v3-turbo")
    with pytest.raises(RuntimeError, match="key"):
        engine.transcribe(np.ones(1600), 16000)
    engine.close()


def test_memory_profile_limits_and_release():
    assert [choose("auto", n * 2**30) for n in (8, 16, 32)] == ["lite", "standard", "max"]
    llm = OllamaLLM("http://localhost:11434", "example", 0.1, 10)
    tts = CachedTTS(MockTTS())
    e = Engines(None, llm, tts)
    apply(e, "lite")
    assert llm.keep_alive == "2m" and tts.max_entries == 32
    tts.synthesize("Hello", "en")
    assert tts._cache
    release(e)
    assert not tts._cache


@pytest.mark.parametrize("args", [["--engines", "mock"], ["--replay-turn", "example.jsonl"]])
def test_simulated_sessions_default_to_private_databases(monkeypatch, args):
    from hikari_core.config import from_env_and_args

    monkeypatch.delenv("HIKARI_MEMORY_DB", raising=False)
    monkeypatch.delenv("HIKARI_VOICE_DB", raising=False)
    config = from_env_and_args(args)
    assert config.memory_db == config.voice_db == ":memory:"
    assert config.embed_model is None
    assert from_env_and_args([*args, "--memory-db", "test.db"]).memory_db == "test.db"
