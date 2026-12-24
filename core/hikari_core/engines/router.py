"""LLM router: an ordered chain of providers with failover, so a dying provider never breaks a reply.

- **Before the first token** (connection refused, HTTP error, no token within `first_token_s`): the next provider
  answers the same request. The user only hears a slightly later start.
- **Mid-reply** (the stream breaks after some text was already sent to captions and TTS): the next provider is asked
  to continue from the text so far (research 04 §2.4, instruction strategy), and anything it repeats is cut off by
  matching the overlap, so she finishes the sentence instead of starting over.
- **Benching:** a provider that failed rests for a while (rate limit: its Retry-After or 60 s; bad key: 10 min;
  anything else: 20 s, doubling up to 5 min) and is skipped meanwhile. When every provider is resting, they are tried
  anyway, the one that recovers first in front: answering late beats not answering.

Each change is reported as `provider.status` (capability `llm`) through `on_status`, which the Settings window shows
as badges: the provider answering is `active` (or `failover` when it stands in for an earlier one), a resting one is
`benched` with the reason, a healthy one standing by is `ok`.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import httpx

from .llm import LLMError

log = logging.getLogger("hikari.router")

RATE_LIMIT_S = 60.0
AUTH_S = 600.0
BASE_S = 20.0
MAX_S = 300.0
TAIL_CHARS = 300  # how much of the cut-off reply the next provider sees

CONTINUE_NOTE = (
    "(Your reply above was cut off mid-way. Continue it exactly from where it stops, in the same language and "
    "style. Do not repeat anything, do not mention the interruption.)"
)


@dataclass
class _State:
    llm: object
    benched_until: float = 0.0
    failures: int = 0
    reason: str = ""
    latency_ms: float | None = None


def cooldown(e: Exception, failures: int) -> tuple[float, str]:
    """How long to bench a provider after this error, and a short reason for the Settings badge."""
    status = getattr(e, "status", None)
    if status == 429:
        wait = getattr(e, "retry_after", None) or RATE_LIMIT_S
        return wait, f"Rate limited (429), retry in {wait:.0f} s"
    if status in (401, 403):
        return AUTH_S, f"Key rejected ({status}), check it in Settings"
    wait = min(BASE_S * 2 ** max(failures - 1, 0), MAX_S)
    text = str(e) or type(e).__name__
    return wait, f"{text[:120]}, retry in {wait:.0f} s"


def overlap(said: str, more: str, min_len: int = 4) -> int:
    """Length of the longest end of `said` that `more` starts with (case- and space-insensitive enough for
    LLM repeats), so a continuation that restates the last words can be trimmed."""
    tail = said[-TAIL_CHARS:]
    for n in range(min(len(tail), len(more)), min_len - 1, -1):
        if tail[-n:].lower() == more[:n].lower():
            return n
    return 0


class LLMRouter:
    """Looks like one LLM (`stream`, `prime`, `warmup`, `name`, `model`) to the rest of the core."""

    def __init__(
        self,
        chain: list,
        first_token_s: float = 8.0,
        on_status: Callable[[dict], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not chain:
            raise ValueError("the router needs at least one provider")
        self.chain = [_State(llm) for llm in chain]
        self.first_token_s = first_token_s
        self.on_status = on_status
        self.clock = clock
        self.current = self.chain[0]

    # The pipeline tags llm.token with the provider answering right now.
    @property
    def name(self) -> str:
        return self.current.llm.name

    @property
    def model(self) -> str:
        return getattr(self.current.llm, "model", "")

    @property
    def primary(self):
        return self.chain[0].llm

    def statuses(self) -> list[dict]:
        """The status of every provider in the chain, for a client that just connected."""
        return [self._status(s) for s in self.chain]

    def _status(self, s: _State) -> dict:
        now = self.clock()
        if s.benched_until > now:
            status = "benched"
        elif s is self.current:
            status = "active" if s is self.chain[0] else "failover"
        else:
            status = "ok"
        out = {"capability": "llm", "provider": s.llm.name, "status": status}
        if model := getattr(s.llm, "model", None):
            out["model"] = model
        if status == "benched" and s.reason:
            out["reason"] = s.reason
        elif status == "failover":
            out["reason"] = f"Standing in for {self.chain[0].llm.name}"
        if s.latency_ms is not None:
            out["latencyMs"] = round(s.latency_ms, 1)
        return out

    def _report(self, *states: _State) -> None:
        if self.on_status is None:
            return
        for s in states:
            try:
                self.on_status(self._status(s))
            except Exception:  # noqa: BLE001 - a status report must never break a reply
                log.exception("provider status report failed")

    def _order(self) -> list[_State]:
        now = self.clock()
        ready = [s for s in self.chain if s.benched_until <= now]
        resting = sorted((s for s in self.chain if s.benched_until > now), key=lambda s: s.benched_until)
        return ready + resting

    def _bench(self, s: _State, e: Exception) -> None:
        s.failures += 1
        wait, s.reason = cooldown(e, s.failures)
        s.benched_until = self.clock() + wait
        log.warning("llm %s failed (%s); benched for %.0f s", s.llm.name, e, wait)

    async def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        said = ""  # text already handed out in this reply (captions and TTS have it)
        errors: list[str] = []
        for s in self._order():
            request = messages
            if said and getattr(s.llm, "continues_prefill", False):
                # The chat template continues a trailing assistant message as the same turn: a seamless finish.
                request = [*messages, {"role": "assistant", "content": said}]
            elif said:
                request = [
                    *messages,
                    {"role": "assistant", "content": said},
                    {"role": "user", "content": CONTINUE_NOTE},
                ]
            previous, self.current = self.current, s
            was_benched = s.benched_until > 0
            # No point giving up on the last option; a local model may need a while to load into memory.
            limit = None if len(errors) == len(self.chain) - 1 else self.first_token_s
            if limit and getattr(s.llm, "name", "") == "ollama":
                limit *= 4
            started = self.clock()
            got_any = False
            # Only a new provider can repeat a previous provider's tail. Holding token two on a
            # healthy stream delayed the first spoken phrase and even dropped intentional repeats.
            pending = "" if said else None
            it = s.llm.stream(request).__aiter__()
            try:
                while True:
                    try:
                        if got_any or limit is None:
                            delta = await it.__anext__()
                        else:
                            delta = await asyncio.wait_for(it.__anext__(), limit)
                    except StopAsyncIteration:
                        break
                    except TimeoutError as e:
                        raise LLMError(f"no reply within {limit:.0f} s") from e
                    if not delta:
                        continue
                    if not got_any:
                        got_any = True
                        s.latency_ms = (self.clock() - started) * 1000
                        if was_benched or previous is not s:
                            s.benched_until, s.reason = 0.0, ""
                        # Settings can open after hello. Publish fresh first-token latency on each reply.
                        self._report(s, *([previous] if previous is not s and not previous.benched_until else []))
                    if pending is not None:
                        pending += delta
                        if len(pending) < 24 and not re.search(r"[.!?।\n]", pending):
                            continue
                        delta, pending = _join(said, pending[overlap(said, pending) :]), None
                        if not delta:
                            continue
                    said += delta
                    yield delta
                if not got_any:
                    raise LLMError(f"{s.llm.name} returned no text")
                if said and pending:  # a short continuation that never reached 24 characters
                    rest = _join(said, pending[overlap(said, pending) :])
                    said += rest
                    if rest:
                        yield rest
                s.failures = 0
                return
            except (LLMError, httpx.HTTPError, OSError, ValueError) as e:
                # Transport errors that slip past an adapter (read timeout, dropped connection) and a garbled stream
                # (bad JSON) count as failures too.
                await _close(it)
                self._bench(s, e)
                errors.append(f"{s.llm.name}: {s.reason}")
                self._report(s)
                if said:
                    log.info(
                        "llm %s broke mid-reply after %d chars; asking the next provider to continue",
                        s.llm.name,
                        len(said),
                    )
        raise LLMError("every LLM provider failed: " + "; ".join(errors))

    async def prime(self, system: str, history: list[dict[str, str]] | None = None) -> None:
        """Prime the prompt cache of the provider answering now, if it has one (local Ollama). A fallback isn't
        primed or loaded until it's needed: on an 8 GB Mac a local model held in reserve costs ~3 GB."""
        if (prime := getattr(self.current.llm, "prime", None)) is not None:
            await prime(system, history)

    async def aclose(self) -> None:
        for state in self.chain:
            await _close(state.llm)

    async def warmup(self) -> None:
        if (warm := getattr(self.chain[0].llm, "warmup", None)) is not None:
            await warm()
        self._report(*self.chain)


def _join(said: str, more: str) -> str:
    """The continuation without a second space where the cut-off text already ended with one."""
    return more.lstrip() if said[-1:].isspace() else more


async def _close(it) -> None:
    aclose = getattr(it, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except Exception:  # noqa: BLE001
            pass
