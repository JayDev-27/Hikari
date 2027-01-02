"""A protocol client of the core: one turn per WebSocket connection, one turn at a time.

The core runs at most one turn, and a new `text.in` interrupts the running one, so the bridge never sends two at
once (a FIFO lock): messages from both platforms queue up and are answered in order. A turn that someone else
interrupts (push-to-talk in the desktop app) still returns what she said before the interruption.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
import uuid
from dataclasses import dataclass, field

import numpy as np
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from ..audio import encode_pcm16
from ..protocol import PROTOCOL_VERSION

log = logging.getLogger("hikari.bridge")

DEFAULT_CORE_URL = "ws://127.0.0.1:8765/ws"
TURN_TIMEOUT_S = 180.0
MEMORY_TIMEOUT_S = 15.0  # the core answers memory requests inline (SQLite takes milliseconds)
AUDIO_CHUNK_S = 1.0  # voice notes are streamed to the core as push-to-talk audio in 1 s pieces
STT_RATE = 16000


class CoreError(Exception):
    """The core isn't reachable, rejected the message, or the turn failed before she said anything."""


@dataclass
class Reply:
    text: str = ""  # what she said (the sentences she spoke: the same text the core keeps in its history)
    heard: str | None = None  # the transcript of a voice note (stt.final)
    pcm: list[bytes] = field(default_factory=list)  # her voice, pcm_s16le mono, one entry per tts.chunk
    sample_rate: int = 24000
    reason: str = "complete"  # complete | barge_in (interrupted) | cancelled (nothing recognised) | error
    error: str | None = None


def _env(type_: str, payload: dict, msg_id: str | None = None) -> str:
    envelope = {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload}
    if msg_id is not None:
        envelope["id"] = msg_id  # the core echoes it as `replyTo`, like the desktop app does
    return json.dumps(envelope)


def _parse_frame(raw: str | bytes) -> dict:
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError) as e:
        raise CoreError("the core sent an invalid JSON frame") from e
    if not isinstance(msg, dict):
        raise CoreError("the core sent a non-object frame")
    return msg


