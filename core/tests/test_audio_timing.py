import numpy as np
import pytest

from hikari_core.audio import decode_pcm, encode_pcm16, loudness_phonemes, resample
from hikari_core.engines.kokoro_timing import phoneme_timings
from hikari_core.pipeline import Spoken, heard_text


def test_pcm16_roundtrip():
    x = np.array([0.0, 0.5, -0.5, 1.0, -1.0], dtype=np.float32)
    y = decode_pcm(encode_pcm16(x), "pcm_s16le")
    assert np.allclose(x, y, atol=1e-4)


def test_f32_decode():
    import base64

    x = np.array([0.25, -0.75], dtype="<f4")
    assert np.allclose(decode_pcm(base64.b64encode(x.tobytes()).decode(), "pcm_f32le"), x)


def test_resample_length():
    assert len(resample(np.zeros(16000, dtype=np.float32), 16000, 24000)) == 24000


def test_loudness_phonemes_cover_speech_and_silence():
    rate = 24000
    t = np.arange(rate) / rate
    x = np.where(t < 0.5, 0.5 * np.sin(2 * np.pi * 200 * t), 0.0).astype(np.float32)
    ph = loudness_phonemes(x, rate)
    assert ph[0]["p"] != "sil" and ph[-1]["p"] == "sil"
    assert ph[-1]["end"] == pytest.approx(1000, abs=40)


class TestKokoroTiming:
    def test_maps_misaki_symbols_stress_and_pauses(self):
        ps = "hˈO ðɛɹ!"
        dur = [4, 2, 0, 3, 1, 2, 3, 2, 6, 5]  # start + 8 symbols + end
        out = phoneme_timings(ps, dur)
        assert [p["p"] for p in out] == ["h", "oʊ", "ð", "ɛ", "ɹ", "sil"]
        assert out[0]["start"] == 100.0  # leading start-token frames
        assert out[1]["stress"] == 1.0
        # a short word gap (1 frame) extends the previous sound instead of a silence
        assert out[1]["end"] == out[2]["start"]
        assert out[-1] == {"p": "sil", "start": 425.0, "end": 575.0}

    def test_length_modifier_joins_previous(self):
        out = phoneme_timings("aːm", [0, 4, 2, 3, 0])
        assert out == [{"p": "aː", "start": 0.0, "end": 150.0}, {"p": "m", "start": 150.0, "end": 225.0}]

    def test_offset_and_mismatch(self):
        assert phoneme_timings("a", [0, 2, 0], offset_ms=1000)[0]["start"] == 1000.0
        with pytest.raises(ValueError):
            phoneme_timings("ab", [1, 2, 3])


def test_split_windows_keeps_all_audio_and_cuts_in_quiet_spots():
    from hikari_core.audio import split_windows

    rate = 1000  # small rate keeps the test fast; the maths is rate-independent
    x = np.full(70 * rate, 0.5, dtype=np.float32)  # 70 s of "speech"…
    x[28 * rate : 28 * rate + 200] = 0.0  # …with pauses at 28 s and 56.5 s
    x[int(56.5 * rate) : int(56.5 * rate) + 200] = 0.0
    parts = split_windows(x, rate, max_s=30, search_s=3)
    assert sum(len(p) for p in parts) == len(x)  # nothing dropped
    assert all(len(p) <= 30 * rate for p in parts)
    assert len(parts) == 3
    assert 28 * rate <= len(parts[0]) <= 28 * rate + 200  # cut inside the first pause, not at 30 s
    short = split_windows(x[: 10 * rate], rate)
    assert len(short) == 1 and len(short[0]) == 10 * rate  # under 30 s: untouched


def test_trim_silence_shifts_phonemes():
    from hikari_core.audio import leading_silence_ms, trim_silence

    rate = 24000
    x = np.zeros(rate, dtype=np.float32)  # 1 s: silence, 0.4–0.6 s tone, silence
    x[int(0.4 * rate) : int(0.6 * rate)] = 0.5
    ph = [
        {"p": "sil", "start": 0.0, "end": 400.0},
        {"p": "a", "start": 400.0, "end": 600.0, "stress": 1.0},
        {"p": "sil", "start": 600.0, "end": 1000.0},
    ]
    y, out = trim_silence(x, rate, ph)
    assert leading_silence_ms(y, rate) == pytest.approx(30, abs=1)
    assert len(y) / rate * 1000 == pytest.approx(30 + 200 + 120, abs=1)
    assert out[0] == {"p": "sil", "start": 0.0, "end": 30.0}
    assert out[1] == {"p": "a", "start": 30.0, "end": 230.0, "stress": 1.0}
    assert out[-1]["end"] <= 350.0


def test_trim_silence_leaves_silent_or_tight_audio_alone():
    from hikari_core.audio import trim_silence

    z = np.zeros(2400, dtype=np.float32)
    assert trim_silence(z, 24000, [])[0] is z
    tone = np.full(2400, 0.5, dtype=np.float32)
    assert trim_silence(tone, 24000, [{"p": "a", "start": 0.0, "end": 100.0}])[0] is tone


def test_heard_text_trims_to_what_played():
    spoken = [Spoken(0, "Hello there!", 1000), Spoken(1, "one two three four", 2000)]
    assert heard_text(spoken, 1, 1000) == "Hello there! one two…"
    assert heard_text(spoken, 0, 0) == ""
    assert heard_text(spoken, None, None) == "Hello there! one two three four"
