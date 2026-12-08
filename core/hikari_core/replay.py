"""Replay one recorded WebSocket turn on the same broadcast path as live turns."""

from __future__ import annotations

import asyncio
from base64 import b64decode
from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path

from .pipeline import Emit, Spoken, TurnResult
from .protocol import PAYLOADS, Envelope

TURN_EVENTS = frozenset(
    {
        "turn.start",
        "state",
        "stt.partial",
        "stt.final",
        "llm.token",
        "latency.mark",
        "avatar.emotion",
        "avatar.gesture",
        "tts.chunk",
        "tts.end",
    }
)


@dataclass(frozen=True)
class Recording:
    frames: tuple[Envelope, ...]

    @classmethod
    def load(cls, path: Path) -> Recording:
        try:
            return cls.parse(path.read_text(encoding="utf-8").splitlines())
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot replay {path}: {exc}") from exc

    @classmethod
    def parse(cls, lines: list[str]) -> Recording:
        frames: list[Envelope] = []
        next_seq = 0
        for n, line in enumerate(lines, 1):
            try:
                frame = Envelope.model_validate_json(line)
                event = frame.type.root
                if event not in TURN_EVENTS:
                    raise ValueError(f"unexpected event {event!r}")
                PAYLOADS[event].model_validate(frame.payload, strict=True)
                if not frame.turnId or (frames and frame.turnId != frames[0].turnId):
                    raise ValueError("expected one turn ID across all frames")
                if not isfinite(frame.ts) or (frames and frame.ts < frames[-1].ts):
                    raise ValueError("expected finite timestamps in chronological order")
                if event == "tts.chunk":
                    p = frame.payload
                    pcm = b64decode(p["pcm"], validate=True)
                    width = 2 if p["encoding"] == "pcm_s16le" else 4
                    if not pcm or len(pcm) % width or p["sampleRate"] <= 0:
                        raise ValueError("expected nonempty PCM audio with complete samples and a positive sample rate")
                    duration = len(pcm) / width / p["sampleRate"] * 1000
                    if p["seq"] != next_seq or not isclose(p.get("durationMs", 0), duration, abs_tol=0.1):
                        raise ValueError("expected sequential chunks with durations matching their PCM audio")
                    next_seq += 1
            except (ValueError, TypeError) as exc:
                raise ValueError(f"line {n}: {exc}") from exc
            frames.append(frame)

        types = [f.type.root for f in frames]
        if (
            types[:1] != ["turn.start"]
            or types[-2:] != ["tts.end", "state"]
            or types.count("turn.start") != 1
            or types.count("tts.end") != 1
            or not next_seq
            or frames[-2].payload.get("reason") != "complete"
            or frames[-1].payload.get("state") != "idle"
        ):
            raise ValueError("expected one complete turn with speech, from turn.start through the final idle state")
        return cls(tuple(frames))


class ReplayTurn:
    def __init__(self, recording: Recording, emit: Emit, turn_id: str) -> None:
        self.recording = recording
        self.emit = emit
        self.turn_id = turn_id
        self.result = TurnResult()

    async def run(self, reason: str, text: str | None) -> TurnResult:
        self.result.user = text
        frames = self.recording.frames
        loop = asyncio.get_running_loop()
        start = loop.time()
        for frame in frames:
            due = start + (frame.ts - frames[0].ts) / 1000
            if (wait := due - loop.time()) > 0:
                await asyncio.sleep(wait)
            event, payload = frame.type.root, frame.payload
            if event == "turn.start":
                payload = {**payload, "reason": reason}
            elif event in {"stt.partial", "stt.final"} and text is not None:
                continue  # text input already has a user caption
            elif event == "stt.final":
                self.result.user = payload["text"]
            elif event == "tts.chunk":
                self.result.spoken.append(Spoken(payload["seq"], payload["text"], payload["durationMs"]))
            elif event == "tts.end":
                self.result.complete = True
            await self.emit(event, payload)
        return self.result