class CoreClient:
    def __init__(self, url: str = DEFAULT_CORE_URL, timeout_s: float = TURN_TIMEOUT_S) -> None:
        self.url = url
        self.timeout_s = timeout_s
        self._lock = asyncio.Lock()  # asyncio.Lock wakes waiters in FIFO order: replies keep message order

    async def ask_text(self, text: str) -> Reply:
        return await self._turn([_env("text.in", {"text": text})])

    async def ask_audio(self, samples: np.ndarray, rate: int = STT_RATE) -> Reply:
        """A voice note, as push-to-talk audio followed by `turn.end {reason: push_to_talk}` (the core runs STT)."""
        step = int(rate * AUDIO_CHUNK_S)
        frames = [
            _env(
                "audio.in.chunk",
                {
                    "seq": i,
                    "sampleRate": rate,
                    "encoding": "pcm_s16le",
                    "data": encode_pcm16(samples[start : start + step]),
                    "pushToTalk": True,
                },
            )
            for i, start in enumerate(range(0, max(len(samples), 1), step))
        ]
        frames.append(_env("turn.end", {"reason": "push_to_talk"}))
        return await self._turn(frames)

    async def ping(self) -> list[str]:
        """Connect, say hello, return the core's capabilities. Raises CoreError if it isn't there."""
        async with self._lock:
            try:
                return await asyncio.wait_for(self._hello_only(), 10)
            except TimeoutError as e:
                raise CoreError("the core didn't say hello within 10 s") from e
            except ConnectionClosed as e:
                raise CoreError("the core closed the connection before hello") from e
            except (OSError, WebSocketException) as e:
                raise CoreError(f"can't reach the core at {self.url}: {e}") from e

    async def select_character(
        self,
        id_: str,
        display_name: str,
        persona: str,
        default_language: str | None = None,
        voice: dict | None = None,
    ) -> None:
        """Send `character.select`, as the desktop app does on a switch. The core keeps one active character, so this
        switches it everywhere (the desktop app included)."""
        payload: dict = {"id": id_, "displayName": display_name, "persona": persona}
        if default_language:
            payload["defaultLanguage"] = default_language
        if voice:
            payload["voice"] = voice
        async with self._lock:  # never in the middle of a bridge turn (a switch cancels the running turn)
            try:
                await asyncio.wait_for(self._hello_only([_env("character.select", payload)]), 10)
            except TimeoutError as e:
                raise CoreError("the core didn't answer within 10 s") from e
            except ConnectionClosed as e:
                raise CoreError("the core closed the connection before answering") from e
            except (OSError, WebSocketException) as e:
                raise CoreError(f"can't reach the core at {self.url}: {e}") from e

    async def query_memories(self, q: str = "", limit: int = 10) -> tuple[list[dict], int]:
        """`memory.query` → (the page of MemoryItems, the total). Waits for the `memory.results` whose `replyTo` is
        this request's `id`. The core selects the active character."""
        payload: dict = {"limit": limit}
        if q:
            payload["q"] = q
        results = await self._memory_request("memory.query", payload, expect="memory.results")
        items = results.get("items") if isinstance(results, dict) else None
        return [item for item in items or [] if isinstance(item, dict)], int((results or {}).get("total") or 0)

    async def delete_memories(self, ids: list[str]) -> None:
        """`memory.delete`. The core answers nothing on success, so a `memory.query` follows it and its reply is the
        acknowledgement: the core handles one message at a time per connection, so the query is only answered after
        the delete has run, and a `memory.delete_failed` error arrives before that reply."""
        if not ids:
            return
        await self._memory_request("memory.delete", {"ids": list(ids)}, expect=None)

    async def _memory_request(self, type_: str, payload: dict, expect: str | None) -> dict:
        request_id = uuid.uuid4().hex
        frames = [_env(type_, payload, request_id)]
        ack_id = None
        if expect is None:  # no reply means success: ask a question after it to hear that the delete ran
            ack_id = uuid.uuid4().hex
            frames.append(_env("memory.query", {"limit": 1}, ack_id))
        async with self._lock:  # not in the middle of a turn
            try:
                return await asyncio.wait_for(self._memory_run(frames, request_id, ack_id), MEMORY_TIMEOUT_S)
            except TimeoutError as e:
                raise CoreError(f"the core didn't answer the memory request within {MEMORY_TIMEOUT_S:.0f} s") from e
            except ConnectionClosed as e:
                raise CoreError("The connection closed before confirmation.") from e
            except (OSError, WebSocketException) as e:
                raise CoreError(f"can't reach the core at {self.url}: {e}") from e

    async def _memory_run(self, frames: list[str], request_id: str, ack_id: str | None) -> dict:
        async with connect(self.url, open_timeout=10) as ws:
            hello = {"role": "console", "protocolVersion": PROTOCOL_VERSION, "capabilities": ["memory.active"]}
            await ws.send(_env("hello", hello))
            async for raw in ws:
                msg = _parse_frame(raw)
                if msg.get("type") == "hello":
                    if "memory.active" not in (msg["payload"].get("capabilities") or []):
                        raise CoreError("Update the core to use character-specific memory commands.")
                    for frame in frames:
                        await ws.send(frame)
                    break
            else:
                raise CoreError("the core closed the connection before hello")
            wanted = ack_id or request_id
            async for raw in ws:
                msg = _parse_frame(raw)
                type_, payload = msg.get("type"), msg.get("payload") or {}
                if type_ == "error":
                    raise CoreError(f"{payload.get('code')}: {payload.get('message')}")
                if ack_id is None and msg.get("replyTo") == wanted and type_ == "memory.results":
                    return payload
                if ack_id is not None and msg.get("replyTo") == wanted:
                    return {}  # the delete ran; a memory.delete_failed would have arrived first
            raise CoreError("the core closed the connection before answering the memory request")

    async def _hello_only(self, after: list[str] | None = None) -> list[str]:
        async with connect(self.url, open_timeout=10) as ws:
            await ws.send(_env("hello", {"role": "console", "protocolVersion": PROTOCOL_VERSION}))
            async for raw in ws:
                msg = _parse_frame(raw)
                payload = msg.get("payload") or {}
                if msg.get("type") == "error":
                    raise CoreError(f"{payload.get('code')}: {payload.get('message')}")
                if msg.get("type") == "hello":
                    if after:
                        for f in after:
                            await ws.send(f)
                        # The core handles frames in order. Wait for a second hello after character.select.
                        after = None
                        await ws.send(_env("hello", {"role": "console", "protocolVersion": PROTOCOL_VERSION}))
                        continue
                    return list(payload.get("capabilities") or [])
            raise CoreError("the core closed the connection before hello")

    async def _turn(self, frames: list[str]) -> Reply:
        async with self._lock:
            try:
                return await asyncio.wait_for(self._run(frames), self.timeout_s)
            except TimeoutError as e:
                raise CoreError(f"no reply from the core within {self.timeout_s:.0f} s") from e
            except ConnectionClosed as e:
                raise CoreError("the core closed the connection mid-turn") from e
            except (OSError, WebSocketException) as e:  # connection refused or failed WebSocket handshake
                raise CoreError(f"can't reach the core at {self.url}: {e}") from e

    async def _run(self, frames: list[str]) -> Reply:
        async with connect(self.url, max_size=16 * 1024 * 1024, open_timeout=10) as ws:
            await ws.send(_env("hello", {"role": "console", "protocolVersion": PROTOCOL_VERSION}))
            for f in frames:
                await ws.send(f)
            return await self._collect(ws)

    @staticmethod
    async def _collect(ws) -> Reply:
        reply = Reply()
        turn_id: str | None = None
        spoken: list[str] = []
        written: list[str] = []
        async for raw in ws:
            msg = _parse_frame(raw)
            type_, payload, tid = msg.get("type"), msg.get("payload") or {}, msg.get("turnId")
            if type_ == "error" and tid is None:
                # Not part of a turn: a bad message or a protocol mismatch. Fatal for this request.
                raise CoreError(f"{payload.get('code')}: {payload.get('message')}")
            if type_ == "turn.start" and turn_id is None:
                turn_id = tid
                continue
            if turn_id is None or tid != turn_id:
                continue  # hello, or the end of an earlier turn this one replaced
            match type_:
                case "stt.final":
                    reply.heard = payload.get("text")
                case "llm.token":
                    written.append(payload.get("delta", ""))
                case "tts.chunk":
                    spoken.append(payload.get("text", ""))
                    reply.sample_rate = payload.get("sampleRate", reply.sample_rate)
                    pcm = base64.b64decode(payload.get("pcm", ""))
                    if payload.get("encoding") == "pcm_f32le":
                        pcm = (np.frombuffer(pcm, dtype="<f4").clip(-1, 1) * 32767).astype("<i2").tobytes()
                    reply.pcm.append(pcm)
                case "error":
                    reply.error = f"{payload.get('code')}: {payload.get('message')}"
                case "tts.end" | "turn.end":
                    reply.reason = payload.get("reason") or "complete"
                    if reply.error and reply.reason == "complete":
                        reply.reason = "error"
                    break
        else:
            raise CoreError("the core closed the connection mid-turn")
        # Prefer the spoken sentences (exactly what goes into her history); fall back to the written text if TTS
        # produced nothing (a TTS failure still leaves the LLM's words).
        said, wrote = " ".join(s.strip() for s in spoken if s.strip()), "".join(written).strip()
        reply.text = said or wrote
        # A turn that failed after its opening words ("Oh,") were spoken still has the rest in writing: send all of it.
        if reply.reason == "error" and len(wrote) > len(said):
            reply.text = wrote
        return reply
