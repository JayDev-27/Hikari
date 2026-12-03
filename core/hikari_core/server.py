"""FastAPI WebSocket server: ws://127.0.0.1:<port>/ws, protocol in packages/protocol.

One core serves one user: there is one active character, one conversation history per character,
and at most one running turn. Replies go to every `ui` client plus whoever started the turn, so the
protocol console can make the running app speak (same as the dev fake core).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from starlette.websockets import WebSocketState

from .audio import decode_pcm
from .config import Config
from .engines import Engines, build
from .pipeline import Turn, TurnResult, heard_text
from .prompt import system_prompt
from .protocol import PAYLOADS, PROTOCOL_VERSION

log = logging.getLogger("hikari.core")

MAX_UTTERANCE_S = 60  # push-to-talk audio kept per utterance
MIN_UTTERANCE_S = 0.1


def envelope(type_: str, payload: dict, turn_id: str | None = None, reply_to: str | None = None) -> dict:
    env = {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload}
    if turn_id:
        env["turnId"] = turn_id
    if reply_to:
        env["replyTo"] = reply_to
    return env


def major(version: str) -> str:
    return str(version).split(".")[0]


@dataclass
class Client:
    ws: WebSocket
    role: str = "?"
    audio: list[np.ndarray] = field(default_factory=list)
    audio_rate: int = 16000
    warned_open_mic: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, env: dict) -> None:
        async with self.lock:
            with contextlib.suppress(Exception):  # a client that went away mid-send is cleaned up on disconnect
                await self.ws.send_text(json.dumps(env, ensure_ascii=False))


@dataclass
class Character:
    id: str = "hikari"
    display_name: str = "Hikari"
    persona: str = ""
    default_language: str | None = None


class Hub:
    def __init__(self, cfg: Config, engines: Engines) -> None:
        self.cfg = cfg
        self.engines = engines
        self.clients: dict[WebSocket, Client] = {}
        self.character = Character()
        self.history: dict[str, list[dict[str, str]]] = {}
        self.turn_no = 0
        self.turn: Turn | None = None
        self.turn_task: asyncio.Task[TurnResult] | None = None
        self.turn_requester: Client | None = None
        self.turn_char_id = self.character.id
        # The last turn that finished generating, with its assistant history entry. Its audio can still be playing
        # in the app, so a later barge_in trims that entry to what was heard. Cleared when the next turn starts.
        self.last_reply: tuple[str, Turn, dict | None] | None = None
        self.turn_lock = asyncio.Lock()
        self._prime_task: asyncio.Task | None = None

    # ---------- sending ----------

    async def send(self, client: Client, type_: str, payload: dict, **kw) -> None:
        self._check(type_, payload)
        await client.send(envelope(type_, payload, **kw))

    async def broadcast(self, type_: str, payload: dict, requester: Client | None, turn_id: str | None) -> None:
        self._check(type_, payload)
        env = envelope(type_, payload, turn_id=turn_id)
        targets = [c for c in self.clients.values() if c.role == "ui" or c is requester]
        await asyncio.gather(*(c.send(env) for c in targets))

    @staticmethod
    def _check(type_: str, payload: dict) -> None:
        model = PAYLOADS.get(type_)
        if model is not None:
            model.model_validate(payload)  # a bug here should fail loudly in tests, not reach the app

    # ---------- receiving ----------

    async def handle(self, client: Client, raw: str) -> None:
        try:
            msg = json.loads(raw)
            type_ = msg["type"]
            payload = msg.get("payload") or {}
            model = PAYLOADS.get(type_)
            if model is None:
                raise ValueError(f"unknown message type {type_!r}")
            p = model.model_validate(payload)
        except (ValueError, KeyError, TypeError, ValidationError) as e:
            log.warning("bad message: %s", e)
            await self.send(client, "error", {"code": "bad_message", "message": str(e)[:500], "recoverable": True})
            return
        msg_id = msg.get("id")

        match type_:
            case "hello":
                await self.on_hello(client, p)
            case "character.select":
                # A reply still being generated belongs to the old persona: don't let it play on the new avatar.
                await self.cancel_turn(None, None, why="character switch")
                self.character = Character(p.id, p.displayName, p.persona,
                                           p.defaultLanguage.root if p.defaultLanguage else None)
                log.info("character: %s (%s), persona %d chars", p.displayName, p.id, len(p.persona))
                self.prime_llm()
            case "audio.in.chunk":
                await self.on_audio(client, p)
            case "turn.end":
                reason = p.reason
                if reason == "push_to_talk":
                    await self.end_utterance(client)
            case "text.in":
                await self.start_turn(client, "text", text=p.text)
            case "barge_in":
                if self.turn_task and not self.turn_task.done():
                    await self.cancel_turn(p.playedUntilSeq, p.playedMsInSeq, why="barge_in")
                else:
                    self._trim_finished_reply(p.playedUntilSeq, p.playedMsInSeq)
            case "memory.query":
                # Memory service lands in M5; an empty result keeps the Memories window usable.
                await self.send(client, "memory.results", {"items": [], "total": 0}, reply_to=msg_id)
            case "memory.upsert" | "memory.delete":
                code = f"{type_}_failed"  # memory.upsert_failed | memory.delete_failed (DECISIONS M5)
                await self.send(client, "error", {"code": code, "message": "memory isn't implemented in the core yet",
                                                  "recoverable": True}, reply_to=msg_id)
            case "voice_lab.event":
                await self.send(client, "error", {"code": "voice_lab.not_implemented",
                                                  "message": "Voice Lab isn't implemented in the core yet",
                                                  "recoverable": True}, reply_to=msg_id)
            case _:
                log.debug("ignoring %s", type_)

    async def on_hello(self, client: Client, p) -> None:
        client.role = p.role
        log.info("hello from %s (protocol %s)", p.role, p.protocolVersion)
        await self.send(client, "hello", {"role": "core", "protocolVersion": PROTOCOL_VERSION,
                                          "capabilities": ["stt", "llm", "tts", "tts.chunk.phonemes", "barge_in",
                                                           "avatar.cues"]})
        if major(p.protocolVersion) != major(PROTOCOL_VERSION):
            await self.send(client, "error", {"code": "protocol_mismatch", "recoverable": False,
                                              "message": f"core speaks {PROTOCOL_VERSION}, client {p.protocolVersion}"})
            await client.ws.close(code=1002)

    async def on_audio(self, client: Client, p) -> None:
        if not p.pushToTalk:
            if not client.warned_open_mic:
                client.warned_open_mic = True
                log.warning("always-listening audio ignored: VAD turn-taking arrives in M1 (use push-to-talk)")
            return
        if not client.audio and self.turn_task and not self.turn_task.done():
            # Pressing push-to-talk while she's thinking or talking interrupts her.
            await self.cancel_turn(None, None, why="push_to_talk")
        samples = decode_pcm(p.data, p.encoding)
        client.audio_rate = p.sampleRate
        client.audio.append(samples)
        total = sum(len(a) for a in client.audio)
        while total > MAX_UTTERANCE_S * client.audio_rate and len(client.audio) > 1:
            total -= len(client.audio.pop(0))

    async def end_utterance(self, client: Client) -> None:
        chunks, client.audio = client.audio, []
        samples = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        secs = len(samples) / client.audio_rate
        if secs < MIN_UTTERANCE_S:
            log.info("utterance too short (%.2f s), ignored", secs)
            return
        log.info("utterance: %.2f s", secs)
        await self.start_turn(client, "push_to_talk", samples=samples, rate=client.audio_rate)

    # ---------- turns ----------

    async def start_turn(self, requester: Client, reason: str, *, text: str | None = None,
                         samples: np.ndarray | None = None, rate: int = 16000) -> None:
        async with self.turn_lock:
            await self.cancel_turn(None, None, why="new turn")
            self.last_reply = None
            self.turn_no += 1
            turn_id = f"t{self.turn_no}-{uuid.uuid4().hex[:6]}"
            char = self.character
            history = self.history.setdefault(char.id, [])
            messages = [{"role": "system", "content": self._system_prompt()}, *history[-2 * self.cfg.history_turns:]]

            async def emit(type_: str, payload: dict) -> None:
                await self.broadcast(type_, payload, requester, turn_id)

            turn = Turn(self.engines, emit, turn_id, messages,
                        context_budget=self.cfg.llm_num_ctx - self.cfg.llm_max_tokens,
                        llm_ready=self._prime_task)
            coro = turn.run_text(text) if text is not None else turn.run_audio(samples, rate, reason)
            self.turn, self.turn_requester, self.turn_char_id = turn, requester, char.id
            self.turn_task = asyncio.create_task(coro)
            self.turn_task.add_done_callback(lambda t, tr=turn, cid=char.id: self._finished(tr, cid, t))

    def _system_prompt(self) -> str:
        c = self.character
        return system_prompt(c.persona, c.display_name, c.default_language)

    def prime_llm(self) -> None:
        """Warm the LLM's prompt cache with the current character's system prompt, in the background."""
        prime = getattr(self.engines.llm, "prime", None)
        if prime is None:
            return
        if self._prime_task and not self._prime_task.done():
            self._prime_task.cancel()
        self._prime_task = asyncio.create_task(prime(self._system_prompt()))
        # Priming is best-effort: a failure is logged here, never raised into the turn waiting on it.
        self._prime_task.add_done_callback(
            lambda t: t.cancelled() or t.exception() is None or log.debug("prime failed: %s", t.exception()))

    def _finished(self, turn: Turn, char_id: str, task: asyncio.Task) -> None:
        if task.cancelled():
            return  # history was written by cancel_turn with what she actually said
        r = turn.result
        if r.user is None:
            return
        entry = self._remember(char_id, r.user, " ".join(s.text for s in r.spoken))
        self.last_reply = (char_id, turn, entry)

    def _remember(self, char_id: str, user: str, assistant: str) -> dict | None:
        """Append a user/assistant exchange; returns the assistant entry (None if she said nothing)."""
        h = self.history.setdefault(char_id, [])
        h.append({"role": "user", "content": user})
        entry = {"role": "assistant", "content": assistant} if assistant else None
        if entry:
            h.append(entry)
        del h[: max(0, len(h) - 4 * self.cfg.history_turns)]
        return entry

    def _trim_finished_reply(self, played_until_seq: int | None, played_ms: float | None) -> None:
        """barge_in after generation finished but while the app was still playing: keep only what was heard."""
        if not self.last_reply or played_until_seq is None:
            return
        char_id, turn, entry = self.last_reply
        self.last_reply = None
        h = self.history.get(char_id, [])
        idx = next((i for i, m in enumerate(h) if m is entry), None)
        if entry is None or idx is None:
            return
        heard = heard_text(turn.result.spoken, played_until_seq, played_ms)
        if heard:
            entry["content"] = heard
        else:
            del h[idx]
        log.info("[%s] interrupted during playback; history trimmed to what was heard", turn.turn_id)

    async def cancel_turn(self, played_until_seq: int | None, played_ms: float | None, why: str) -> None:
        task, turn, requester = self.turn_task, self.turn, self.turn_requester
        if not task or task.done() or not turn:
            return
        log.info("[%s] interrupted (%s)", turn.turn_id, why)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        if turn.result.user is not None:
            self._remember(self.turn_char_id, turn.result.user,
                           heard_text(turn.result.spoken, played_until_seq, played_ms))
        await self.broadcast("tts.end", {"reason": "barge_in"}, requester, turn.turn_id)

    # ---------- lifecycle ----------

    async def warmup(self) -> None:
        """Load models in the background so the first turn is fast; connections work meanwhile."""
        t0 = time.monotonic()
        for eng in (self.engines.stt, self.engines.tts):
            fn = getattr(eng, "warmup", None)
            if fn:
                try:
                    await asyncio.to_thread(fn)
                except Exception as e:  # noqa: BLE001
                    log.warning("%s warmup failed: %s", eng.name, e)
        llm_warm = getattr(self.engines.llm, "warmup", None)
        if llm_warm:
            await llm_warm()
        self.prime_llm()
        if self._prime_task:
            await self._prime_task
        log.info("models ready in %.1f s", time.monotonic() - t0)


def create_app(cfg: Config, engines: Engines | None = None, warmup: bool = True) -> FastAPI:
    engines = engines or build(cfg)
    hub = Hub(cfg, engines)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log.info("engines: %s", engines.describe())
        task = asyncio.create_task(hub.warmup()) if warmup else None
        yield
        for t in (task, hub._prime_task):
            if t:
                t.cancel()
        await hub.cancel_turn(None, None, why="shutdown")

    app = FastAPI(title="Hikari core", version=PROTOCOL_VERSION, lifespan=lifespan)
    app.state.hub = hub

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True, "protocolVersion": PROTOCOL_VERSION, "engines": engines.describe()}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        client = Client(ws)
        hub.clients[ws] = client
        try:
            while ws.application_state == WebSocketState.CONNECTED:  # the core may close it (version mismatch)
                await hub.handle(client, await ws.receive_text())
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.pop(ws, None)
            log.info("%s disconnected", client.role)

    return app
