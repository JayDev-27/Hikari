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
from dataclasses import dataclass, field

import numpy as np
from websockets.asyncio.client import connect

from ..audio import encode_pcm16
from ..protocol import PROTOCOL_VERSION

log = logging.getLogger("hikari.bridge")

DEFAULT_CORE_URL = "ws://127.0.0.1:8765/ws"
TURN_TIMEOUT_S = 180.0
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


def _env(type_: str, payload: dict) -> str:
    return json.dumps({"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload})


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
            except OSError as e:
                raise CoreError(f"can't reach the core at {self.url}: {e}") from e

    async def select_character(
        self, id_: str, display_name: str, persona: str, default_language: str | None = None
    ) -> None:
        """Send `character.select`, as the desktop app does on a switch. The core keeps one active character, so this
        switches it everywhere (the desktop app included)."""
        payload = {"id": id_, "displayName": display_name, "persona": persona}
        if default_language:
            payload["defaultLanguage"] = default_language
        async with self._lock:  # never in the middle of a bridge turn (a switch cancels the running turn)
            try:
                await asyncio.wait_for(self._hello_only([_env("character.select", payload)]), 10)
            except TimeoutError as e:
                raise CoreError("the core didn't answer within 10 s") from e
            except OSError as e:
                raise CoreError(f"can't reach the core at {self.url}: {e}") from e

    async def _hello_only(self, after: list[str] | None = None) -> list[str]:
        async with connect(self.url, open_timeout=10) as ws:
            await ws.send(_env("hello", {"role": "console", "protocolVersion": PROTOCOL_VERSION}))
            async for raw in ws:
                msg = json.loads(raw)
                payload = msg.get("payload") or {}
                if msg.get("type") == "error":
                    raise CoreError(f"{payload.get('code')}: {payload.get('message')}")
                if msg.get("type") == "hello":
                    for f in after or []:
                        await ws.send(f)
                    return list(payload.get("capabilities") or [])
            raise CoreError("the core closed the connection before hello")

    async def _turn(self, frames: list[str]) -> Reply:
        async with self._lock:
            try:
                return await asyncio.wait_for(self._run(frames), self.timeout_s)
            except TimeoutError as e:
                raise CoreError(f"no reply from the core within {self.timeout_s:.0f} s") from e
            except OSError as e:  # connection refused: the core isn't running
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
            msg = json.loads(raw)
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
        reply.text = " ".join(s.strip() for s in spoken if s.strip()) or "".join(written).strip()
        return reply
