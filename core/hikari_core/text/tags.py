"""Streaming parser for the inline cue tags the system prompt asks the LLM to write.

    [joy]  [teasing:0.8]   → avatar.emotion (any protocol Emotion, optional intensity 0..1)
    <wave> <nod>           → avatar.gesture (any protocol GestureTag)

Either bracket style is accepted for either kind; unknown tags are dropped. Model "thinking"
blocks (<think>…</think>) and *stage directions* are removed so they're never spoken or shown,
while inline *emphasis* keeps its words (dropping only the asterisks) and `*` between digits
is left alone. Tags may arrive split across LLM tokens, so text after an unclosed `[`, `<` or
`*` is held back until it closes (or grows too long to be a tag, in which case it's passed
through as text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import get_args

from ..protocol import Emotion, GestureTag

EMOTIONS: frozenset[str] = frozenset(get_args(Emotion.model_fields["root"].annotation))
GESTURES: frozenset[str] = frozenset(get_args(GestureTag.model_fields["root"].annotation))

# A tag is a short run of words in brackets ("[joy]", "[shy:0.6]", "[Mischievous smile]", "<twirls hair>").
_TAG = re.compile(r"^[\[<]\s*([a-z][a-z _'-]*?)\s*(?::\s*([0-9]*\.?[0-9]+))?\s*[\]>]$", re.IGNORECASE)
# Words small models use instead of the protocol names (checked word by word when the tag isn't exact).
ALIASES = {
    "happy": "joy",
    "smile": "joy",
    "smiles": "joy",
    "smiling": "joy",
    "excited": "joy",
    "cheerful": "joy",
    "playful": "fun",
    "giggle": "laugh",
    "giggles": "laugh",
    "laughs": "laugh",
    "laughing": "laugh",
    "chuckles": "laugh",
    "sad": "sorrow",
    "upset": "sorrow",
    "mad": "angry",
    "annoyed": "angry",
    "shocked": "surprised",
    "gasp": "surprised",
    "gasps": "surprised",
    "blush": "shy",
    "blushes": "shy",
    "blushing": "shy",
    "embarrassed": "shy",
    "tired": "sleepy",
    "yawn": "sleepy",
    "yawns": "sleepy",
    "hmm": "thinking",
    "ponders": "thinking",
    "mischievous": "teasing",
    "smirk": "teasing",
    "smirks": "teasing",
    "wink": "teasing",
    "winks": "teasing",
    "waves": "wave",
    "nods": "nod",
    "shrugs": "shrug",
    "bows": "bow",
    "claps": "clap",
    "points": "point",
    "pouts": "pout",
    "tilts": "head_tilt",
}
MAX_TAG = 32
MAX_ACTION = 80

# 3rd-person action verbs from ALIASES plus common stage-direction verbs. Emotion adjectives in
# ALIASES (e.g. "happy", "sad", "tired") are excluded so spoken emphasis like "I'm *happy*" stays intact.
_ACTION_VERBS = frozenset(
    "smiles giggles laughs chuckles gasps blushes yawns ponders smirks winks waves nods shrugs "
    "bows claps points pouts tilts sighs grins frowns scowls glares stares glances peeks blinks "
    "squints twirls whispers mutters murmurs mumbles shivers trembles flinches snickers snorts "
    "groans moans squeals pats taps scratches wipes exhales inhales sniffs sniffles sobs weeps "
    "sips facepalms salutes curtsies fidgets sways tuts scoffs nuzzles wrinkles cocks snuggles "
    "cuddles stretches rubs leans crosses folds adjusts pauses hesitates coughs hums beams curls "
    "slumps flops startles perks brightens tucks wiggles dances spins hops flips strokes narrows "
    "widens sings wags".split()
)
# Bare/participle action words treated as stage directions when opening a sentence (or modified by a manner adverb).
_OPENING_SINGLE_ACTIONS = frozenset(
    "smile smiling giggle giggling laugh laughing chuckle chuckling gasp gasping blush blushing "
    "yawn yawning ponder pondering smirk smirking wink winking wave waving nod nodding shrug shrugging "
    "bow bowing clap clapping pout pouting tilt tilting sigh sighing grin grinning frown frowning "
    "scowl scowling glare glaring stare staring glance glancing peek peeking blink blinking squint "
    "squinting twirl twirling whisper whispering mutter muttering murmur murmuring mumble mumbling "
    "shiver shivering tremble trembling flinch flinching snicker snickering snort snorting groan "
    "groaning moan moaning squeal squealing exhale exhaling inhale inhaling sniff sniffing sniffle "
    "sniffling sob sobbing weep weeping sip sipping facepalm facepalming salute saluting curtsy "
    "curtsying fidget fidgeting sway swaying nuzzle nuzzling stretch stretching rub rubbing lean "
    "leaning cross crossing fold folding adjust adjusting pause pausing hesitate hesitating cough "
    "coughing hum humming beam beaming sing singing wag wagging thinking teasing excited "
    "muskurati muskurate hansti haste hasti sharmati sharmate sochti sochte gati "
    "हँसती हँसते मुस्कुराती मुस्कुराते शर्माती सोचती गाती".split()
)
# General verbs treated as stage directions at sentence start only when followed by another word (e.g. *looks away*).
_OPENING_PHRASE_VERBS = frozenset(
    "looks looking takes taking gives giving rolls rolling clears clearing covers covering holds "
    "holding drops dropping lowers lowering lifts lifting turns turning steps stepping walks walking "
    "sits sitting stands standing jumps jumping opens opening closes closing checks checking fixes "
    "fixing hides hiding places placing sets setting puts putting lets letting bites biting licks "
    "licking drinks drinking eats eating picks picking snaps snapping whistles whistling bounces "
    "bouncing cries crying melts melting freezes freezing softens softening tenses tensing relaxes "
    "relaxing raises raising shakes shaking hugs hugging kisses kissing".split()
)
_MID_PHRASE_VERBS = frozenset(
    "raises shakes covers rolls clears hugs steps turns bites drops lowers lifts snaps".split()
)
_MID_PARTICIPLE_ACTIONS = frozenset(
    "smiling giggling laughing chuckling gasping blushing yawning pondering smirking winking "
    "waving nodding shrugging bowing clapping pouting tilting sighing grinning frowning scowling "
    "glaring staring glancing peeking blinking squinting twirling whispering muttering murmuring "
    "mumbling shivering trembling flinching snickering snorting groaning moaning squealing "
    "exhaling inhaling sniffing sniffling sobbing weeping facepalming saluting curtsying "
    "fidgeting swaying nuzzling".split()
)
_MANNER_ADVERBS = frozenset(
    "softly gently quietly shyly playfully nervously happily excitedly sheepishly mischievously slowly "
    "quickly suddenly dramatically awkwardly casually thoughtfully warmly brightly sleepily tiredly sadly "
    "angrily politely hesitantly sweetly fondly teasingly innocently faintly weakly deeply briefly lightly "
    "barely".split()
)
_ACTION_BIGRAMS = frozenset(
    {
        ("looks", "away"),
        ("looks", "down"),
        ("looks", "up"),
        ("looks", "around"),
        ("looks", "back"),
        ("looks", "over"),
        ("looks", "aside"),
        ("looks", "at"),
        ("looks", "out"),
        ("looks", "shy"),
        ("looks", "surprised"),
        ("looks", "confused"),
        ("looks", "sheepish"),
        ("looks", "thoughtful"),
        ("looks", "embarrassed"),
        ("rolls", "eyes"),
        ("clears", "throat"),
        ("shakes", "head"),
        ("raises", "eyebrow"),
        ("raises", "eyebrows"),
        ("raises", "hand"),
        ("raises", "hands"),
        ("covers", "face"),
        ("covers", "mouth"),
        ("covers", "eyes"),
        ("bites", "lip"),
        ("hugs", "you"),
        ("hugs", "self"),
        ("turns", "away"),
        ("steps", "back"),
        ("steps", "closer"),
        ("sits", "down"),
        ("stands", "up"),
        ("snaps", "fingers"),
        ("drops", "jaw"),
    }
)


def _is_stage_direction(span: str, opens_sentence: bool) -> bool:
    words = [w.strip(".,!?;:\"'()[]") for w in span.lower().split()]
    words = [w for w in words if w]
    if not words:
        return False
    if "_".join(words) in GESTURES and (opens_sentence or len(words) >= 2):
        return True
    first = words[0]
    if first in _ACTION_VERBS:
        return True
    if not span.rstrip().endswith(("?", "!")):
        if first in _MID_PARTICIPLE_ACTIONS:
            return True
        if len(words) >= 2 and first in _MID_PHRASE_VERBS:
            return True
    if (
        first in _MANNER_ADVERBS
        and len(words) >= 2
        and words[1] in (_ACTION_VERBS | _OPENING_SINGLE_ACTIONS | _OPENING_PHRASE_VERBS)
    ):
        return True
    if len(words) >= 2 and (
        (first, words[1]) in _ACTION_BIGRAMS
        or (first in _OPENING_SINGLE_ACTIONS and words[1] in _MANNER_ADVERBS)
        or (first == "takes" and any(w in words[1:] for w in ("breath", "sip", "step", "peek", "bow")))
    ):
        return True
    if opens_sentence and not span.rstrip().endswith(("?", "!")):
        if first in _OPENING_SINGLE_ACTIONS or (len(words) >= 2 and "[" not in span and "<" not in span):
            return True
    return False


@dataclass(frozen=True)
class Cue:
    kind: str  # "emotion" | "gesture"
    name: str
    intensity: float | None = None


def parse_tag(tag: str) -> Cue | None:
    m = _TAG.match(tag)
    if not m:
        return None
    words = re.split(r"[\s_-]+", m.group(1).lower().strip())
    value = float(m.group(2)) if m.group(2) else None
    if value is not None:
        value = max(0.0, min(1.0, value))
    for name in ["_".join(words), *words, *(ALIASES.get(w, "") for w in words)]:
        if name in EMOTIONS:
            return Cue("emotion", name, value)
        if name in GESTURES:
            return Cue("gesture", name, value)
    return None


class TagParser:
    """feed(delta) → list of str (clean text) and Cue items, in order."""

    def __init__(self) -> None:
        self.pending = ""
        self.in_think = False
        self._sentence_start = True
        self._prev_char = ""
        self._prev_non_space = ""

    def feed(self, delta: str) -> list[str | Cue]:
        self.pending += delta
        return self._drain(final=False)

    def flush(self) -> list[str | Cue]:
        return self._drain(final=True)

    def _advance_text(self, chunk: str) -> None:
        for ch in chunk:
            self._prev_char = ch
            if ch == "\n":
                self._prev_non_space = ""
                self._sentence_start = True
            elif ch in ".!?…।॥":
                self._prev_non_space = ch
                self._sentence_start = True
            elif ch in " \t\r":
                pass
            elif ch in "\"'”’)]":
                self._prev_non_space = ch
            else:
                self._prev_non_space = ch
                self._sentence_start = False

    def _break_word(self) -> None:
        self._prev_char = ""
        self._prev_non_space = ""

    def _arithmetic_star(self, s: str, i: int, final: bool) -> str:
        """Classify `*` at s[i] as 'keep' (between digits), 'wait' (need more stream), or 'no'."""
        left_digit = self._prev_char.isdigit() or (self._prev_char in (" ", "\t") and self._prev_non_space.isdigit())
        if not left_digit:
            return "no"
        k = i + 1
        while k < len(s) and s[k] in (" ", "\t"):
            k += 1
        spaces = k - (i + 1)
        if spaces >= MAX_ACTION:
            return "no"
        if k == len(s):
            return "wait" if not final else "no"
        return "keep" if s[k].isdigit() else "no"

    def _drain(self, final: bool) -> list[str | Cue]:
        out: list[str | Cue] = []
        s = self.pending
        text = ""
        i = 0
        while i < len(s):
            if self.in_think:
                end = s.find("</think>", i)
                if end < 0:
                    # keep a possible partial "</think" at the end
                    i = max(i, len(s) - len("</think>"))
                    break
                self.in_think = False
                self._break_word()
                i = end + len("</think>")
                continue
            ch = s[i]
            if ch in "[<":
                if s.startswith("<think>", i):
                    self.in_think = True
                    self._break_word()
                    i += len("<think>")
                    continue
                close = "]" if ch == "[" else ">"
                end = s.find(close, i + 1)
                if end < 0:
                    if len(s) - i <= max(MAX_TAG, len("<think>")) and not final:
                        break  # wait for the rest of the tag
                    text += ch
                    self._advance_text(ch)
                    i += 1
                    continue
                tag = s[i : end + 1]
                if end - i > MAX_TAG:
                    text += ch
                    self._advance_text(ch)
                    i += 1
                    continue
                cue = parse_tag(tag)
                if cue:
                    if text:
                        out.append(text)
                        text = ""
                    out.append(cue)
                    self._break_word()
                elif tag.lower().startswith(("</", "<|", "[/")) or _TAG.match(tag):
                    self._break_word()  # unknown word tag ("[sighs]", "<twirls hair>") or stray closing tag: drop it
                else:
                    text += tag  # brackets that aren't a tag, e.g. "[1, 2]" or "a < b > c" → keep
                    self._advance_text(tag)
                i = end + 1
                continue
            if ch == "*":
                arith = self._arithmetic_star(s, i, final)
                if arith == "wait":
                    break
                if arith == "keep":
                    text += ch
                    self._advance_text(ch)
                    i += 1
                    continue
                end = s.find("*", i + 1)
                if end < 0:
                    if len(s) - i <= MAX_ACTION and "\n" not in s[i:] and not final:
                        break
                    self._break_word()
                    i += 1  # unmatched asterisk: drop just the asterisk
                    continue
                if end - i <= MAX_ACTION and "\n" not in s[i:end]:
                    span = s[i + 1 : end]
                    if span and not _is_stage_direction(span, self._sentence_start):
                        s = s[:i] + span + s[end + 1 :]
                        continue
                    self._break_word()
                    i = end + 1
                    continue
                self._break_word()
                i += 1
                continue
            text += ch
            self._advance_text(ch)
            i += 1
        self.pending = s[i:] if not final else ""
        if final:
            self.in_think = False
            self._sentence_start = True
            self._break_word()
        if text:
            out.append(text)
        return out
