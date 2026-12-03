"""PCM helpers: protocol base64 <-> numpy, resampling, loudness-based phonemes."""

from __future__ import annotations

import base64
import io
import wave

import numpy as np

TTS_RATE = 24000
STT_RATE = 16000


def decode_pcm(data_b64: str, encoding: str) -> np.ndarray:
    """Decode an `audio.in.chunk` / `tts.chunk` base64 payload to mono float32 in [-1, 1]."""
    raw = base64.b64decode(data_b64)
    if encoding == "pcm_f32le":
        return np.frombuffer(raw[: len(raw) // 4 * 4], dtype="<f4").astype(np.float32)
    return np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0


def encode_pcm16(samples: np.ndarray) -> str:
    clipped = np.clip(samples, -1.0, 1.0)
    return base64.b64encode((clipped * 32767.0).round().astype("<i2").tobytes()).decode("ascii")


def resample(samples: np.ndarray, src: int, dst: int) -> np.ndarray:
    """Linear resampling; good enough for speech between 16/22/24/48 kHz."""
    if src == dst or len(samples) == 0:
        return samples.astype(np.float32, copy=False)
    n = int(round(len(samples) * dst / src))
    x = np.linspace(0, len(samples) - 1, n)
    return np.interp(x, np.arange(len(samples)), samples).astype(np.float32)


def read_wav(blob: bytes) -> tuple[np.ndarray, int]:
    """Read a PCM16 WAV (as written by macOS `say --data-format=LEI16`) → mono float32, rate."""
    with wave.open(io.BytesIO(blob)) as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        frames = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"unsupported WAV sample width {width}")
    x = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    return x, rate


def split_windows(samples: np.ndarray, rate: int, max_s: float = 30.0, search_s: float = 3.0) -> list[np.ndarray]:
    """Split audio into pieces of at most `max_s` for STT models with a fixed window (Whisper, Hima-ASR: 30 s).

    Each cut goes at the quietest 20 ms frame in the last `search_s` of the window, so it rarely splits a word.
    """
    max_n, out, start = int(max_s * rate), [], 0
    frame = max(1, int(0.02 * rate))
    while len(samples) - start > max_n:
        lo, hi = start + max_n - int(search_s * rate), start + max_n
        seg = samples[lo:hi]
        n = len(seg) // frame
        energy = (seg[: n * frame].reshape(n, frame) ** 2).mean(axis=1)
        cut = lo + int(np.argmin(energy)) * frame + frame // 2
        out.append(samples[start:cut])
        start = cut
    out.append(samples[start:])
    return [s for s in out if len(s)]


def leading_silence_ms(samples: np.ndarray, rate: int, threshold: float = 0.01) -> float:
    """Time until the signal first reaches `threshold` (absolute amplitude)."""
    loud = np.flatnonzero(np.abs(samples) >= threshold)
    return (loud[0] if len(loud) else len(samples)) / rate * 1000


def trim_silence(
    samples: np.ndarray,
    rate: int,
    phonemes: list[dict],
    keep_lead_ms: float = 30,
    keep_tail_ms: float = 120,
    threshold: float = 0.01,
) -> tuple[np.ndarray, list[dict]]:
    """Cut long leading/trailing silence from a TTS chunk and shift its phoneme timings to match.

    Kokoro pads each chunk with ~0.3 s of silence at the start; trimming it makes the first sound reach the user
    sooner and sentences join without dead air. Phonemes are clamped to the trimmed audio.
    """
    loud = np.flatnonzero(np.abs(samples) >= threshold)
    if len(loud) == 0:
        return samples, phonemes
    start = max(0, int(loud[0] - keep_lead_ms * rate / 1000))
    end = min(len(samples), int(loud[-1] + keep_tail_ms * rate / 1000) + 1)
    if start == 0 and end == len(samples):
        return samples, phonemes
    shift = start / rate * 1000
    dur = (end - start) / rate * 1000
    out: list[dict] = []
    for p in phonemes:
        s, e = max(0.0, p["start"] - shift), min(dur, p["end"] - shift)
        if e > s:
            out.append({**p, "start": round(s, 1), "end": round(e, 1)})
    return samples[start:end], out


def loudness_phonemes(samples: np.ndarray, rate: int, win_ms: int = 40) -> list[dict]:
    """Pseudo-phonemes from loudness, for engines without timings (same idea as the dev fake core).

    Loud windows become cycling vowels, short dips inside speech an "m" closure, quiet windows "sil".
    """
    win = max(1, int(rate * win_ms / 1000))
    n = (len(samples) + win - 1) // win
    if n == 0:
        return []
    padded = np.zeros(n * win, dtype=np.float32)
    padded[: len(samples)] = samples
    levels = np.sqrt((padded.reshape(n, win) ** 2).mean(axis=1))
    peak = max(float(levels.max()), 1e-6)
    vowels = ["a", "e", "o", "i", "a", "u"]
    out: list[dict] = []
    v = 0
    for k, level in enumerate(levels):
        p = "sil"
        if level / peak > 0.12:
            prev = levels[k - 1] if k > 0 else 0.0
            nxt = levels[k + 1] if k + 1 < n else 0.0
            if level < prev * 0.6 and level < nxt * 0.6:
                p = "m"
            else:
                p = vowels[(v // 2) % len(vowels)]
                v += 1
        start = k * win_ms
        if out and out[-1]["p"] == p:
            out[-1]["end"] = start + win_ms
        else:
            out.append({"p": p, "start": start, "end": start + win_ms})
    return out
