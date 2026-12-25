"""Streaming chat adapters on plain httpx (RESEARCH: own thin adapters, no LiteLLM).

- `ollama`: native /api/chat (NDJSON), with thinking turned off so replies start at once.
- `openai`: any OpenAI-compatible /chat/completions (SSE): Groq, Cerebras, OpenRouter, OpenAI, LM Studio…
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator

import httpx

log = logging.getLogger("hikari.llm")


class LLMError(RuntimeError):
    """A provider failed. `status` is the HTTP status when there was one, `retry_after` its Retry-After in seconds
    (the router benches by them)."""

    def __init__(self, message: str, status: int | None = None, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _http_error(name: str, r: httpx.Response, body: bytes, key: str | None = None) -> LLMError:
    try:
        retry = float(r.headers.get("retry-after", ""))
    except ValueError:
        retry = None
    detail = body.decode(errors="replace")
    if key:
        detail = detail.replace(key, "[redacted]")
    detail = detail[:300]
    return LLMError(f"{name} {r.status_code}: {detail}", status=r.status_code, retry_after=retry)


async def _finish_response(lines: AsyncIterator[str]) -> None:
    # HTTPX can reuse the socket only after reading the HTTP message boundary, which follows
    # the provider's final JSON or [DONE] marker. Never wait on a lingering SSE stream.
    try:
        async with asyncio.timeout(0.05):
            async for line in lines:
                if line.strip():
                    break
    except (TimeoutError, httpx.HTTPError):
        pass  # The provider already finished the reply.


class _PooledLLM:
    """Reuse TCP/TLS sessions across turns, including memory extraction and cache priming."""

    _client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(60.0, connect=3.0 if self.name == "ollama" else 5.0),
                limits=httpx.Limits(max_keepalive_connections=2, keepalive_expiry=45),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None


class OllamaLLM(_PooledLLM):
    def __init__(self, base_url: str, model: str, temperature: float, max_tokens: int, num_ctx: int = 8192) -> None:
        self.name = "ollama"
        self.keep_alive = "30m"
        # A trailing assistant message is continued, not answered (the router finishes a cut-off reply this way).
        self.continues_prefill = True
        self.base_url = base_url.rstrip("/")
        self.model = model
        # Ollama's default context for some models is 64k+, which costs memory on an 8–16 GB Mac for nothing. The
        # hub trims history to fit num_ctx (prompt.fit_history), so Ollama never has to truncate the prompt silently.
        self.options = {"temperature": temperature, "num_predict": max_tokens, "num_ctx": num_ctx}

    async def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        body = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "think": False,
            "options": self.options,
            "keep_alive": self.keep_alive,
        }
        try:
            async with self.client.stream("POST", f"{self.base_url}/api/chat", json=body) as r:
                if r.status_code == 404:
                    from ..first_run import STATUS, ollama_hint

                    state = STATUS["ollama"].get("state")
                    raise LLMError(ollama_hint("pulling" if state == "pulling" else "missing", self.model))
                if r.status_code != 200:
                    raise _http_error("ollama", r, await r.aread())
                lines = r.aiter_lines()
                async for line in lines:
                    if not line.strip():
                        continue
                    msg = json.loads(line)
                    if msg.get("error"):
                        raise LLMError(f"ollama: {msg['error']}")
                    delta = (msg.get("message") or {}).get("content") or ""
                    if delta:
                        yield delta
                    if msg.get("done"):
                        ns = 1e6
                        log.debug(
                            "ollama: load %.0f ms, prompt %d tok in %.0f ms, %d tok at %.1f tok/s",
                            msg.get("load_duration", 0) / ns,
                            msg.get("prompt_eval_count", 0),
                            msg.get("prompt_eval_duration", 0) / ns,
                            msg.get("eval_count", 0),
                            msg.get("eval_count", 0) / max(msg.get("eval_duration", 1) / 1e9, 1e-9),
                        )
                        await _finish_response(lines)
                        return
            # Ollama always ends with a `done` line; without one the connection was cut mid-reply.
            raise LLMError("ollama: the reply stream ended early")
        except httpx.ConnectError as e:
            from ..first_run import ollama_hint, ollama_installed

            state = "not_running" if ollama_installed() else "not_installed"
            raise LLMError(f"{ollama_hint(state, self.model)} (can't reach {self.base_url})") from e

    async def warmup(self) -> None:
        """Load the model into memory so the first reply isn't slowed by a cold start."""
        try:
            await self._use_installed(self.client)
            await self.client.post(
                f"{self.base_url}/api/generate",
                json={"model": self.model, "prompt": "", "keep_alive": self.keep_alive},
                timeout=120,
            )
        except httpx.HTTPError as e:
            log.warning("ollama warmup failed: %s", e)

    async def _use_installed(self, client: httpx.AsyncClient) -> None:
        """A model picked in Settings that isn't pulled yet would fail every reply: use an installed one instead."""
        r = await client.get(f"{self.base_url}/api/tags")
        names = [m.get("name", "") for m in r.json().get("models", [])] if r.status_code == 200 else []
        if not names or self.model in names or f"{self.model}:latest" in names:
            return
        from ..config import PROVIDERS

        default = PROVIDERS["ollama"]["model"]
        pick = default if default in names else next((n for n in names if "embed" not in n), None)
        if pick:
            log.warning("ollama model %s isn't installed (ollama pull %s); using %s", self.model, self.model, pick)
            self.model = pick

    async def prime(self, system: str, history: list[dict[str, str]] | None = None) -> None:
        """Process the system prompt and history once (1 output token) so Ollama's prompt cache holds them before
        the next turn sends them again.

        Without this, the first reply after start-up or a character switch pays for the whole prompt (~1–3 s), and a
        history window jump (prompt.cache_window) costs up to ~8 s on an M2. The trailing "hi" is never cached usefully;
        it only gives the chat template a final user turn, so earlier messages render as they will in the real request.
        """
        body = {
            "model": self.model,
            "stream": False,
            "think": False,
            "keep_alive": self.keep_alive,
            "messages": [{"role": "system", "content": system}, *(history or []), {"role": "user", "content": "hi"}],
            "options": {**self.options, "num_predict": 1},
        }
        try:
            await self.client.post(f"{self.base_url}/api/chat", json=body, timeout=120)
        except httpx.HTTPError as e:
            log.debug("ollama prime failed: %s", e)


