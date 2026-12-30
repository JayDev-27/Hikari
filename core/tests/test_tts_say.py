"""macOS `say` TTS fallback tests with stubbed `subprocess.run` — runs on any OS."""

from __future__ import annotations

import json
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from hikari_core.audio import TTS_RATE, loudness_phonemes
from hikari_core.engines.tts_say import SayTTS

REPO = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((REPO / "packages/protocol/schema/protocol.schema.json").read_text(encoding="utf-8"))


def _write_wav(path: Path, samples: np.ndarray, rate: int) -> None:
    """Write mono PCM16 WAV bytes matching `say --file-format=WAVE --data-format=LEI16`."""
    pcm16 = (np.clip(samples, -1.0, 1.0) * 32767.0).round().astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm16.tobytes())


def _speech_and_silence(rate: int, tone_s: float = 0.2, silence_s: float = 0.2) -> np.ndarray:
    t = np.arange(int(rate * tone_s)) / rate
    tone = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    silence = np.zeros(int(rate * silence_s), dtype=np.float32)
    return np.concatenate([tone, silence])


def _stub_say(
    monkeypatch: pytest.MonkeyPatch,
    *,
    wav_rate: int = TTS_RATE,
    samples: np.ndarray | None = None,
    error: BaseException | None = None,
) -> list[tuple[list[str], dict]]:
    calls: list[tuple[list[str], dict]] = []
    audio = _speech_and_silence(wav_rate) if samples is None else samples

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append((list(cmd), dict(kwargs)))
        if error is not None:
            raise error
        out_path = Path(cmd[cmd.index("-o") + 1])
        _write_wav(out_path, audio, wav_rate)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize(
    ("text", "language", "expected_voice"),
    [
        ("Hello there!", "en", "Tara"),
        ("kya haal hai", "hinglish", "Tara"),
        ("नमस्ते दोस्त", "hi", "Lekha"),
        ("Hi नमस्ते", "hinglish", "Lekha"),
    ],
)
def test_voice_choice_uses_hindi_only_for_devanagari(
    monkeypatch: pytest.MonkeyPatch, text: str, language: str, expected_voice: str
) -> None:
    calls = _stub_say(monkeypatch)
    tts = SayTTS(voice_en="Tara", voice_hi="Lekha")

    speech = tts.synthesize(text, language)

    assert len(calls) == 1
    cmd, _ = calls[0]
    assert cmd[cmd.index("-v") + 1] == expected_voice
    assert speech.language == language


def test_explicit_voice_overrides_the_language_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issue #132: a requested voice the engine has wins over the per-language default."""
    calls = _stub_say(monkeypatch)
    tts = SayTTS(voice_en="Tara", voice_hi="Lekha")

    tts.synthesize("नमस्ते दोस्त", "hi", voice="Tara")

    cmd, _ = calls[0]
    assert cmd[cmd.index("-v") + 1] == "Tara"


def test_unknown_voice_falls_back_to_the_language_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pack voiceId no stock engine has (e.g. a Hima name) falls back instead of failing."""
    calls = _stub_say(monkeypatch)
    tts = SayTTS(voice_en="Tara", voice_hi="Lekha")

    tts.synthesize("नमस्ते दोस्त", "hi", voice="Nandini")

    cmd, _ = calls[0]
    assert cmd[cmd.index("-v") + 1] == "Lekha"


def test_say_cli_arguments_and_temp_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _stub_say(monkeypatch)
    tts = SayTTS(voice_en="Tara", voice_hi="Lekha")

    tts.synthesize("Check arguments.", "en")

    assert len(calls) == 1
    cmd, kwargs = calls[0]
    out_path = Path(cmd[cmd.index("-o") + 1])
    assert cmd == [
        "say",
        "-v",
        "Tara",
        "-o",
        str(out_path),
        "--file-format=WAVE",
        f"--data-format=LEI16@{TTS_RATE}",
        "--",
        "Check arguments.",
    ]
    assert out_path.name == "out.wav"
    assert out_path.parent.name.startswith("hikari-say-")
    assert not out_path.parent.exists()
    assert kwargs == {"check": True, "capture_output": True, "timeout": 30}


def test_resamples_output_to_tts_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    src_rate = 44100
    src_samples = _speech_and_silence(src_rate, tone_s=0.25, silence_s=0.25)
    _stub_say(monkeypatch, wav_rate=src_rate, samples=src_samples)
    tts = SayTTS(voice_en="Tara", voice_hi="Lekha")

    speech = tts.synthesize("Resample me", "en")

    assert speech.rate == TTS_RATE
    assert speech.samples.dtype == np.float32
    expected_len = int(round(len(src_samples) * TTS_RATE / src_rate))
    assert len(speech.samples) == expected_len
    assert len(speech.samples) != len(src_samples)


@pytest.mark.parametrize(
    "exc",
    [
        subprocess.TimeoutExpired(cmd=["say"], timeout=30),
        subprocess.CalledProcessError(returncode=1, cmd=["say"], stderr=b"say failed"),
    ],
)
def test_subprocess_failures_propagate(monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> None:
    _stub_say(monkeypatch, error=exc)
    tts = SayTTS(voice_en="Tara", voice_hi="Lekha")

    with pytest.raises(type(exc)):
        tts.synthesize("Fail here", "en")


def test_say_aligns_available_phones_to_the_audible_region(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_say(monkeypatch, wav_rate=TTS_RATE)
    tokens = ["h", "ə", "l", "oʊ"]
    monkeypatch.setattr("hikari_core.engines.align.phones", lambda text: tokens)
    speech = SayTTS(voice_en="Tara", voice_hi="Lekha").synthesize("Hello", "en")
    assert speech.phoneme_source == "aligner"
    assert [p["p"] for p in speech.phonemes] == tokens
    assert speech.phonemes[-1]["end"] == 200
    assert all(p["start"] < p["end"] for p in speech.phonemes)


def test_phoneme_source_and_loudness_phonemes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hikari_core.engines.align.phones", lambda text: [])
    _stub_say(monkeypatch, wav_rate=TTS_RATE)
    tts = SayTTS(voice_en="Tara", voice_hi="Lekha")

    speech = tts.synthesize("Hello", "en")

    allowed_sources = SCHEMA["$defs"]["TtsChunk"]["properties"]["phonemeSource"]["enum"]
    assert speech.phoneme_source in allowed_sources
    # Protocol schema allows only "tts" | "aligner" | "none"; post-TTS loudness fallback
    # shares the "aligner" bucket with Kokoro's loudness fallback and dev fake-core.
    assert speech.phoneme_source == "aligner"
    assert speech.phonemes == loudness_phonemes(speech.samples, TTS_RATE)
    assert any(p["p"] != "sil" for p in speech.phonemes)
    assert speech.phonemes[-1]["p"] == "sil"

@pytest.mark.parametrize("text", ["-5 degrees", "- sure thing", "-o foo"])
def test_say_passes_end_of_options_before_leading_dash_text(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    calls = _stub_say(monkeypatch)
    tts = SayTTS(voice_en="Tara", voice_hi="Lekha")

    tts.synthesize(text, "en")

    cmd, _ = calls[0]
    assert cmd[-2:] == ["--", text]
