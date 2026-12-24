"""LLM router: failover before and during a reply, benching, provider.status reports, and hub integration."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from hikari_core.config import Config
from hikari_core.engines import Engines
from hikari_core.engines.llm import LLMError
from hikari_core.engines.mock import MockSTT, MockTTS
from hikari_core.engines.router import CONTINUE_NOTE, LLMRouter, cooldown, overlap
from hikari_core.protocol import PROTOCOL_VERSION, ProviderStatus
from hikari_core.server import create_app


class Fake:
    """Streams `pieces`; raises `fail` before the first piece, or after `fail_after` pieces."""

    def __init__(self, name, pieces=("Hello ", "there."), fail=None, fail_after=None, hang=False):
        self.name, self.model = name, f"{name}-model"
        self.pieces, self.fail, self.fail_after, self.hang = list(pieces), fail, fail_after, hang
        self.requests: list[list[dict]] = []
        self.primed = 0

    async def stream(self, messages):
        self.requests.append(messages)
        if self.hang:
            await asyncio.sleep(10)
        if self.fail is not None and self.fail_after is None:
            raise self.fail
        for i, p in enumerate(self.pieces):
            if self.fail_after is not None and i == self.fail_after:
                raise self.fail
            await asyncio.sleep(0)
            yield p

    async def prime(self, system, history=None):
        self.primed += 1


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def run(router, messages=None):
    async def go():
        return "".join([d async for d in router.stream(messages or [{"role": "user", "content": "hi"}])])

    return asyncio.run(go())


def test_single_healthy_provider_streams_and_reports_active():
    seen = []
    r = LLMRouter([Fake("groq"), Fake("ollama")], on_status=seen.append)
    assert run(r) == "Hello there." and r.name == "groq"
    assert len(seen) == 1 and seen[0]["status"] == "active"
    assert seen[0]["provider"] == "groq" and seen[0]["latencyMs"] >= 0


def test_failure_before_the_first_token_fails_over_and_benches():
    clock, seen = Clock(), []
    groq = Fake("groq", fail=LLMError("groq 503: busy", status=503))
    ollama = Fake("ollama", pieces=["Local ", "reply."])
    r = LLMRouter([groq, ollama], on_status=seen.append, clock=clock)
    assert run(r) == "Local reply." and r.name == "ollama"
    by = {s["provider"]: s for s in seen}
    assert by["groq"]["status"] == "benched" and "retry in 20 s" in by["groq"]["reason"]
    assert by["ollama"]["status"] == "failover" and by["ollama"]["reason"] == "Standing in for groq"
    for s in seen:
        ProviderStatus.model_validate(s)
    # while groq rests it isn't tried at all
    assert run(r) == "Local reply." and len(groq.requests) == 1
    # after its rest it's tried first again and takes over
    clock.t += 21
    groq.fail = None
    seen.clear()
    assert run(r) == "Hello there." and r.name == "groq"
    assert {s["provider"]: s["status"] for s in seen} == {"groq": "active", "ollama": "ok"}


def test_mid_reply_break_continues_without_repeating():
    groq = Fake(
        "groq", pieces=["Arre, masala chai ", "is the best. ", "Make it"], fail=httpx.ReadTimeout("x"), fail_after=2
    )
    # the next provider restates the last words before going on, as LLMs do
    ollama = Fake("ollama", pieces=["is the best. Make it ", "strong, with ginger."])
    r = LLMRouter([groq, ollama])
    assert run(r) == "Arre, masala chai is the best. Make it strong, with ginger."
    cont = ollama.requests[0]
    assert cont[-2] == {"role": "assistant", "content": "Arre, masala chai is the best. "}
    assert cont[-1]["content"] == CONTINUE_NOTE


def test_short_continuation_is_still_deduplicated():
    groq = Fake("groq", pieces=["See you ", "tomorrow", "never sent"], fail=LLMError("dropped"), fail_after=2)
    r = LLMRouter([groq, Fake("ollama", pieces=["tomorrow!"])])  # under 24 characters, no sentence end needed
    assert run(r) == "See you tomorrow!"


def test_ollama_continues_the_cut_off_reply_as_the_same_turn():
    groq = Fake("groq", pieces=["I like it with lots of ", "never"], fail=LLMError("cut"), fail_after=1)
    ollama = Fake("ollama", pieces=[" sugar and ", "cinnamon."])
    ollama.continues_prefill = True
    r = LLMRouter([groq, ollama])
    assert run(r) == "I like it with lots of sugar and cinnamon."  # no double space
    assert ollama.requests[0][-1] == {"role": "assistant", "content": "I like it with lots of "}  # prefill, no note


def test_no_first_token_in_time_fails_over():
    r = LLMRouter([Fake("groq", hang=True), Fake("cerebras", pieces=["Fast."])], first_token_s=0.05)
    t = time.monotonic()
    assert run(r) == "Fast." and time.monotonic() - t < 2


def test_last_option_is_never_timed_out():
    r = LLMRouter([Fake("groq", fail=LLMError("down")), Fake("ollama", pieces=["Loaded."])], first_token_s=0.0001)
    assert run(r) == "Loaded."


def test_everyone_failing_raises_llm_error_and_resting_providers_are_tried_anyway():
    clock = Clock()
    a, b = Fake("groq", fail=LLMError("a down")), Fake("ollama", fail=LLMError("b down"))
    r = LLMRouter([a, b], clock=clock)
    with pytest.raises(LLMError, match="every LLM provider failed"):
        run(r)
    b.fail = None
    clock.t += 1  # both still benched: tried anyway, the one recovering first in front
    assert run(r) == "Hello there."


def test_cooldowns():
    assert cooldown(LLMError("x", status=429, retry_after=12), 1) == (12, "Rate limited (429), retry in 12 s")
    assert cooldown(LLMError("x", status=429), 1)[0] == 60
    assert cooldown(LLMError("x", status=401), 1)[0] == 600
    assert [cooldown(LLMError("x"), n)[0] for n in (1, 2, 3, 10)] == [20, 40, 80, 300]


def test_overlap():
    assert overlap("I love chai. Make it", "Make it strong") == len("Make it")
    assert overlap("I love chai.", "Then we go") == 0
    assert overlap("Hello", "lo there", min_len=4) == 0  # too short to be sure it's a repeat


def test_prime_only_the_provider_answering_and_statuses():
    groq, ollama = Fake("groq"), Fake("ollama")
    r = LLMRouter([ollama, groq])
    asyncio.run(r.prime("sys", []))
    assert ollama.primed == 1 and groq.primed == 0
    st = r.statuses()
    assert [(s["provider"], s["status"]) for s in st] == [("ollama", "active"), ("groq", "ok")]


def test_http_errors_carry_status_and_retry_after():
    from hikari_core.engines.llm import _http_error

    r = httpx.Response(429, headers={"retry-after": "7"})
    e = _http_error("groq", r, b'{"error":"slow down"}')
    assert e.status == 429 and e.retry_after == 7 and "slow down" in str(e)
    assert "test-secret" not in str(_http_error("custom", r, b"bad key test-secret", "test-secret"))


def test_openai_adapter_reports_a_cut_off_stream():
    import json

    from hikari_core.engines.llm import OpenAICompatLLM

    async def go(finish: bool):
        async def handle(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")
            choice = {"delta": {"content": "Hi"}, **({"finish_reason": "stop"} if finish else {})}
            writer.write(f"data: {json.dumps({'choices': [choice]})}\n\n".encode())
            await writer.drain()
            writer.transport.abort()  # no [DONE]

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        llm = OpenAICompatLLM("stub", f"http://127.0.0.1:{port}/v1", "m", None, 0.5, 50)
        try:
            return "".join([d async for d in llm.stream([{"role": "user", "content": "hi"}])])
        finally:
            server.close()

    with pytest.raises(LLMError, match="ended early"):
        asyncio.run(go(finish=False))
    assert asyncio.run(go(finish=True)) == "Hi"  # a finish reason without [DONE] is a complete reply


def test_fallback_config():
    def fb(provider, value):
        return Config(llm_provider=provider, llm_fallback=value).llm_fallbacks

    assert fb("ollama", "auto") == []  # local stays local
    assert fb("groq", "auto") == ["ollama"]
    assert fb("groq", "none") == []
    assert fb("ollama", "groq, cerebras,groq,ollama") == ["groq", "cerebras"]
    with pytest.raises(SystemExit):
        fb("ollama", "nope")


def test_make_llm_builds_the_chain(monkeypatch):
    from hikari_core.engines.llm import OllamaLLM, make_llm

    monkeypatch.setenv("HIKARI_KEY_GROQ", "gsk_test")
    monkeypatch.delenv("HIKARI_KEY_CEREBRAS", raising=False)
    assert isinstance(make_llm(Config()), OllamaLLM)  # no fallback: no router
    r = make_llm(Config(llm_provider="groq", llm_fallback="cerebras,ollama"))
    assert isinstance(r, LLMRouter) and [s.llm.name for s in r.chain] == ["groq", "ollama"]  # cerebras: no key


# ---------- hub ----------


def env(type_, payload, **kw):
    return {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload, **kw}


def test_hub_reports_statuses_on_hello_and_on_failover(assert_valid):
    groq = Fake("groq", fail=LLMError("groq 500: oops", status=500))
    router = LLMRouter([groq, Fake("ollama", pieces=["Still ", "here."])])
    app = create_app(
        Config(engines="mock", memory=False), engines=Engines(stt=MockSTT(), llm=router, tts=MockTTS()), warmup=False
    )
    frames = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        hello_statuses = [ws.receive_json(), ws.receive_json()]
        ws.send_json(env("text.in", {"text": "are you there?"}))
        while True:
            f = ws.receive_json()
            frames.append(f)
            if f["type"] == "tts.end":
                break
    assert [(f["payload"]["provider"], f["payload"]["status"]) for f in hello_statuses] == [
        ("groq", "active"),
        ("ollama", "ok"),
    ]
    statuses = {f["payload"]["provider"]: f["payload"]["status"] for f in frames if f["type"] == "provider.status"}
    assert statuses == {"groq": "benched", "ollama": "failover"}
    tokens = [f["payload"] for f in frames if f["type"] == "llm.token"]
    assert {t["provider"] for t in tokens} == {"ollama"} and "".join(t["delta"] for t in tokens) == "Still here."
    assert frames[-1]["payload"]["reason"] == "complete"
    assert_valid(hello_statuses + frames)


def test_ollama_falls_back_to_an_installed_model():
    """A local model picked in Settings but never pulled would fail every reply: the core uses an installed one."""
    from hikari_core.engines.llm import OllamaLLM

    def tags(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "nomic-embed-text:latest"}, {"name": "qwen3.5:4b"}]})

    async def check(model: str) -> str:
        llm = OllamaLLM("http://ollama.test", model, 0.7, 200, 4096)
        async with httpx.AsyncClient(transport=httpx.MockTransport(tags)) as client:
            await llm._use_installed(client)
        return llm.model

    assert asyncio.run(check("qwen3.5:9b-q4_K_M")) == "qwen3.5:4b"
    assert asyncio.run(check("qwen3.5:4b")) == "qwen3.5:4b"
    assert asyncio.run(check("nomic-embed-text")) == "nomic-embed-text"  # ":latest" counts as installed


def test_settings_providers_all_have_presets():
    """Every cloud provider the app's Settings offers maps to a core preset (the supervisor passes its id)."""
    from hikari_core.config import PROVIDERS

    for name in ("groq", "cerebras", "openrouter", "openai", "gemini", "anthropic", "deepseek", "mistral"):
        assert PROVIDERS[name]["api"] == "openai" and PROVIDERS[name]["base_url"].startswith("https://")


async def test_normal_stream_does_not_hold_or_deduplicate_the_second_token():
    router = LLMRouter([Fake("groq", pieces=["very ", "very ", "nice"])])
    assert [delta async for delta in router.stream([])] == ["very ", "very ", "nice"]


def test_empty_success_fails_over():
    router = LLMRouter([Fake("groq", pieces=[]), Fake("ollama")])
    assert run(router) == "Hello there."
