"""Kokoro phoneme string + predicted durations → protocol Phoneme timings.

Kept free of torch/kokoro imports so it is unit-tested in CI without the speech extra.
"""

from __future__ import annotations

FRAME_MS = 25.0  # Kokoro duration frames: 600 samples at 24 kHz

# misaki (Kokoro's English G2P) writes diphthongs and a few sounds as single symbols; the app's
# lip-sync table (apps/desktop/src/lipsync/phonemeMap.ts) reads espeak-style IPA.
MISAKI_TO_IPA = {
    "A": "eɪ",
    "I": "aɪ",
    "W": "aʊ",
    "Y": "ɔɪ",
    "O": "oʊ",
    "Q": "əʊ",
    "ᵊ": "ə",
    "ᵻ": "ɪ",
    "T": "ɾ",
}
STRESS = {"ˈ": 1.0, "ˌ": 0.5}
# Modifiers that belong to the previous phoneme (length, aspiration, nasalisation, palatalisation…).
MODIFIERS = set("ːˑʰʱʲʷ̩̪̥̃")
PAUSE = set(".,!?;:…—-–\"'“”()")


def phoneme_timings(ps: str, pred_dur: list[int], offset_ms: float = 0.0) -> list[dict]:
    """`ps` must contain only symbols the model consumed; `pred_dur` has one extra entry at each end
    (the start/end tokens). Returns contiguous-ish phonemes in ms from the chunk start."""
    if len(pred_dur) != len(ps) + 2:
        raise ValueError(f"duration count {len(pred_dur)} != phonemes {len(ps)} + 2")
    out: list[dict] = []
    t = offset_ms + pred_dur[0] * FRAME_MS
    stress: float | None = None
    for ch, frames in zip(ps, pred_dur[1:-1], strict=True):
        d = frames * FRAME_MS
        if ch in STRESS:
            stress = STRESS[ch]
            if out:
                out[-1]["end"] += d
            t += d
            continue
        if ch in MODIFIERS and out and out[-1]["p"] != "sil":
            out[-1]["p"] += ch
            out[-1]["end"] += d
            t += d
            continue
        if ch.isspace() or ch in PAUSE:
            if d >= 2 * FRAME_MS or ch in PAUSE:
                if out and out[-1]["p"] == "sil":
                    out[-1]["end"] = t + d
                elif d > 0:
                    out.append({"p": "sil", "start": t, "end": t + d})
            elif out:
                out[-1]["end"] += d  # a short word gap just extends the previous sound
            t += d
            continue
        ph = {"p": MISAKI_TO_IPA.get(ch, ch), "start": t, "end": t + d}
        if stress is not None:
            ph["stress"] = stress
            stress = None
        out.append(ph)
        t += d
    for ph in out:
        ph["start"] = round(ph["start"], 1)
        ph["end"] = round(ph["end"], 1)
    return [ph for ph in out if ph["end"] > ph["start"]]
