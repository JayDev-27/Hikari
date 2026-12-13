"""First-run setup on a fresh Mac (first_run.py): Ollama states, the model pull, and /health reporting."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest

from hikari_core import first_run


def client_for(tags: list[str] | None, pull_lines: list[dict] | None = None) -> httpx.AsyncClient:
    """A fake Ollama: tags=None means nothing listens on the port."""
    pulls = []

    def handle(req: httpx.Request) -> httpx.Response:
        if tags is None:
            raise httpx.ConnectError("refused", request=req)
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": n} for n in tags]})
        if req.url.path == "/api/pull":
            pulls.append(json.loads(req.content))
            body = "\n".join(json.dumps(x) for x in pull_lines or []) + "\n"
            return httpx.Response(200, content=body.encode())
        return httpx.Response(404)

    c = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    c.pulls = pulls  # type: ignore[attr-defined]
    return c


def ensure(client, pull=True, model="qwen3.5:4b"):
    return asyncio.run(first_run.ensure_ollama("http://ollama", model, pull=pull, client=client))


def test_model_already_pulled_is_ready_without_pulling():
    c = client_for(["qwen3.5:4b", "nomic-embed-text:latest"])
    assert ensure(c) == "ready" and c.pulls == []
    assert first_run.STATUS["ollama"]["state"] == "ready"


def test_missing_model_is_pulled_with_progress():
    lines = [
        {"status": "pulling manifest"},
        {"status": "pulling abc", "total": 200, "completed": 100},
        {"status": "verifying sha256 digest"},
        {"status": "success"},
    ]
    c = client_for(["llama3.2:1b"], lines)
    assert ensure(c) == "ready"
    assert c.pulls == [{"model": "qwen3.5:4b", "stream": True}]
    assert first_run.STATUS["ollama"] == {"state": "ready", "model": "qwen3.5:4b", "percent": 100}


def test_pull_error_is_reported_not_raised():
    c = client_for([], [{"error": "pull model manifest: file does not exist"}])
    assert ensure(c) == "failed"
    assert "does not exist" in first_run.STATUS["ollama"]["error"]


def test_fallback_only_never_pulls():
    c = client_for([])
    assert ensure(c, pull=False) == "failed" and c.pulls == []


def test_ollama_not_installed_vs_not_running(monkeypatch, tmp_path):
    monkeypatch.setattr(first_run, "OLLAMA_PLACES", (str(tmp_path / "nope"),))
    assert ensure(client_for(None)) == "not_installed"
    assert "ollama.com" in first_run.ollama_hint("not_installed", "qwen3.5:4b")
    monkeypatch.setattr(first_run, "OLLAMA_PLACES", (str(tmp_path),))
    assert ensure(client_for(None)) == "not_running"
    assert "open the Ollama app" in first_run.ollama_hint("not_running", "qwen3.5:4b")


def test_pulling_hint_shows_progress():
    first_run.STATUS["ollama"] = {"state": "pulling", "percent": 42}
    assert "42%" in first_run.ollama_hint("pulling", "qwen3.5:4b")


def test_speech_missing_checks_the_cache_only(monkeypatch, tmp_path):
    c = pytest.importorskip("huggingface_hub.constants")  # speech extra

    monkeypatch.setattr(c, "HF_HUB_CACHE", str(tmp_path))
    assert first_run.speech_missing([("hexgrad/Kokoro-82M", None, "kokoro-v1_0.pth")]) == ["hexgrad/Kokoro-82M"]


def test_long_espeak_data_path_gets_a_short_copy(tmp_path):
    from hikari_core.engines.espeak_path import LIMIT, short_path

    data = tmp_path / ("x" * LIMIT) / "espeak-ng-data"
    data.mkdir(parents=True)
    (data / "phontab").write_text("p")
    cache = tmp_path / "c"
    short = tmp_path / "short"
    short.mkdir()
    assert short_path(str(short), cache) == str(short)  # short paths are used as they are
    copy = short_path(str(data), cache)
    assert copy.startswith(str(cache)) and not os.path.islink(copy)  # espeak resolves symlinks
    assert (Path(copy) / "phontab").read_text() == "p"
    assert short_path(str(data), cache) == copy  # copied once
    assert len(list(cache.iterdir())) == 1
