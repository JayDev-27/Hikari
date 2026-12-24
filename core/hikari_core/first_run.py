"""First run on a fresh Mac: fetch what the bundled app doesn't ship (DECISIONS 2026-12-10, M8 sidecar).

Hikari.app never contains model weights. On first start the core downloads them itself:

- Speech (Hima-ASR, Kokoro and its voices, Silero VAD + Smart Turn): the engines' own warmup already falls back to
  the Hugging Face Hub when the cache is empty; this module only says so in the log and reports progress.
- The local LLM: when Ollama is the main provider and its model isn't pulled yet, `POST /api/pull` (~3.4 GB for
  qwen3.5:4b). When Ollama isn't installed or not running, nothing can be pulled: the status (and the error a turn
  shows) say how to fix it — install Ollama, or add a cloud key in Settings.

`STATUS` is what `GET /health` reports as `setup`, polled by the app's onboarding ("Her brain" step).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("hikari.setup")

OLLAMA_URL = "https://ollama.com/download"
# Where the Ollama installers put it (a GUI app's PATH has none of these).
OLLAMA_PLACES = ("/Applications/Ollama.app", "/usr/local/bin/ollama", "/opt/homebrew/bin/ollama")

# speech: "checking" | "downloading" | "ready" | "failed"
# ollama.state: "unused" (cloud LLM, no local fallback) | "checking" | "not_installed" | "not_running" | "pulling"
#               | "ready" | "failed"
STATUS: dict[str, Any] = {"speech": "checking", "ollama": {"state": "checking"}}


def ollama_installed() -> bool:
    return any(Path(p).exists() for p in OLLAMA_PLACES)


def ollama_hint(state: str, model: str) -> str:
    """One sentence on what to do, for the log and the error a failed turn shows."""
    if state == "not_installed":
        return (
            f"Ollama isn't installed: get it from {OLLAMA_URL} (Hikari then downloads {model} by herself), "
            "or add a cloud provider key in Settings → Providers"
        )
    if state == "not_running":
        return "Ollama is installed but not running: open the Ollama app, or add a cloud provider key in Settings"
    if state == "pulling":
        pct = STATUS["ollama"].get("percent")
        done = f", {pct}%" if pct is not None else ""
        return f"Hikari is still downloading her brain ({model}{done}): try again in a few minutes"
    return f"Ollama doesn't have {model}: run `ollama pull {model}`"


def speech_missing(repos: list[tuple[str, str | None, str]]) -> list[str]:
    """Which (repo, revision, file) aren't in the Hugging Face cache yet (no network)."""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return []
    missing = []
    for repo, revision, name in repos:
        hit = try_to_load_from_cache(repo, name, revision=revision)
        if not isinstance(hit, str):
            missing.append(repo)
    return missing


def speech_models(cfg) -> list[tuple[str, str | None, str]]:
    """One telltale file per speech model this configuration loads at warmup."""
    out: list[tuple[str, str | None, str]] = []
    if cfg.engines != "auto":
        return out
    try:
        from .engines import stt_hima

        if cfg.stt_provider == "local" and cfg.stt == "hima" and not cfg.stt_model:
            out.append((stt_hima.DEFAULT_REPO, stt_hima.DEFAULT_REVISION, "model.safetensors"))
    except (ImportError, AttributeError):
        pass
    if cfg.tts_provider == "local":
        out.append(("hexgrad/Kokoro-82M", None, "kokoro-v1_0.pth"))
    return out


async def note_speech(cfg) -> None:
    """Log (and report) whether warmup is about to download the speech models."""
    missing = await asyncio.to_thread(speech_missing, speech_models(cfg))
    if missing:
        STATUS["speech"] = "downloading"
        log.info("first run: downloading speech models (%s, ~0.8 GB) into the Hugging Face cache", ", ".join(missing))


def speech_done(ok: bool) -> None:
    STATUS["speech"] = "ready" if ok else "failed"


async def ensure_ollama(base_url: str, model: str, pull: bool = True, client: httpx.AsyncClient | None = None) -> str:
    """Make sure Ollama runs and has `model`, pulling it if needed. Returns (and records) the final state."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=3.0))
    st = STATUS["ollama"] = {"state": "checking", "model": model}
    try:
        try:
            r = await client.get(f"{base_url}/api/tags")
            names = [m.get("name", "") for m in r.json().get("models", [])]
        except (httpx.HTTPError, ValueError):
            st["state"] = "not_installed" if not ollama_installed() else "not_running"
            log.warning("%s", ollama_hint(st["state"], model))
            return st["state"]
        if model in names or f"{model}:latest" in names:
            st["state"] = "ready"
            return "ready"
        if not pull:
            st["state"] = "failed"
            return "failed"
        st.update(state="pulling", percent=0)
        log.info("first run: ollama pull %s (Hikari's local brain, a few GB)", model)
        last_log = 0.0
        async with client.stream(
            "POST",
            f"{base_url}/api/pull",
            json={"model": model, "stream": True},
            timeout=httpx.Timeout(None, connect=3.0),
        ) as resp:
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                msg = json.loads(line)
                if msg.get("error"):
                    raise RuntimeError(msg["error"])
                total, done = msg.get("total"), msg.get("completed")
                if total and done is not None:
                    st["percent"] = int(100 * done / total)
                    if time.monotonic() - last_log > 15:
                        last_log = time.monotonic()
                        log.info("ollama pull %s: %s %d%%", model, msg.get("status", ""), st["percent"])
                if msg.get("status") == "success":
                    st.update(state="ready", percent=100)
                    log.info("ollama pull %s: done", model)
                    return "ready"
        raise RuntimeError("the pull ended without success")
    except (httpx.HTTPError, RuntimeError, ValueError) as e:
        st.update(state="failed", error=str(e)[:200])
        log.warning("ollama pull %s failed: %s (run `ollama pull %s`)", model, e, model)
        return "failed"
    finally:
        if own:
            await client.aclose()


async def ensure_llm(cfg) -> None:
    """Pull the local model when Ollama is the main provider (not merely the fallback behind a cloud one)."""
    from .config import PROVIDERS

    if cfg.engines == "mock":
        STATUS["ollama"] = {"state": "unused"}
        return
    llm = cfg.llm
    if llm["api"] == "ollama":
        await ensure_ollama(str(llm["base_url"]).rstrip("/"), str(llm["model"]))
    elif "ollama" in cfg.llm_fallbacks:
        # Behind a cloud provider: report, but don't download gigabytes for a fallback nobody asked for.
        await ensure_ollama(PROVIDERS["ollama"]["base_url"], PROVIDERS["ollama"]["model"], pull=False)
    else:
        STATUS["ollama"] = {"state": "unused"}
