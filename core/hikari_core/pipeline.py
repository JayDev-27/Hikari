"""One conversation turn: (STT →) LLM stream → cue tags + sentence split → TTS → protocol events.

The LLM keeps streaming while earlier sentences are synthesised, so the first audio goes out as soon
as the first sentence is complete. Cue tags become avatar.emotion / avatar.gesture events tied to
the tts.chunk `seq` of the sentence they appear in.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import numpy as np

from .audio import encode_pcm16, trim_silence
from .engines import Engines
from .engines.llm import LLMError
from .mood import MoodEngine, infer_emotion
from .prompt import fit_history
from .text.language import guess_language, has_devanagari
from .text.normalize import normalize_for_tts, strip_emoji
from .text.sentences import SentenceSplitter
from .text.tags import Cue, TagParser
from .tools import Detected

log = logging.getLogger("hikari.turn")

Emit = Callable[..., Awaitable[None]]
PRIME_WAIT_S = 10.0  # longest a turn waits for the character's prompt priming (a full cache miss takes ~6 s)
LANGUAGE_HINTS = {
    # Only for a character whose default language is Hindi or Hinglish: without it she answers an English turn in
    # that language ("Arre haan! I'll set a reminder").
    "en": "Reply in English only, including your opening reaction: no Hindi or Hinglish words.",
    "hi": "Reply in Hindi, in Devanagari script.",
    # Typed Hinglish is romanised: answer in kind.
    "hinglish": "Reply in Hinglish: romanised Hindi mixed with English, in Latin letters.",
    # Spoken Hinglish comes from Hima-ASR in Devanagari with English words in Latin letters. Answer the same way:
    # Kokoro's Hindi voice reads Devanagari properly, while romanised Hindi would go through its English voice.
    "hinglish-devanagari": "Reply in Hinglish: Hindi in Devanagari script, with English words in Latin letters.",
}


def memory_note(remembered: list[str]) -> str:
    lines = "\n".join(f"- {m}" for m in remembered)
    return f"(Things you remember from earlier conversations, use them only if they fit naturally:\n{lines})"


def language_hint(language: str, user_text: str, default_language: str | None = None) -> str | None:
    if language == "en" and (default_language not in ("hi", "hinglish") or len(user_text.split()) < 3):
        # Nothing pulls an English turn away from English, or it is too short to call ("hmm", "ok"): an unclear turn
        # is the character's default language to decide (prompt.LANGUAGE_RULES).
        return None
    if language == "hinglish" and has_devanagari(user_text):
        return LANGUAGE_HINTS["hinglish-devanagari"]
    return LANGUAGE_HINTS.get(language)


# Private-use code points mark where a cue sits inside the text stream, so the cue stays attached to
# the right sentence and character offset through sentence splitting.
_MARK_BASE = 0xE000
_SPACES = re.compile(r" {2,}")
# A comma left before end punctuation: "at 3 a.m., [name]." with the unknown tag dropped reads "at 3 a.m., ."
_ORPHAN_COMMA = re.compile(r",\s*(?=[.!?…])")
_TRAILING_COMMA = re.compile(r",\s*$")
_MARK = re.compile("[-]")


@dataclass
class Spoken:
    seq: int
    text: str
    duration_ms: float


@dataclass
class TurnResult:
    user: str | None = None
    spoken: list[Spoken] = field(default_factory=list)
    complete: bool = False


def heard_text(spoken: list[Spoken], played_until_seq: int | None, played_ms: float | None) -> str:
    """What the user actually heard before a barge-in (whole sentences + the heard part of the last)."""
    if played_until_seq is None:
        return " ".join(s.text for s in spoken)
    parts = [s.text for s in spoken if s.seq < played_until_seq]
    cur = next((s for s in spoken if s.seq == played_until_seq), None)
    if cur and played_ms and cur.duration_ms > 0:
        words = cur.text.split()
        n = round(len(words) * min(1.0, played_ms / cur.duration_ms))
        if n:
            parts.append(" ".join(words[:n]) + ("…" if n < len(words) else ""))
    return " ".join(parts)


def _gesture_at_ms(phonemes: list[dict], duration_ms: float, ratio: float) -> float:
    voiced = [p for p in phonemes if p["p"] not in ("sil", "br")]
    if voiced:
        a, b = voiced[0]["start"], voiced[-1]["end"]
    else:
        a, b = 0.0, duration_ms
    return round(a + (b - a) * ratio, 1)


class Turn:
    def __init__(
        self,
        engines: Engines,
        emit: Emit,
        turn_id: str,
        messages: list[dict[str, str]],
        context_budget: int | None = None,
        llm_ready: asyncio.Future | None = None,
        recall: Callable[[str], list[str]] | None = None,
        mood: tuple[MoodEngine, str] | None = None,
        actions: Callable[[str, str], Awaitable[Detected]] | None = None,
        voice: str | None = None,
        default_language: str | None = None,
        conversation_language: str | None = None,
        reply_language: str = "auto",
        announcement: str | None = None,
    ) -> None:
        self.engines = engines
        self.emit = emit  # emit(type, payload) for this turn
        self.turn_id = turn_id
        self.messages = messages  # system + history; the user message is appended here
        self.context_budget = context_budget  # prompt tokens allowed; the oldest history is dropped to fit
        self.llm_ready = llm_ready  # the prompt-priming task to wait for before the LLM request (STT runs meanwhile)
        # recall(user_text) → long-term memories that may matter for this message (memory/store.py search)
        self.recall = recall
        self.reply_language = reply_language
        self.announcement = announcement
        # (engine, character id): her mood colours the reply and is moved by what's said (mood.py)
        self.mood = mood
        # actions(user_text) → notes about the tool calls it asked for (tools.py; the hub sends tool.request)
        self.actions = actions
        # the selected character's pack voice (server.py Character.voice_id); None = engine default per language
        self.voice = voice
        # the character's default language (character.json): decides whether an English turn needs a reminder
        self.default_language = default_language
        # set for her own turns (timers, check-ins): the language to keep, since their text is an instruction
        self.conversation_language = conversation_language
        self.result = TurnResult()
        self.t0 = time.monotonic()

    def _ms(self) -> float:
        return round((time.monotonic() - self.t0) * 1000, 1)

    async def run_audio(self, samples: np.ndarray, rate: int, reason: str) -> TurnResult:
        await self.emit("turn.start", {"reason": reason})
        await self.emit("latency.mark", {"stage": "eos", "ms": 0})
        await self.emit("state", {"state": "thinking"})
        if self.engines.stt is None:
            await self._fail(
                "stt_unavailable",
                "speech-to-text isn't installed: run `uv sync --extra speech` and scripts/fetch_models.py",
            )
            return self.result
        try:
            tr = await asyncio.to_thread(self.engines.stt.transcribe, samples, rate)
        except Exception as e:  # noqa: BLE001 — any engine failure ends the turn cleanly
            log.exception("stt failed")
            await self._fail("stt_failed", str(e))
            return self.result
        if not tr.text.strip():
            log.info("[%s] no speech recognised", self.turn_id)
            await self.emit("turn.end", {"reason": "cancelled"})
            await self.emit("state", {"state": "idle"})
            return self.result
        payload = {"text": tr.text, "language": tr.language}
        if tr.confidence is not None:
            payload["confidence"] = tr.confidence
        await self.emit("stt.final", payload)
        await self.emit("latency.mark", {"stage": "stt_final", "ms": self._ms()})
        log.info("[%s] heard (%s): %s", self.turn_id, tr.language, tr.text)
        # The STT engine knows the language better than a script count (Hima tags "मुझे reminder चाहिए" Hinglish).
        return await self.respond(tr.text, tr.language if tr.language != "unknown" else None)

    async def run_text(self, text: str) -> TurnResult:
        await self.emit("turn.start", {"reason": "text"})
        await self.emit("state", {"state": "thinking"})
        return await self.respond(text)

    async def respond(self, user_text: str, language: str | None = None) -> TurnResult:
        self.result.user = user_text
        user_lang = self.reply_language if self.reply_language != "auto" else language or guess_language(user_text)
        # Small local models drift into English; a per-request reminder (not stored in history) keeps
        # the reply in the user's language.
        # A turn she starts herself (a timer, a check-in) carries an English instruction, not the user's words: its
        # language is the conversation's (server: the language the user last spoke), never guessed from the instruction.
        # A settings-forced English reply (reply_language="en") overrides both.
        if self.reply_language == "en":
            hint = "Reply in English."
        else:
            hint_lang = self.conversation_language or user_lang
            hint = language_hint(hint_lang, user_text, self.default_language)
        notes = [f"({hint})"] if hint else []
        # Remembered things go with this message only, like the hint: never into the cached system prompt or the
        # history, so the prompt prefix the LLM has cached stays the same (prompt.cache_window).
        if self.mood is not None:
            engine, char_id = self.mood
            engine.heard(char_id, user_text)
            if note := engine.note(char_id):
                notes.append(note)
        direct = self.announcement
        if self.actions is not None and not direct:
            try:
                outcome = await self.actions(user_text, user_lang)
                direct = outcome.reply
                notes.extend(outcome.notes)
            except Exception:  # noqa: BLE001 — a tool problem must never cost the reply
                log.exception("[%s] tool detection failed", self.turn_id)
        remembered = await asyncio.to_thread(self.recall, user_text) if self.recall and not direct else []
        if remembered:
            notes.insert(0, memory_note(remembered))
        content = "\n\n".join([user_text, *notes])
        system, history = self.messages[:1], self.messages[1:]
        if self.context_budget is not None and system:
            kept = fit_history(system[0]["content"], history, content, self.context_budget)
            if len(kept) < len(history):
                log.info("[%s] dropped %d old messages to fit the context", self.turn_id, len(history) - len(kept))
            history = kept
        messages = [*system, *history, {"role": "user", "content": content}]
        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        cues: list[Cue] = []

        async def produce() -> None:
            tags = TagParser()
            splitter = SentenceSplitter()
            first = True
            spaced = [False]  # the text sent so far ends with a space
            held = [""]  # a trailing comma held back until the next text shows it isn't left dangling

            async def handle(items: list[str | Cue], final: bool = False) -> None:
                for item in items:
                    if isinstance(item, Cue):
                        cues.append(item)
                        piece = chr(_MARK_BASE + len(cues) - 1)
                    else:
                        # Small models add emoji despite the prompt: TTS can't say them and captions show what's said.
                        piece = item = _ORPHAN_COMMA.sub("", _SPACES.sub(" ", strip_emoji(item)))
                        if held[0] and not item.strip() and not final:
                            held[0] += item  # spaces after a held comma wait with it
                            continue
                        if held[0] and item.strip():
                            if item.lstrip()[:1] not in (".", "!", "?", "…"):  # not dangling after all
                                gap = " " if held[0] != "," and not item.startswith(" ") else ""
                                item = "," + gap + item
                            held[0] = ""
                            piece = item
                        if not final and (m := _TRAILING_COMMA.search(item)):
                            held[0] = m.group(0)  # "," or ", "
                            piece = item = item[: m.start()]
                        # A dropped tag or emoji between two spaces ("got it! [joy] Just") would leave a double space.
                        if item.startswith(" ") and spaced[0]:
                            piece = item = item.lstrip(" ")
                        if not item:
                            continue
                        spaced[0] = item.endswith(" ")
                        provider = "local" if direct else self.engines.llm.name
                        await self.emit("llm.token", {"delta": item, "provider": provider})
                    for s in splitter.feed(piece):
                        await sentences.put(s)

            if direct:
                # No model inference. Keep captions, cue placement, interruption and playback identical.
                try:
                    await handle([direct], final=True)
                    for s in splitter.flush():
                        await sentences.put(s)
                finally:
                    await sentences.put(None)
                return
            if self.llm_ready is not None and not self.llm_ready.done():
                # The character's system prompt is still being primed into the LLM's cache: let that finish rather
                # than send a second, competing request that would pay for the whole prompt anyway. asyncio.wait
                # neither raises if priming fails or is replaced nor cancels it; it gives up after PRIME_WAIT_S.
                await asyncio.wait({self.llm_ready}, timeout=PRIME_WAIT_S)
            try:
                async for delta in self.engines.llm.stream(messages):
                    if first:
                        first = False
                        await self.emit("latency.mark", {"stage": "llm_first_token", "ms": self._ms()})
                    await handle(tags.feed(delta))
                await handle(tags.flush())
                if held[0]:  # the reply ended on a comma: say it as written
                    held[0], last = "", held[0]
                    await handle([last], final=True)
                for s in splitter.flush():
                    await sentences.put(s)
            finally:
                await sentences.put(None)

        async def consume() -> None:
            seq = 0
            carried: list[Cue] = []
            felt = False  # an emotion was shown in this reply (the model's own cue, or one inferred)
            while (raw := await sentences.get()) is not None:
                text, placed = self._place_cues(raw, cues)
                if not text:
                    carried += [c for c, _ in placed]
                    continue
                if any(c.kind == "emotion" for c, _ in placed + [(c, 0) for c in carried]):
                    felt = True
                elif not felt and (guess := infer_emotion(text, user_text)) is not None:
                    # The model forgot the cue tags: her face still reacts to what she's saying, gently.
                    felt = True
                    placed = [(Cue("emotion", guess[0], guess[1]), 0.0), *placed]
                # She is captioned with what she wrote and spoken with what TTS reads correctly ("₹500" → "500 rupees").
                speech = await asyncio.to_thread(
                    self.engines.tts.synthesize, normalize_for_tts(text), user_lang, self.voice
                )
                if len(speech.samples) == 0:
                    continue
                speech.samples, speech.phonemes = trim_silence(speech.samples, speech.rate, speech.phonemes)
                duration_ms = round(len(speech.samples) / speech.rate * 1000, 1)
                for cue, ratio in [(c, 0.0) for c in carried] + placed:
                    await self._emit_cue(cue, seq, _gesture_at_ms(speech.phonemes, duration_ms, ratio))
                carried = []
                if seq == 0:
                    await self.emit("state", {"state": "speaking"})
                # Recorded before sending: a barge-in can land while the chunk is on its way.
                self.result.spoken.append(Spoken(seq, text, duration_ms))
                await self.emit(
                    "tts.chunk",
                    {
                        "seq": seq,
                        "sampleRate": speech.rate,
                        "encoding": "pcm_s16le",
                        "pcm": encode_pcm16(speech.samples),
                        "durationMs": duration_ms,
                        "text": text,
                        "language": speech.language,
                        "phonemes": speech.phonemes,
                        "phonemeSource": speech.phoneme_source,
                    },
                )
                if seq == 0:
                    await self.emit("latency.mark", {"stage": "tts_first_chunk", "ms": self._ms()})
                seq += 1
            if carried and self.result.spoken:  # cues after the last words: at the end of the last chunk
                last = self.result.spoken[-1]
                for cue in carried:
                    await self._emit_cue(cue, last.seq, last.duration_ms)

        producer = asyncio.create_task(produce())
        try:
            await consume()
            await producer
        except LLMError as e:
            log.error("[%s] llm: %s", self.turn_id, e)
            await self._fail("llm_failed", str(e))
            return self.result
        except Exception as e:  # noqa: BLE001
            log.exception("[%s] turn failed", self.turn_id)
            await self._fail("turn_failed", str(e))
            return self.result
        finally:
            producer.cancel()
        self.result.complete = True
        await self.emit("tts.end", {"reason": "complete"})
        await self.emit("state", {"state": "idle"})
        log.info("[%s] said: %s", self.turn_id, " ".join(s.text for s in self.result.spoken))
        return self.result

    @staticmethod
    def _place_cues(raw: str, cues: list[Cue]) -> tuple[str, list[tuple[Cue, float]]]:
        """Strip cue markers from a sentence; return clean text and (cue, position 0..1) pairs."""
        placed: list[tuple[int, Cue]] = []
        clean: list[str] = []
        for ch in raw:
            if _MARK.match(ch):
                placed.append((len("".join(clean)), cues[ord(ch) - _MARK_BASE]))
            else:
                clean.append(ch)
        text = "".join(clean)
        lead = len(text) - len(text.lstrip())
        text_norm = " ".join(text.split())
        n = max(1, len(text_norm))
        return text_norm, [(c, min(1.0, max(0, pos - lead) / n)) for pos, c in placed]

    async def _emit_cue(self, cue: Cue, seq: int, at_ms: float) -> None:
        if cue.kind == "emotion":
            intensity = 0.7 if cue.intensity is None else cue.intensity  # an explicit [joy:0] stays 0
            payload = {"name": cue.name, "intensity": intensity, "seq": seq}
            if self.mood is not None:
                engine, char_id = self.mood
                engine.felt(char_id, cue.name, intensity)
                payload = engine.colour(char_id, payload)
            await self.emit("avatar.emotion", payload)
        else:
            payload = {"tag": cue.name, "atMs": at_ms, "seq": seq}
            if cue.intensity is not None:
                payload["intensity"] = cue.intensity
            await self.emit("avatar.gesture", payload)

    async def _fail(self, code: str, message: str) -> None:
        await self.emit("error", {"code": code, "message": message, "recoverable": True})
        await self.emit("tts.end", {"reason": "error"})
        await self.emit("state", {"state": "idle"})