class OpenAICompatLLM(_PooledLLM):
    def __init__(
        self, name: str, base_url: str, model: str, key: str | None, temperature: float, max_tokens: int
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.key = key
        self.temperature = temperature
        self.max_tokens = max_tokens

    async def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        body = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        try:
            async with self.client.stream("POST", f"{self.base_url}/chat/completions", json=body, headers=headers) as r:
                if r.status_code != 200:
                    raise _http_error(self.name, r, await r.aread(), self.key)
                finished = False
                lines = r.aiter_lines()
                async for line in lines:
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        await _finish_response(lines)
                        return
                    chunk = json.loads(data)
                    if chunk.get("error"):
                        raise LLMError(f"{self.name}: stream returned an error")
                    for choice in chunk.get("choices") or []:
                        delta = (choice.get("delta") or {}).get("content") or ""
                        if delta:
                            yield delta
                        finished = finished or bool(choice.get("finish_reason"))
                # A stream cut off without `[DONE]` or a finish reason would otherwise look like a short reply:
                # she'd stop mid-sentence instead of the router letting another provider finish it.
                if not finished:
                    raise LLMError(f"{self.name}: the reply stream ended early")
        except httpx.ConnectError as e:
            raise LLMError(f"can't reach {self.name} at {self.base_url} ({e})") from e

    async def warmup(self) -> None:
        return None


def make_llm(cfg):
    """The main provider, wrapped in the failover router when fallbacks are configured."""
    from ..config import PROVIDERS
    from .router import LLMRouter

    main = _make_one(cfg)
    chain = [main]
    for name in cfg.llm_fallbacks:
        preset = PROVIDERS[name]
        key = os.environ.get(f"HIKARI_KEY_{name.upper()}")
        if preset["api"] == "ollama":
            chain.append(
                OllamaLLM(preset["base_url"], preset["model"], cfg.llm_temperature, cfg.llm_max_tokens, cfg.llm_num_ctx)
            )
        elif not key:
            log.warning("fallback %s skipped: no API key (set HIKARI_KEY_%s)", name, name.upper())
        else:
            chain.append(
                OpenAICompatLLM(name, preset["base_url"], preset["model"], key, cfg.llm_temperature, cfg.llm_max_tokens)
            )
    if len(chain) == 1:
        return main
    log.info("LLM chain: %s", " → ".join(f"{x.name} ({x.model})" for x in chain))
    return LLMRouter(chain, first_token_s=cfg.llm_first_token_s)


def _make_one(cfg) -> OllamaLLM | OpenAICompatLLM:
    s = cfg.llm
    if not s["base_url"] or not s["model"]:
        raise SystemExit(f"LLM provider {cfg.llm_provider!r} needs --llm-base-url and --llm-model")
    if s["api"] == "ollama":
        return OllamaLLM(s["base_url"], s["model"], cfg.llm_temperature, cfg.llm_max_tokens, cfg.llm_num_ctx)
    if (
        cfg.llm_provider != "openai-compatible"
        and not s["key"]
        and "127.0.0.1" not in s["base_url"]
        and "localhost" not in s["base_url"]
    ):
        log.warning("no API key for %s (set HIKARI_KEY_%s)", cfg.llm_provider, cfg.llm_provider.upper())
    return OpenAICompatLLM(
        cfg.llm_provider, s["base_url"], s["model"], s["key"], cfg.llm_temperature, cfg.llm_max_tokens
    )
