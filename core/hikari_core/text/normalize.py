"""Rewrite what TTS front ends misread (money, phone numbers, Indian digit grouping, units, fractions, decimals and
clock times) into words they read correctly. Only the audio uses this: captions and history keep what she wrote.

Checked against Kokoro's front ends (misaki for English and romanised Hinglish, espeak-ng for Devanagari) on
2026-12-08. Without it, for example: "₹10,000" was read "rupee ten, zero zero zero", "Mujhe ₹200 chahiye" lost the
rupees, "9876543210" became "nine billion…", "5 km" was "five K M", and "2.5 लाख" was "do . paanch lakh".

Numbers themselves are left as digits where the front end already reads them well (both read plain integers,
ordinals, percentages and "2.5 lakh" correctly), so this only fixes the patterns above.
"""

from __future__ import annotations

import re

from .language import has_devanagari

_NUM = r"\d+(?:,\d+)*(?:\.\d+)?"

# ---------- shared ----------

# 10–13 digits, optionally +country code, with at most single spaces/dashes between digits: "9876543210",
# "+91 98765 43210", "98765-43210". A year range like "2020 - 2025" has too few digits.
_PHONE = re.compile(r"(?<![\d,.])(\+?\d(?:[ -]?\d){9,12})(?![\d,.])")
_GROUPED = re.compile(r"(?<![\d.])\d{1,3}(?:,\d{2,3})+(?![\d,])")


def _digits_one_by_one(m: re.Match, plus: str) -> str:
    """A phone number is read digit by digit, not as one big number."""
    raw = m.group(1)
    return (f"{plus} " if raw.startswith("+") else "") + " ".join(re.sub(r"\D", "", raw))


def _ungroup(m: re.Match, lakh_word: str = "lakh", crore_word: str = "crore") -> str:
    """'10,000' → '10000'; Indian grouping of a lakh or more → '1 lakh 50000' ('1,50,000'), so both front ends say
    it the Indian way instead of 'one hundred fifty thousand' (or 'ten, zero zero zero')."""
    n = int(m.group(0).replace(",", ""))
    if n < 100_000:
        return str(n)
    parts = []
    crore, rest = divmod(n, 10_000_000)
    lakh, rest = divmod(rest, 100_000)
    if crore:
        parts.append(f"{crore} {crore_word}")
    if lakh:
        parts.append(f"{lakh} {lakh_word}")
    if rest:
        parts.append(str(rest))
    return " ".join(parts)


# ---------- English and romanised Hinglish (misaki) ----------

_EN_MONEY = re.compile(
    rf"(?:₹|\bRs\.?|\bINR)\s?({_NUM})(?:\s?(lakh|lac|crore|cr|k)\b)?(?:\s?(?:rupees|rupaye|rs\.?)\b)?",
    re.IGNORECASE,
)
_EN_UNITS = {
    "km": "kilometres",
    "kms": "kilometres",
    "kg": "kilos",
    "kgs": "kilos",
    "cm": "centimetres",
    "mm": "millimetres",
    "ml": "millilitres",
    "gb": "gigabytes",
    "mb": "megabytes",
    "hrs": "hours",
    "hr": "hours",
    "mins": "minutes",
    "min": "minutes",
    "secs": "seconds",
}
_EN_UNIT = re.compile(r"(\d)\s?(" + "|".join(sorted(_EN_UNITS, key=len, reverse=True)) + r")\b", re.IGNORECASE)
_EN_FRACTIONS = {"1/2": "half", "1/4": "a quarter", "3/4": "three quarters", "1/3": "a third", "2/3": "two thirds"}
_FRACTION = re.compile(r"(?<![\d/])([123])/([234])(?![\d/])")
_CLOCK = re.compile(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])")
_HASH_NUM = re.compile(r"#(\d)")


def _en_money(m: re.Match) -> str:
    amount, scale = m.group(1), (m.group(2) or "").lower()
    scale = {"lac": "lakh", "cr": "crore", "k": "thousand"}.get(scale, scale)
    one = amount == "1" and not scale
    return f"{amount}{' ' + scale if scale else ''} {'rupee' if one else 'rupees'}"


def _en_clock(m: re.Match) -> str:
    h, mm = m.group(1), m.group(2)
    if mm == "00":
        return f"{int(h)} o'clock"
    return f"{int(h)} {'oh ' + mm[1] if mm[0] == '0' else mm}"


