#!/usr/bin/env python3
"""Capture a single core reply, including audio, to a replayable JSONL file."""

from __future__ import annotations

import argparse
import asyncio
import json
import wave
from collections.abc import Iterator
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from hikari_core.audio import STT_RATE, encode_pcm16, read_wav, resample
from hikari_core.config import DEFAULT_PORT
from hikari_core.protocol import PROTOCOL_VERSION
from hikari_core.replay import Recording
from hikari_core.server import MAX_UTTERANCE_S, MIN_UTTERANCE_S, envelope


def wav_input(path: Path) -> Iterator[dict]:
    samples, rate = read_wav(path.read_bytes())
    if not MIN_UTTERANCE_S <= len(samples) / rate <= MAX_UTTERANCE_S:
        raise ValueError(f"Input WAV must be {MIN_UTTERANCE_S}–{MAX_UTTERANCE_S} seconds long")
    samples = resample(samples, rate, STT_RATE)
    frame_size = STT_RATE // 50  # 20 ms, the same as the desktop microphone stream
    for seq, start in enumerate(range(0, len(samples), frame_size)):
        yield envelope(
            "audio.in.chunk",
            {
                "seq": seq,
                "sampleRate": STT_RATE,
                "encoding": "pcm_s16le",
                "data": encode_pcm16(samples[start : start + frame_size]),
                "pushToTalk": True,
            },
        )
    yield envelope("turn.end", {"reason": "push_to_talk"})


async def capture(port: int, requests: Iterator[dict], timeout: float) -> list[str]:
    frames: list[str] = []
    async with asyncio.timeout(timeout), connect(f"ws://127.0.0.1:{port}/ws", max_size=16 * 1024 * 1024) as ws:
        await ws.send(json.dumps(envelope("hello", {"role": "console", "protocolVersion": PROTOCOL_VERSION})))
        hello = json.loads(await ws.recv())
        if hello.get("type") != "hello" or hello["payload"].get("protocolVersion") != PROTOCOL_VERSION:
            raise ValueError(f"The recorder requires core protocol {PROTOCOL_VERSION}")

        for request in requests:
            await ws.send(json.dumps(request, ensure_ascii=False))

        async for raw in ws:
            frame = json.loads(raw)
            event, payload = frame["type"], frame["payload"]
            if event == "error":
                raise ValueError(f"Core returned {payload['code']}: {payload['message']}")
            if event in {"turn.end", "tts.end"} and payload.get("reason") != "complete":
                raise ValueError(f"The turn ended before completion ({payload.get('reason')})")
            if not frames and event != "turn.start":
                continue
            frames.append(raw)
            if event == "state" and payload.get("state") == "idle":
                break

    Recording.parse(frames)  # validate before writing a file the core cannot replay
    return frames


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="JSONL file to create (parent directory must exist)")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", help="start a text turn")
    source.add_argument("--wav", type=Path, help="send a PCM16 WAV as a push-to-talk turn")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--timeout", type=float, default=60, help="capture deadline in seconds")
    args = parser.parse_args()
    requests = wav_input(args.wav) if args.wav else iter([envelope("text.in", {"text": args.text})])
    try:
        frames = asyncio.run(capture(args.port, requests, args.timeout))
        with args.output.open("x", encoding="utf-8") as file:
            file.write("\n".join(frames) + "\n")
    except TimeoutError:
        parser.exit(1, "Timed out waiting for the core to complete the turn.\n")
    except (OSError, ValueError, EOFError, wave.Error, WebSocketException) as exc:
        parser.exit(1, f"Could not record turn: {exc}\n")
    print(f"Recorded {len(frames)} frames to {args.output}")


if __name__ == "__main__":
    main()
