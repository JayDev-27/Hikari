"""Private Voice Lab data. Consent, clips, scores and adapters share a deletion boundary."""

import base64
import binascii
import io
import json
import sqlite3
import struct
import time
import uuid
import wave
from pathlib import Path

import numpy as np

from ..audio import TTS_RATE


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def clip(data: dict, statement=False) -> np.ndarray:
    encoded = data.get("audio")
    if not isinstance(encoded, str) or len(encoded) > (6_000_000 if statement else 2_000_000):
        raise ValueError("Missing or oversized recording.")
    try:
        raw = base64.b64decode(encoded, validate=True)
        with wave.open(io.BytesIO(raw)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (TTS_RATE, 1, 2):
                raise ValueError("Expected mono 24 kHz PCM16 WAV.")
            frames = w.getnframes()
            if not (5 if statement else 0.8) <= frames / TTS_RATE <= (90 if statement else 30):
                raise ValueError("Check the recording length.")
            samples = np.frombuffer(w.readframes(frames), dtype="<i2")
            if len(samples) != frames:
                raise ValueError("Truncated WAV.")
    except (EOFError, struct.error, wave.Error, binascii.Error, OverflowError) as e:
        raise ValueError("Invalid WAV recording.") from e
    levels = np.abs(samples.astype(np.float32)) / 32768
    if levels.max() < (0.05 if statement else 0.03) or levels.std() < 0.004:
        raise ValueError("Too quiet. Move closer to the microphone.")
    if (levels >= 0.99).mean() > 0.001:
        raise ValueError("Too loud. Move back a little.")
    return samples


def consent(data: dict) -> dict:
    owner = data.get("owner")
    if data.get("version") != 1 or owner not in ("self", "other"):
        raise ValueError("Choose the speaker and review consent.")
    required = {"own", "private"} if owner == "self" else {"present", "adult", "noDeception", "private", "withdraw"}
    attest = data.get("attestations")
    if (
        not isinstance(attest, list)
        or not all(
            isinstance(a, dict)
            and a.get("agreed") is True
            and isinstance(a.get("key"), str)
            and isinstance(a.get("text"), str)
            and a["text"].strip()
            for a in attest
        )
        or {a["key"] for a in attest} != required
    ):
        raise ValueError("Review and agree to all consent statements.")
    if owner == "other":
        name, relation, statement = data.get("speakerName"), data.get("relationship"), data.get("statement")
        if not isinstance(name, str) or len(name.strip()) < 2 or not isinstance(relation, str) or not relation.strip():
            raise ValueError("Enter the speaker's name and relationship.")
        if (
            not isinstance(statement, dict)
            or not isinstance(statement.get("text"), str)
            or name not in statement["text"]
        ):
            raise ValueError("Record the speaker's named consent statement.")
        clip(statement, statement=True)
    return {
        "ok": True,
        "at": now_ms(),
        "owner": owner,
        "consentId": uuid.uuid4().hex,
        "speakerName": data.get("speakerName") if owner == "other" else None,
    }


def database(path: str) -> sqlite3.Connection:
    if path != ":memory:":
        file = Path(path)
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        file.touch(mode=0o600, exist_ok=True)
        file.chmod(0o600)
    db = sqlite3.connect(path, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript("""
        PRAGMA foreign_keys = ON;
        PRAGMA secure_delete = ON;
        CREATE TABLE IF NOT EXISTS voices(
            id TEXT PRIMARY KEY, name TEXT NOT NULL, language TEXT NOT NULL,
            consent TEXT, evidence TEXT, weights TEXT, report TEXT, selected INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS clips(
            voice TEXT REFERENCES voices(id) ON DELETE CASCADE, line TEXT, text TEXT, pcm BLOB,
            PRIMARY KEY(voice,line)
        );
        CREATE TABLE IF NOT EXISTS comparisons(
            voice TEXT REFERENCES voices(id) ON DELETE CASCADE, pair TEXT PRIMARY KEY, result TEXT
        );
    """)
    return db


def evaluation(engine, text: str, language: str, weights: list[float], target: np.ndarray) -> dict:
    from .adapter import distance

    samples = []
    metrics = []
    for system, label, style in [("base", "Base voice", None), ("adapter", "Trained voice", weights)]:
        start = time.monotonic()
        speech = engine.render(text, language, style)
        elapsed = time.monotonic() - start
        x = speech.samples
        if speech.rate != TTS_RATE or len(x) < 2048 or not np.isfinite(x).all() or np.abs(x).max() < 0.001:
            raise ValueError("No usable speech generated.")
        audio = io.BytesIO()
        with wave.open(audio, "wb") as w:
            w.setparams((1, 2, TTS_RATE, 0, "NONE", "NONE"))
            w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
        samples.append(
            {
                "id": system,
                "label": label,
                "system": system,
                "text": text,
                "audio": base64.b64encode(audio.getvalue()).decode("ascii"),
            }
        )
        metrics.append(
            {
                "key": system,
                "label": f"{label} spectral distance",
                "value": distance(x, target),
                "better": "lower",
                "note": "Average log spectrum compared with an unseen recording.",
            }
        )
    metrics.append({"key": "rtf", "value": elapsed * TTS_RATE / len(x), "better": "lower"})
    report = {
        "at": now_ms(),
        "samples": samples,
        "metrics": metrics,
        "summary": "One recording was reserved for this test. Listen to both versions to judge the voice.",
    }
    json.dumps(report, allow_nan=False)
    return report