def _en(text: str) -> str:
    text = _EN_MONEY.sub(_en_money, text)
    text = _PHONE.sub(lambda m: _digits_one_by_one(m, "plus"), text)
    text = _GROUPED.sub(_ungroup, text)
    # "10:00 AM" → "10 AM": an "o'clock" before AM/PM sounds odd
    text = re.sub(r"\b([01]?\d|2[0-3]):00(?=\s?(?:[ap]\.?m\b))", r"\1", text, flags=re.IGNORECASE)
    text = _CLOCK.sub(_en_clock, text)
    text = _FRACTION.sub(lambda m: _EN_FRACTIONS.get(m.group(0), m.group(0)), text)
    text = _EN_UNIT.sub(lambda m: f"{m.group(1)} {_EN_UNITS[m.group(2).lower()]}", text)
    return _HASH_NUM.sub(r"number \1", text)


# ---------- Devanagari Hindi (espeak-ng) ----------

_HI_MONEY = re.compile(rf"(?:₹|\bRs\.?|\bINR)\s?({_NUM})(\s?(?:लाख|करोड़|हज़ार|हजार))?(\s?(?:रुपये|रुपए|रुपया))?")
_HI_UNITS = {
    "km": "किलोमीटर",
    "kg": "किलो",
    "cm": "सेंटीमीटर",
    "mm": "मिलीमीटर",
    "ml": "मिलीलीटर",
    "gb": "जीबी",
    "mb": "एमबी",
    "hrs": "घंटे",
    "mins": "मिनट",
    "min": "मिनट",
}
_HI_UNIT = re.compile(r"(\d)\s?(" + "|".join(sorted(_HI_UNITS, key=len, reverse=True)) + r")\b", re.IGNORECASE)
_HI_FRACTIONS = {"1/2": "आधा", "1/4": "एक चौथाई", "3/4": "तीन चौथाई", "1/3": "एक तिहाई", "2/3": "दो तिहाई"}
_HI_DECIMAL = re.compile(r"(?<![\d.])(\d+)\.(\d+)(?![\d.])")
_HI_HALVES = {"1.5": "डेढ़", "2.5": "ढाई"}


def _hi_money(m: re.Match) -> str:
    return f"{m.group(1)}{m.group(2) or ''} रुपये"


def _hi_decimal(m: re.Match) -> str:
    whole = m.group(0)
    if whole in _HI_HALVES:
        return _HI_HALVES[whole]
    return f"{m.group(1)} दशमलव {' '.join(m.group(2))}"


_HI_CLOCK = re.compile(_CLOCK.pattern + r"(\s?बजे)?")


def _hi_clock(m: re.Match) -> str:
    """'10:30 बजे' → '10 बजकर 30 मिनट' (no second बजे); '9:00 बजे' → '9 बजे'."""
    h, mm, baje = int(m.group(1)), m.group(2), m.group(3) or ""
    return f"{h}{baje}" if mm == "00" else f"{h} बजकर {int(mm)} मिनट"


def _hi(text: str) -> str:
    text = _HI_MONEY.sub(_hi_money, text)
    text = _PHONE.sub(lambda m: _digits_one_by_one(m, "प्लस"), text)
    text = _GROUPED.sub(lambda m: _ungroup(m, "लाख", "करोड़"), text)
    text = _HI_CLOCK.sub(_hi_clock, text)
    text = _FRACTION.sub(lambda m: _HI_FRACTIONS.get(m.group(0), m.group(0)), text)
    text = _HI_DECIMAL.sub(_hi_decimal, text)
    text = _HI_UNIT.sub(lambda m: f"{m.group(1)} {_HI_UNITS[m.group(2).lower()]}", text)
    return _HASH_NUM.sub(r"नंबर \1", text)


_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\U00002600-\U000027bf\U0001f900-\U0001f9ff\U0000fe0f\U0000200d\U00002b50\U00002b55"
    "\U0001f1e6-\U0001f1ff]+"
)


def strip_emoji(text: str) -> str:
    """Text without emoji (and the joiners and variation selectors that build them)."""
    return _EMOJI.sub("", text)


def normalize_for_tts(text: str) -> str:
    """The words TTS should say for `text`: Devanagari text gets Hindi readings, everything else English ones."""
    if not any(c.isdigit() or c in "₹#/" for c in text) and "Rs" not in text and "INR" not in text:
        return text
    return _hi(text) if has_devanagari(text) else _en(text)
