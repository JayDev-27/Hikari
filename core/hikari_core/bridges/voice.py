"""Voice notes: OGG/Opus (what WhatsApp and Telegram send and play) to 16 kHz PCM and back, through ffmpeg.

ffmpeg is optional (`brew install ffmpeg`): without it the bridge still chats in text and says so when a voice note
arrives.
"""

from __future__ import annotations

import asyncio
import shutil

import numpy as np

STT_RATE = 16000


class VoiceUnavailable(Exception):
    pass


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


async def _ffmpeg(args: list[str], data: bytes) -> bytes:
    exe = ffmpeg_path()
    if exe is None:
        raise VoiceUnavailable("ffmpeg isn't installed (brew install ffmpeg)")
    proc = await asyncio.create_subprocess_exec(
        exe,
        "-hide_banner",
        "-loglevel",
        "error",
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate(data)
    if proc.returncode != 0:
        raise VoiceUnavailable(f"ffmpeg failed: {err.decode(errors='replace').strip()[:300]}")
    return out


async def decode_voice(data: bytes, rate: int = STT_RATE) -> np.ndarray:
    """Any audio ffmpeg reads (OGG/Opus voice notes, m4a, mp3…) → mono float32 at `rate`."""
    raw = await _ffmpeg(
        ["-i", "pipe:0", "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", str(rate), "pipe:1"], data
    )
    return np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0


async def encode_voice(pcm_s16le: bytes, rate: int) -> bytes:
    """Her voice (mono pcm_s16le) → OGG/Opus, the format both apps show as a playable voice note."""
    return await _ffmpeg(
        [
            "-f",
            "s16le",
            "-ar",
            str(rate),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-c:a",
            "libopus",
            "-b:a",
            "32k",
            "-application",
            "voip",
            "-f",
            "ogg",
            "pipe:1",
        ],
        pcm_s16le,
    )


async def profile_jpeg(image: bytes, size: int = 640) -> bytes:
    """Any image ffmpeg reads (the character's avatar.webp) → a square JPEG for a profile picture."""
    return await _ffmpeg(
        [
            "-i",
            "pipe:0",
            "-vf",
            f"scale={size}:{size}:force_original_aspect_ratio=increase:flags=lanczos,crop={size}:{size}",
            "-frames:v",
            "1",
            "-q:v",
            "2",
            "-f",
            "image2",
            "-c:v",
            "mjpeg",
            "pipe:1",
        ],
        image,
    )
