"""FastAPI WebSocket server: ws://127.0.0.1:<port>/ws, protocol in packages/protocol.

One core serves one user: there is one active character, one conversation history per character,
and at most one running turn. Replies go to every `ui` client plus whoever started the turn, so the
protocol console can make the running app speak (same as the dev fake core).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace

import numpy as np
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from starlette.websockets import WebSocketState

from . import first_run, profiles
from .audio import STT_RATE, decode_pcm, resample
from .config import Config
from .engines import Engines, build
from .local_answers import answer
from .memory.extract import extract
from .memory.store import MemoryStore
from .mood import MoodEngine
from .pipeline import Turn, TurnResult, heard_text
from .proactive import POLL_S, Proactive, idle_seconds, instruction
from .prompt import cache_window, system_prompt
from .protocol import PAYLOADS, PROTOCOL_VERSION
from .replay import Recording, ReplayTurn
from .tools import Call, Detected, countdown_reply, detect, installed_apps, label, needs_app_lookup, open_app
from .turns import TurnDetector, build_detector_factory
from .voicelab import VoiceLab

log = logging.getLogger("hikari.core")

MAX_UTTERANCE_S = 60  # push-to-talk audio kept per utterance
MIN_UTTERANCE_S = 0.1
OPEN_MIC_GAP_S = 0.5  # the app streams open-mic audio every 20 ms; a longer gap means it stopped (mute, mode switch)
REST_AFTER_S = 2.0  # after her audio ends, the resting expression follows (the reply's last emotion holds till then)
REST_EVERY_S = 4.5  # refresh before the app's 5 s emotion hold runs out
REST_FOR_S = 15 * 60
PLAYBACK_LEAD_S = 0.03  # the app's scheduling lead for the first chunk of a run (apps/desktop/src/audio/playback.ts)


def envelope(type_: str, payload: dict, turn_id: str | None = None, reply_to: str | None = None) -> dict:
    env = {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload}
    if turn_id:
        env["turnId"] = turn_id
    if reply_to:
        env["replyTo"] = reply_to
    return env


def major(version: str) -> str:
    return str(version).split(".")[0]


@dataclass
class Client:
    ws: WebSocket
    role: str = "?"
    active_memory: bool = False
    displayed_memories: dict[str, int] = field(default_factory=dict)
    # Only the next reply on this same desktop connection can complete a reminder.
    pending_delay: tuple[str, float, str] | None = None
    audio: list[np.ndarray] = field(default_factory=list)
    audio_rate: int = 16000
    detector: TurnDetector | None = None  # always-listening turn-taking, created on the first open-mic chunk
    # The current open-mic utterance started while her audio was playing (likely her own voice coming back
    # through the mic). It only becomes a turn if the app confirmed an interruption with barge_in.
    utterance_during_playback: bool = False
    last_open_mic_at: float = 0.0  # monotonic time of the last open-mic chunk (the app streams 50 per second)
    listening_sent: bool = False  # we told the app "listening" for an utterance that hasn't ended yet
    mic_lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # detector feed (in a thread) vs reset
    carry_audio: np.ndarray | None = None  # a turn cut off too early (the user kept talking): joined to the next
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, env: dict) -> None:
        async with self.lock:
            with contextlib.suppress(Exception):  # a client that went away mid-send is cleaned up on disconnect
                await self.ws.send_text(json.dumps(env, ensure_ascii=False))


@dataclass
class Character:
    id: str = "hikari"
    display_name: str = "Hikari"
    persona: str = ""
    default_language: str | None = None
    voice_id: str | None = None  # pack voice (character.json "voice".voiceId); None = engine default


@dataclass
class _PendingConfirm:
    """One `act` call waiting for the app's yes/no (Hub.tool_calls).

    The app shows one dialog at a time and starts its 60 s countdown when a request reaches the
    front of its queue, so `deadline` restarts when the dialog ahead of this one is answered
    (Hub.on_tool_confirm) instead of running from spawn. Only later-spawned requests count as
    successors — spawn order is queue order — so an answer never extends a call the app is no
    longer showing (its answer was lost, or its queue was dropped on disconnect). `changed`
    wakes the waiter to re-read these fields.
    """

    changed: asyncio.Event = field(default_factory=asyncio.Event)
    seq: int = 0  # spawn order across all confirms; the app answers front-first, in this order
    answered: bool = False
    approved: bool = False
    deadline: float = 0.0  # monotonic seconds; once past, the request is expired for good


class Hub:
    def __init__(self, cfg: Config, engines: Engines, recording: Recording | None = None) -> None:
        self.cfg = cfg
        self.engines = engines
        self.ram = profiles.ram_bytes()
        self.profile = profiles.choose(cfg.profile, self.ram)
        profiles.apply(engines, self.profile)
        self.last_use = time.monotonic()
        self.unloaded = False
        self.recording = recording
        self.clients: dict[WebSocket, Client] = {}
        self.character = Character()
        self.history: dict[str, list[dict[str, str]]] = {}
        # First history message sent to the LLM, per character: the window is append-only from here so the prompt
        # prefix (and the LLM's prompt cache) survives from turn to turn (prompt.cache_window).
        self.window_anchor: dict[str, dict[str, str] | None] = {}
        self.turn_no = 0
        self.turn: Turn | ReplayTurn | None = None
        self.turn_task: asyncio.Task[TurnResult] | None = None
        if hasattr(engines.llm, "on_status"):  # the failover router reports provider changes to the Settings window
            engines.llm.on_status = self._provider_status
        self.turn_requester: Client | None = None
        self.mood = MoodEngine()
        self._rest_task: asyncio.Task | None = None
        # Agent tools (tools.py): calls waiting for the user's yes in the app, running timers, background tool work.
        self._confirms: dict[str, _PendingConfirm] = {}
        self._confirm_seq = 0
        self._timers: dict[str, asyncio.Task] = {}
        self._tool_tasks: set[asyncio.Task] = set()
        # She speaks first now and then (proactive.py): a welcome back, a check-in after a long quiet.
        self.proactive = Proactive(time.monotonic())
        self._proactive_task: asyncio.Task | None = None
        self.turn_char_id = self.character.id
        # The last turn that finished generating, with its assistant history entry. Its audio can still be playing
        # in the app, so a later barge_in trims that entry to what was heard. Cleared when the next turn starts.
        self.last_reply: tuple[str, Turn | ReplayTurn, dict | None] | None = None
        self.turn_lock = asyncio.Lock()
        self._prime_task: asyncio.Task | None = None
        # Audio of the running turn when it came from an open-mic pause (joined to what follows if the user goes on).
        self.turn_vad_audio: np.ndarray | None = None
        self.turn_capped = False  # the running turn was cut by the 60 s cap (the user may still be talking)
        # When her voice is audible in the app, mirrored from its playback queue (audio/playback.ts):
        # - `sched_until` follows the app's scheduling cursor. A chunk that arrives before the cursor is appended
        #   gaplessly; one that arrives after it starts a new run, scheduled 30 ms ahead (PLAYBACK_LEAD_S).
        # - Each run is audible from its scheduled start to its end, both shifted by the output latency. Runs are kept
        #   separately, because a new run can start while the previous run's tail is still in the output buffer.
        self.sched_until = 0.0
        self.audible: list[list[float]] = []  # [start, end] in monotonic s
        self.output_latency_s = cfg.output_latency_ms / 1000
        self.last_barge_in = 0.0
        # Silero + Smart Turn are only needed for open mic: loaded in the background warmup or on the first open-mic
        # chunk, never before the server accepts connections.
        self.make_detector: Callable[[], TurnDetector] | None = None
        self.heard_language: str | None = None  # language STT detected in the user's last turn
        # Long-term memory (memory/): exchanges wait in `memory_pending` (per character, with its display name) until
        # the conversation goes quiet, then one LLM pass turns them into memories (Hub.memory_when_idle).
        self.lab = VoiceLab(cfg.voice_db, engines.tts, self.publish_lab)
        self.memory = MemoryStore(cfg.memory_db, cfg.embed_model) if cfg.memory else None
        self.memory_pending: dict[str, tuple[str, list[dict[str, str]]]] = {}
        self._memory_task: asyncio.Task | None = None
        self._detector_lock = asyncio.Lock()

    def playing(self, at: float | None = None) -> bool:
        """Was her voice audible at monotonic time `at` (default: now)? Runs that ended over 10 s ago are forgotten,
        so a past moment (a speech onset, announced 250 ms after the fact) can still be checked."""
        now = time.monotonic()
        at = now if at is None else at
        self.audible = [run for run in self.audible if run[1] > now - 10]
        return any(start <= at < end for start, end in self.audible)

    def _queue_playback(self, duration_s: float) -> None:
        now = time.monotonic()
        if now >= self.sched_until or not self.audible:  # the app's queue ran dry: a new run, with a fresh lead
            start = now + PLAYBACK_LEAD_S
            self.sched_until = start + duration_s
            self.audible.append([start + self.output_latency_s, self.sched_until + self.output_latency_s])
        else:  # appended gaplessly to the current run
            self.sched_until += duration_s
            self.audible[-1][1] = self.sched_until + self.output_latency_s

    def _stop_playback(self) -> None:
        """The app stops her audio at once (barge-in, a new turn); nothing more will be audible."""
        self.sched_until = 0.0
        self.audible = []

    async def detector_factory(self) -> Callable[[], TurnDetector]:
        async with self._detector_lock:
            if self.make_detector is None:
                self.make_detector = await asyncio.to_thread(build_detector_factory, self.cfg.engines)
            return self.make_detector

    # ---------- sending ----------

    async def send(self, client: Client, type_: str, payload: dict, **kw) -> None:
        self._check(type_, payload)
        await client.send(envelope(type_, payload, **kw))

    async def broadcast(self, type_: str, payload: dict, requester: Client | None, turn_id: str | None) -> None:
        self._check(type_, payload)
        if type_ == "tts.chunk":  # the app plays chunks back to back
            self._queue_playback(payload.get("durationMs", 0) / 1000)
        env = envelope(type_, payload, turn_id=turn_id)
        targets = [c for c in self.clients.values() if c.role == "ui" or c is requester]
        await asyncio.gather(*(c.send(env) for c in targets))

    def _provider_status(self, payload: dict) -> None:
        try:
            asyncio.get_running_loop().create_task(self.broadcast("provider.status", payload, None, None))
        except RuntimeError:  # no loop (start-up outside the server): nobody to tell yet
            pass

    @staticmethod
    def _check(type_: str, payload: dict) -> None:
        model = PAYLOADS.get(type_)
        if model is not None:
            model.model_validate(payload)  # a bug here should fail loudly in tests, not reach the app

    async def publish_lab(self, payload: dict):
        await self.broadcast("voice_lab.event", payload, None, None)

    # ---------- receiving ----------

    async def handle(self, client: Client, raw: str) -> None:
        try:
            msg = json.loads(raw)
            type_ = msg["type"]
            payload = msg.get("payload") or {}
            model = PAYLOADS.get(type_)
            if model is None:
                raise ValueError(f"unknown message type {type_!r}")
            p = model.model_validate(payload)
        except (ValueError, KeyError, TypeError, ValidationError) as e:
            log.warning("bad message: %s", e)
            await self.send(client, "error", {"code": "bad_message", "message": str(e)[:500], "recoverable": True})
            return
        msg_id = msg.get("id")

        match type_:
            case "hello":
                await self.on_hello(client, p)
            case "settings.update":
                if client.role == "ui":
                    self.profile = profiles.choose(p.profile, self.ram)
                    profiles.apply(self.engines, self.profile)
                    self.cfg.language = p.language
                    self.cfg.profile = p.profile
            case "character.select":
                # A reply still being generated belongs to the old persona: don't let it play on the new avatar.
                await self.cancel_turn(None, None, why="character switch", stop_audio=True)
                self.character = Character(
                    p.id,
                    p.displayName,
                    p.persona,
                    p.defaultLanguage.root if p.defaultLanguage else None,
                    p.voice.voiceId if p.voice else None,
                )
                log.info("character: %s (%s), persona %d chars", p.displayName, p.id, len(p.persona))
                self.prime_llm()
            case "audio.in.chunk":
                await self.on_audio(client, p)
            case "turn.end":
                reason = p.reason
                if reason == "push_to_talk":
                    await self.end_utterance(client)
            case "text.in":
                await self.start_turn(client, "text", text=p.text)
            case "barge_in":
                self.last_barge_in = time.monotonic()
                self._stop_playback()
                if self.turn_task and not self.turn_task.done():
                    await self.cancel_turn(p.playedUntilSeq, p.playedMsInSeq, why="barge_in")
                else:
                    self._trim_finished_reply(p.playedUntilSeq, p.playedMsInSeq)
            case "tool.confirm":
                self.on_tool_confirm(p.callId, p.approved)
            case "memory.query" | "memory.upsert" | "memory.delete":
                await self.on_memory(client, type_, p, msg_id)
            case "voice_lab.event":
                if client.role != "ui":
                    await self.send(
                        client,
                        "error",
                        {"code": "voice_lab.ui_only", "message": "Use Voice Lab in Hikari.", "recoverable": True},
                        reply_to=msg_id,
                    )
                    return

                async def reply_lab(body):
                    await self.send(client, "voice_lab.event", body, reply_to=msg_id)

                await self.lab.handle(p.op, p.voiceId, p.data, reply_lab)
            case _:
                log.debug("ignoring %s", type_)

    async def on_memory(self, client: Client, type_: str, p, msg_id: str | None) -> None:
        """The Memories window. Answered inline (SQLite takes milliseconds), so replies keep the order of requests,
        which the app relies on (DECISIONS 2026-11-26 M5). Upsert and delete send nothing on success; a failure is
        `error {code: memory.<op>_failed}` so the app rolls its optimistic change back."""
        try:
            if self.memory is None:
                raise RuntimeError("memory is turned off in the core (--no-memory)")
            if client.active_memory and not self.character.id.strip():
                raise ValueError("Select a character before using memory commands.")
            if type_ == "memory.query":
                namespace = self.character.id if client.active_memory else p.namespace
                items, total = self.memory.query(p.q or "", p.kind, namespace, p.limit or 40, p.offset or 0)
                if client.role == "ui":
                    client.displayed_memories.update((m.id, m.created_at) for m in items)
                await self.send(
                    client, "memory.results", {"items": [m.to_item() for m in items], "total": total}, reply_to=msg_id
                )
            elif type_ == "memory.upsert":
                # The desktop edits existing rows. A stale draft must not recreate a forgotten memory.
                if p.id in client.displayed_memories and client.displayed_memories[p.id] == p.createdAt:
                    current = self.memory.get(p.id)
                    if current is None or current.created_at != p.createdAt:
                        raise ValueError("This memory was deleted. Refresh before editing.")
                self.memory.upsert(p.model_dump(exclude_none=True))
            else:
                # A desktop switch can invalidate a list between display and deletion.
                if client.active_memory:
                    for mid in p.ids:
                        item = self.memory.get(mid)
                        if item and item.namespace != self.character.id:
                            raise ValueError("The active character changed. Run /memories again.")
                self.memory.delete(list(p.ids))
        except Exception as e:  # noqa: BLE001 - any failure goes to the app, never up into the socket
            log.warning("%s failed: %s", type_, e)
            await self.send(
                client,
                "error",
                {"code": f"{type_}_failed", "message": str(e)[:300], "recoverable": True},
                reply_to=msg_id,
            )

    def _recall(self, char_id: str) -> Callable[[str], list[str]] | None:
        """recall(user_text) for a turn: the character's best-matching memories, phrased for the prompt."""
        if self.memory is None:
            return None
        store, k = self.memory, self.cfg.memory_recall

        def recall(text: str) -> list[str]:
            items = store.recall(text, namespace=char_id, k=k)
            recap = re.search(r"\b(recap|last time|catch me up|pichli baar)\b|पिछली बार", text, re.I)
            summary = store.digest(char_id) if recap and char_id.strip() and k else ""
            notes = [summary] if summary else []
            notes.extend(
                m.text if m.kind != "self" else f"(about you) {m.text}" for m in items if m.text not in summary
            )
            return notes[:k]

        return recall

    def _schedule_memory(self) -> None:
        if self.memory is None or not self.memory_pending:
            return
        if self._memory_task and not self._memory_task.done():
            self._memory_task.cancel()
        self._memory_task = asyncio.create_task(self.memory_when_idle())

    async def memory_when_idle(self) -> None:
        """After `memory_idle_s` without a turn, extract memories from the pending exchanges, then prime the LLM again.

        Waiting matters: a local LLM (Ollama) keeps one prompt cache, so an extraction request replaces the primed
        prefix of the next turn (Hub.prime_llm). Run in a pause, it costs nothing; a turn that starts meanwhile
        cancels it (start_turn) and the exchanges wait for the next pause.
        """
        await asyncio.sleep(self.cfg.memory_idle_s)
        if (self.turn_task and not self.turn_task.done()) or self.memory is None:
            return
        for char_id in list(self.memory_pending):
            name, exchanges = self.memory_pending[char_id]
            batch = list(exchanges[-12:])
            try:
                await extract(self.engines.llm, self.memory, char_id, name, batch)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - memory is best-effort; the exchanges are tried again later
                log.warning("memory extraction failed: %s", e)
                continue
            # No await since extract() returned, so no exchange arrived meanwhile (a new turn cancels this task).
            del self.memory_pending[char_id]
            self.memory.consolidate(char_id)
        self.prime_llm()

    async def on_hello(self, client: Client, p) -> None:
        client.role = p.role
        client.active_memory = "memory.active" in (p.capabilities or [])
        log.info("hello from %s (protocol %s)", p.role, p.protocolVersion)
        await self.send(
            client,
            "hello",
            {
                "role": "core",
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": [
                    "stt",
                    "llm",
                    "tts",
                    "tts.chunk.phonemes",
                    "barge_in",
                    "avatar.cues",
                    "memory.active",
                    "voice_lab",
                    "settings.update",
                ],
            },
        )
        if major(p.protocolVersion) != major(PROTOCOL_VERSION):
            await self.send(
                client,
                "error",
                {
                    "code": "protocol_mismatch",
                    "recoverable": False,
                    "message": f"core speaks {PROTOCOL_VERSION}, client {p.protocolVersion}",
                },
            )
            await client.ws.close(code=1002)
            return
        if self.cfg.engines != "mock":
            for capability, engine in (("stt", self.engines.stt), ("tts", self.lab.engine)):
                if engine is None:
                    continue
                remote = getattr(engine, "remote", False)
                missing = remote and not engine.key
                await self.send(
                    client,
                    "provider.status",
                    {
                        "capability": capability,
                        "provider": engine.name if remote else "local",
                        "model": getattr(engine, "model", engine.name) if remote else engine.name,
                        "status": "error" if missing else "active",
                        **({"reason": "Add a key in Settings"} if missing else {}),
                    },
                )
        for status in getattr(self.engines.llm, "statuses", lambda: [])():
            await self.send(client, "provider.status", status)

    async def on_audio(self, client: Client, p) -> None:
        if not p.pushToTalk:
            await self.on_open_mic(client, decode_pcm(p.data, p.encoding), p.sampleRate)
            return
        carry = None
        if client.detector is not None and client.detector.in_speech:
            carry = await self.stop_open_mic(client, "switched to push-to-talk")
        if not client.audio and self.turn_task and not self.turn_task.done():
            # Pressing push-to-talk while she's thinking or talking interrupts her.
            await self.cancel_turn(None, None, why="push_to_talk")
        samples = decode_pcm(p.data, p.encoding)
        client.audio_rate = p.sampleRate
        if carry is not None and not client.audio:
            # An open-mic sentence was waiting for its continuation: it leads this push-to-talk utterance instead.
            client.audio.append(resample(carry, STT_RATE, p.sampleRate))
        client.audio.append(samples)
        total = sum(len(a) for a in client.audio)
        while total > MAX_UTTERANCE_S * client.audio_rate and len(client.audio) > 1:
            total -= len(client.audio.pop(0))

    async def on_open_mic(self, client: Client, samples: np.ndarray, rate: int) -> None:
        """Always-listening: the core decides where turns start and end (VAD + Smart Turn)."""
        if client.detector is None:
            client.detector = (await self.detector_factory())()
        # What the user actually spoke last turn (STT's detection), not the character's reply language:
        # it gates the shorter weak-score turn end to Hinglish speakers. No extra STT pass per pause.
        client.detector.language = self.heard_language
        client.last_open_mic_at = time.monotonic()
        if rate != STT_RATE:
            samples = resample(samples, rate, STT_RATE)
        # Smart Turn takes ~50 ms on CPU: keep it off the event loop so replies keep streaming meanwhile.
        async with client.mic_lock:
            events = await asyncio.to_thread(client.detector.feed, samples)
        for ev in events:
            if ev.kind == "speech_start":
                # Judged at the moment the sound began, not when it qualified as speech 250 ms later: a short reply
                # started just before her voice became audible is the user's, even if she was audible by then.
                client.utterance_during_playback = self.playing(at=time.monotonic() - ev.onset_ago_ms / 1000)
                if client.utterance_during_playback:
                    continue  # maybe her own voice; the app's barge_in (if any) decides
                capped = self.turn_capped and self.turn_requester is client
                if self.turn_task and not self.turn_task.done() and not capped:
                    # She was still thinking (no audio yet) and the user went on talking: their turn wasn't over.
                    # Drop the early reply without remembering it, and keep what they said so far for the next turn.
                    if self.turn_requester is client and self.turn_vad_audio is not None:
                        client.carry_audio = self.turn_vad_audio
                    await self.cancel_turn(None, None, why="user kept talking", remember=False, stop_audio=True)
                # A turn cut by the 60 s cap is left running: the user simply kept talking. It completes, or the next
                # segment's turn replaces it the normal way (remembered), so the first minute is never lost.
                await self.broadcast("state", {"state": "listening"}, client, None)
                client.listening_sent = True
            elif ev.kind == "turn_end":
                started_during_playback = client.utterance_during_playback
                client.utterance_during_playback = False
                client.listening_sent = False
                if started_during_playback and self.last_barge_in < time.monotonic() - len(ev.audio) / STT_RATE:
                    log.info(
                        "ignored %.1f s of speech heard while she was talking (no barge_in: likely echo)",
                        len(ev.audio) / STT_RATE,
                    )
                    continue
                audio = ev.audio
                if client.carry_audio is not None:
                    # capped like any utterance, so repeated joins can't grow without bound
                    audio = np.concatenate([client.carry_audio, audio])[-MAX_UTTERANCE_S * STT_RATE :]
                    client.carry_audio = None
                log.info("utterance (vad, %s): %.2f s", ev.reason, len(audio) / STT_RATE)
                await self.start_turn(client, "vad", samples=audio, rate=STT_RATE, eos_ago_s=ev.silence_ms / 1000)
                # Joinable if the user turns out not to be done: only a pause ended this turn. A turn cut by the
                # length cap is not joined (the user simply kept talking for over a minute).
                self.turn_vad_audio = audio if ev.reason != "max_length" else None
                self.turn_capped = ev.reason == "max_length"

    async def stop_open_mic(self, client: Client, why: str) -> np.ndarray | None:
        """Open-mic streaming stopped mid-utterance (mute, switch to push-to-talk, mic closed): drop the partial
        utterance so it can't be transcribed later, and leave "listening". The app sends no message for this, so the
        core notices a gap in the stream (open_mic_watchdog) or push-to-talk audio arriving.

        A finished sentence waiting to be joined with its continuation (`carry_audio`) is not dropped with it: its
        reply was cancelled unremembered, so it is the only copy. It is returned for the caller to restore."""
        if client.detector is None:
            return None
        async with client.mic_lock:
            had_speech = client.detector.in_speech
            client.detector.clear()  # including sub-threshold frames and the partial frame from before the gap
        carry, client.carry_audio = client.carry_audio, None
        client.utterance_during_playback = False
        if had_speech:
            log.info("open-mic utterance dropped (%s)", why)
        if client.listening_sent:
            client.listening_sent = False
            if carry is None and not (self.turn_task and not self.turn_task.done()):
                await self.broadcast("state", {"state": "idle"}, client, None)
        return carry

    async def open_mic_watchdog(self) -> None:
        while True:
            await asyncio.sleep(OPEN_MIC_GAP_S / 2)
            now = time.monotonic()
            for client in list(self.clients.values()):
                # Any leftover state counts, not only confirmed speech: a frame or two from before a mute must not
                # combine with sound that comes after it.
                if (
                    client.detector is not None
                    and now - client.last_open_mic_at > OPEN_MIC_GAP_S
                    and (not client.detector.idle or client.carry_audio is not None)
                ):
                    await self.close_open_mic(client, "open-mic stream stopped")

    async def close_open_mic(self, client: Client, why: str) -> None:
        """The open-mic stream ended (gap, disconnect): clear the detector, and answer a held sentence whose
        continuation never came, since its reply was cancelled unremembered."""
        carry = await self.stop_open_mic(client, why)
        if carry is not None:
            log.info("continuation abandoned (%s); answering the earlier %.1f s sentence", why, len(carry) / STT_RATE)
            await self.start_turn(client, "vad", samples=carry, rate=STT_RATE)

    async def end_utterance(self, client: Client) -> None:
        chunks, client.audio = client.audio, []
        samples = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        secs = len(samples) / client.audio_rate
        if secs < MIN_UTTERANCE_S:
            log.info("utterance too short (%.2f s), ignored", secs)
            return
        log.info("utterance: %.2f s", secs)
        await self.start_turn(client, "push_to_talk", samples=samples, rate=client.audio_rate)

    # ---------- turns ----------

    async def start_turn(
        self,
        requester: Client | None,
        reason: str,
        *,
        text: str | None = None,
        samples: np.ndarray | None = None,
        rate: int = 16000,
        eos_ago_s: float = 0.0,
        own: bool = False,
        if_quiet: bool = False,
        announcement: str | None = None,
    ) -> None:
        """eos_ago_s: how long ago the user actually stopped speaking (VAD hangover), so latency marks count it.
        own=True: a turn she starts herself (a timer ringing): its text is an instruction, never a tool request.
        if_quiet=True: give way if another turn started meanwhile (speaking first must never cut the user off)."""
        async with self.turn_lock:
            if if_quiet and self.turn_task is not None and not self.turn_task.done():
                return
            await self.cancel_turn(None, None, why="new turn")
            # The app resets its playback queue on turn.start, even when the previous reply had finished generating
            # (so there was nothing to cancel) and its audio was still queued: mirror that here.
            self._stop_playback()
            self.last_reply = None
            if self._memory_task and not self._memory_task.done():
                self._memory_task.cancel()  # rescheduled when this turn is remembered
            self.turn_vad_audio = None  # set again by on_open_mic for a joinable open-mic turn
            self.turn_capped = False
            self.last_use = time.monotonic()
            self.unloaded = False
            self.turn_no += 1
            turn_id = f"t{self.turn_no}-{uuid.uuid4().hex[:6]}"
            if not own:
                self.proactive.talked(time.monotonic())
            char = self.character

            async def emit(type_: str, payload: dict) -> None:
                if type_ == "stt.final" and payload.get("language") not in (None, "unknown"):
                    self.heard_language = payload["language"]
                await self.broadcast(type_, payload, requester, turn_id)

            turn: Turn | ReplayTurn
            if self.recording is not None:
                turn = ReplayTurn(self.recording, emit, turn_id)
                coro = turn.run(reason, text)
            else:
                messages = [{"role": "system", "content": self._system_prompt()}, *self._window(char.id)]
                turn = Turn(
                    self.engines,
                    emit,
                    turn_id,
                    messages,
                    context_budget=self.cfg.llm_num_ctx - self.cfg.llm_max_tokens,
                    llm_ready=self._prime_task,
                    recall=self._recall(char.id),
                    reply_language=self.cfg.language,
                    mood=(self.mood, char.id),
                    actions=None if own else (
                        lambda text, lang, rq=requester, tid=turn_id: self.tool_calls(text, rq, tid, lang)
                    ),
                    voice=char.voice_id,
                    default_language=char.default_language,
                    # her own turns follow the language the user last spoke ("unknown" = the character's default)
                    conversation_language=(self.heard_language or "unknown") if own else None,
                    announcement=announcement,
                )
                turn.t0 -= eos_ago_s
                coro = turn.run_text(text) if text is not None else turn.run_audio(samples, rate, reason)
            turn.own = own  # her own turns' instruction notes stay out of long-term memory (_remember)
            self.turn, self.turn_requester, self.turn_char_id = turn, requester, char.id
            self.turn_task = asyncio.create_task(coro)
            self.turn_task.add_done_callback(lambda t, tr=turn, cid=char.id: self._finished(tr, cid, t))

    # ---------- agent tools ----------

    CONFIRM_WAIT_S = 75.0  # 60 s from front-of-queue in the app, plus cover for a lost answer
    RING_WAIT_S = 60.0  # a timer that rings mid-reply waits for her to finish, up to this long

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tool_tasks.add(task)
        task.add_done_callback(self._tool_tasks.discard)
        return task

    async def tool_calls(self, text: str, requester: Client | None, turn_id: str | None, lang: str) -> Detected:
        """Tool calls in what the user said (tools.detect): ask the app, run what needs no asking, and return notes
        so her reply describes what's happening."""
        if self.recording is not None:
            return Detected([], [])
        subject = None
        if requester and requester.role == "ui":
            previous, requester.pending_delay = requester.pending_delay, None
            if previous and previous[0] == self.character.id and time.monotonic() < previous[1]:
                if duration := countdown_reply(text):
                    subject = previous[2]
                    text = duration
        apps = await asyncio.to_thread(installed_apps) if needs_app_lookup(text) else {}
        found = detect(text, apps, timers=len(self._timers))
        result = None
        for call in found.calls:
            if subject and call.tool == "timer.set":
                call.args["label"] = subject
                call.summary += " · " + subject
            log.info("tool call %s: %s", call.call_id, call.summary)
            await self.broadcast(
                "tool.request",
                {
                    "callId": call.call_id,
                    "tool": call.tool,
                    "tier": call.tier,
                    "summary": call.summary,
                    "args": call.args,
                    "needsConfirmation": call.tier != "read",
                },
                requester,
                turn_id,
            )
            if call.tier == "read":
                result = await self._run_tool(call, requester, turn_id)
                if result is None:
                    found.notes = ["(The requested tool failed. Tell them it did not run.)"]
            else:
                self._confirm_seq += 1
                self._confirms[call.call_id] = _PendingConfirm(
                    seq=self._confirm_seq, deadline=time.monotonic() + self.CONFIRM_WAIT_S
                )
                self._spawn(self._after_confirm(call, requester, turn_id))
        found.reply = answer(text, lang, found, result)
        if found.asks_delay and requester and requester.role == "ui":
            requester.pending_delay = self.character.id, time.monotonic() + 90, " ".join(text.split())[:100]
        return found

    def on_tool_confirm(self, call_id: str, approved: bool) -> None:
        """The user answered a confirm dialog; "*" (the panic hotkey) refuses everything still waiting.

        Answering one dialog puts the next waiting request at the front of the app's queue, where
        its 60 s countdown starts — so that request's successors get a fresh wait from now (#128:
        running each wait from spawn denied queued dialogs mid-countdown). Two bounds keep this
        honest: only requests spawned after the answered one are renewed (an earlier call whose
        answer was lost, or whose queue the app dropped on disconnect, expires on its own wait
        instead of being extended by unrelated dialogs), and a request already past its deadline
        is never settled or renewed — expiry is terminal, however the waiter is scheduled.
        """
        now = time.monotonic()
        targets = list(self._confirms.values()) if call_id == "*" else [self._confirms.get(call_id)]
        answered_seq: int | None = None
        for pending in targets:
            if pending is not None and not pending.answered and now < pending.deadline:
                pending.answered = True
                pending.approved = approved and call_id != "*"
                pending.changed.set()
                answered_seq = pending.seq if answered_seq is None else max(answered_seq, pending.seq)
        if answered_seq is not None:  # the queue just advanced: restart the wait for its successors
            deadline = now + self.CONFIRM_WAIT_S
            for pending in self._confirms.values():
                if not pending.answered and pending.seq > answered_seq and now < pending.deadline:
                    pending.deadline = deadline
                    pending.changed.set()

    async def _after_confirm(self, call: Call, requester: Client | None, turn_id: str | None) -> None:
        pending = self._confirms[call.call_id]
        approved = False
        try:
            while True:
                pending.changed.clear()
                if pending.answered:
                    approved = pending.approved
                    break
                remaining = pending.deadline - time.monotonic()
                if remaining <= 0:  # no answer within the wait: refused, like the app's own timeout
                    break
                try:
                    await asyncio.wait_for(pending.changed.wait(), remaining)
                except TimeoutError:
                    pass  # loop re-reads the deadline, which an answer may have pushed out
        finally:
            self._confirms.pop(call.call_id, None)
        if not approved:
            log.info("tool call %s refused", call.call_id)
            await self.broadcast(
                "tool.result", {"callId": call.call_id, "ok": False, "error": "not allowed"}, requester, turn_id
            )
            return
        await self._run_tool(call, requester, turn_id)

    async def _run_tool(self, call: Call, requester: Client | None, turn_id: str | None) -> dict | None:
        try:
            match call.tool:
                case "open_app":
                    await open_app(call.args["app"])
                    result: dict = {"opened": call.args["app"]}
                case "timer.set":
                    self._timers[call.call_id] = self._spawn(self._ring(call, requester))
                    result = {"timerId": call.call_id, "seconds": call.args["seconds"]}
                case "timer.cancel":
                    n = len(self._timers)
                    for t in self._timers.values():
                        t.cancel()
                    self._timers.clear()
                    result = {"cancelled": n}
                case _:
                    raise ValueError(f"unknown tool {call.tool}")
        except Exception as e:  # noqa: BLE001 — reported to the app, never raised into the turn
            log.warning("tool call %s failed: %s", call.call_id, e)
            await self.broadcast(
                "tool.result", {"callId": call.call_id, "ok": False, "error": str(e)[:300]}, requester, turn_id
            )
            return None
        await self.broadcast("tool.result", {"callId": call.call_id, "ok": True, "result": result}, requester, turn_id)
        return result

    async def _ring(self, call: Call, requester: Client | None) -> None:
        """A timer went off: she tells the user herself, in a turn of her own (after any reply in progress)."""
        await asyncio.sleep(call.args["seconds"])
        self._timers.pop(call.call_id, None)
        waited = 0.0
        while self.turn_task and not self.turn_task.done() and waited < self.RING_WAIT_S:
            await asyncio.sleep(0.5)
            waited += 0.5
        subject = call.args.get("label", "")
        about = f" to {subject}" if subject else ""
        lang = self.cfg.language if self.cfg.language != "auto" else self.heard_language
        message = "समय पूरा हो गया।" if lang in {"hi", "hinglish"} else "Time’s up!"
        if subject:
            message += " " + subject
        log.info("timer %s rang", call.call_id)
        still_here = requester if requester in self.clients.values() else None
        await self.start_turn(
            still_here,
            "text",
            text=f"(Your {label(call.args['seconds'])} timer{about} just went off: the time they asked for is up. "
            "Tell them now, in a sentence or two, in character.)",
            own=True,
            announcement=message,
        )

    # ---------- speaking first (proactive.py) ----------

    def _can_speak_first(self) -> bool:
        if self.recording is not None or not any(c.role == "ui" for c in self.clients.values()):
            return False
        busy = self.turn_task is not None and not self.turn_task.done()
        return not busy and time.monotonic() >= self.sched_until + self.output_latency_s

    @staticmethod
    def _hour() -> int:
        return time.localtime().tm_hour

    async def proactive_loop(self) -> None:
        while True:
            await asyncio.sleep(POLL_S)
            try:
                quiet = await asyncio.to_thread(idle_seconds)
                nudge = self.proactive.step(time.monotonic(), quiet, self._hour(), self._can_speak_first())
                if nudge is not None:
                    log.info("speaking first: %s (%d min)", nudge.kind, nudge.minutes)
                    await self.start_turn(None, "text", text=instruction(nudge), own=True, if_quiet=True)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 -- never let a check-in take the core down
                log.warning("proactive check failed: %s", e)

    def _system_prompt(self) -> str:
        c = self.character
        lang = c.default_language if self.cfg.language == "auto" else self.cfg.language
        return system_prompt(c.persona, c.display_name, lang)

    def _window(self, char_id: str) -> list[dict[str, str]]:
        """The history to send for `char_id`'s next turn (append-only between jumps: prompt.cache_window)."""
        n = self.cfg.history_turns
        window, self.window_anchor[char_id] = cache_window(
            self.history.get(char_id, []), self.window_anchor.get(char_id), 2 * n, n
        )
        return window

    def prime_llm(self) -> None:
        """Warm the LLM's prompt cache, in the background, with exactly the prefix the next turn will send: the
        current character's system prompt and history window.

        Runs on character select and after every turn, while her reply plays and the user thinks, so the next turn
        only has to read the new user message, and a window jump (prompt.cache_window) is paid off the critical path.
        A turn that starts while priming is still running waits for it (pipeline.PRIME_WAIT_S).
        """
        prime = getattr(self.engines.llm, "prime", None)
        if prime is None or self.recording is not None:
            return
        if self._prime_task and not self._prime_task.done():
            self._prime_task.cancel()
        self._prime_task = asyncio.create_task(prime(self._system_prompt(), self._window(self.character.id)))
        # Priming is best-effort: a failure is logged here, never raised into the turn waiting on it.
        self._prime_task.add_done_callback(
            lambda t: t.cancelled() or t.exception() is None or log.debug("prime failed: %s", t.exception())
        )

    def _finished(self, turn: Turn | ReplayTurn, char_id: str, task: asyncio.Task) -> None:
        if task.cancelled():
            return  # history was written by cancel_turn with what she actually said
        r = turn.result
        if r.user is None:
            return
        entry = self._remember(char_id, r.user, " ".join(s.text for s in r.spoken), own=getattr(turn, "own", False))
        self.last_reply = (char_id, turn, entry)
        if char_id == self.character.id:
            self.prime_llm()
            if r.complete and isinstance(turn, Turn):
                self._schedule_rest(char_id)

    def _schedule_rest(self, char_id: str) -> None:
        """Once her reply has finished playing, give the app a soft resting expression that matches her mood, so
        her face between replies follows how the conversation went instead of going blank."""
        if self._rest_task:
            self._rest_task.cancel()

        async def rest() -> None:
            # The app holds an emotion ~5 s and then lets it fade: refresh it while she's idle, until the mood itself
            # has faded back to neutral or a new turn starts.
            deadline = time.monotonic() + REST_FOR_S
            while time.monotonic() < deadline:
                quiet_at = self.sched_until + self.output_latency_s + REST_AFTER_S
                await asyncio.sleep(
                    max(REST_EVERY_S if quiet_at <= time.monotonic() else 0.0, quiet_at - time.monotonic())
                )
                busy = self.turn_task is not None and not self.turn_task.done()
                if busy or char_id != self.character.id:
                    return
                if time.monotonic() < self.sched_until + self.output_latency_s:
                    continue  # still playing (a reply queued after this one)
                if (payload := self.mood.resting(char_id)) is None:
                    return
                await self.broadcast("avatar.emotion", payload, None, None)

        self._rest_task = asyncio.create_task(rest())

    def _remember(self, char_id: str, user: str, assistant: str, own: bool = False) -> dict | None:
        """Append a user/assistant exchange; returns the assistant entry (None if she said nothing).
        own=True: a turn she started (a timer, a check-in): kept in the conversation, not extracted into memories."""
        h = self.history.setdefault(char_id, [])
        h.append({"role": "user", "content": user})
        entry = {"role": "assistant", "content": assistant} if assistant else None
        if entry:
            h.append(entry)
        if self.memory is not None and not own:
            # The same dicts as in the history: a later barge-in trim of her reply is what gets remembered.
            name = self.character.display_name if char_id == self.character.id else None
            old_name, pending = self.memory_pending.get(char_id, (name or "Hikari", []))
            pending += h[-2:] if entry else h[-1:]
            self.memory_pending[char_id] = (name or old_name, pending)
            self._schedule_memory()
        del h[: max(0, len(h) - 4 * self.cfg.history_turns)]
        return entry

    def _trim_finished_reply(self, played_until_seq: int | None, played_ms: float | None) -> None:
        """barge_in after generation finished but while the app was still playing: keep only what was heard."""
        if not self.last_reply or played_until_seq is None:
            return
        char_id, turn, entry = self.last_reply
        self.last_reply = None
        h = self.history.get(char_id, [])
        idx = next((i for i, m in enumerate(h) if m is entry), None)
        if entry is None or idx is None:
            return
        heard = heard_text(turn.result.spoken, played_until_seq, played_ms)
        if heard:
            entry["content"] = heard
        else:
            del h[idx]
        log.info("[%s] interrupted during playback; history trimmed to what was heard", turn.turn_id)
        if char_id == self.character.id:
            self.prime_llm()  # the primed prefix had the whole reply

    async def cancel_turn(
        self,
        played_until_seq: int | None,
        played_ms: float | None,
        why: str,
        remember: bool = True,
        stop_audio: bool = False,
    ) -> None:
        """remember=False: the user's words go into the next turn instead (they kept talking).
        stop_audio=True: tell the app to stop audio it has already queued. The app stops on its own for a UI
        barge-in, and its queue is reset by the next `turn.start`, but nothing else would stop it before then."""
        task, turn, requester = self.turn_task, self.turn, self.turn_requester
        if not task or task.done() or not turn:
            return
        log.info("[%s] interrupted (%s)", turn.turn_id, why)
        self._stop_playback()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        if remember and turn.result.user is not None:
            self._remember(
                self.turn_char_id,
                turn.result.user,
                heard_text(turn.result.spoken, played_until_seq, played_ms),
                own=getattr(turn, "own", False),
            )
            if self.turn_char_id == self.character.id:
                self.prime_llm()
        if stop_audio and turn.result.spoken:  # chunks were sent, so the app may be playing or about to
            await self.broadcast("barge_in", {"source": "core"}, requester, turn.turn_id)
        await self.broadcast("tts.end", {"reason": "barge_in"}, requester, turn.turn_id)

    # ---------- lifecycle ----------

    async def index_memory(self):
        """Backfill while idle and pick up edits even if no conversation follows an edit."""
        assert self.memory
        while True:
            active = self.turn_task and not self.turn_task.done()
            if not active and not self.lab.jobs and time.monotonic() - self.last_use >= 15:
                try:
                    if await asyncio.to_thread(self.memory.index_pending):
                        await asyncio.sleep(1)
                        continue
                except Exception:
                    log.exception("Memory indexing failed. Lexical recall remains available.")
            await asyncio.sleep(15)

    async def release_idle(self):
        while True:
            await asyncio.sleep(15)
            active = self.turn_task and not self.turn_task.done()
            if active or self.playing() or self.lab.jobs:
                self.last_use = time.monotonic()
                self.unloaded = False
            elif not self.unloaded and time.monotonic() - self.last_use >= profiles.PROFILES[self.profile].idle_seconds:
                self.unloaded = True
                await asyncio.to_thread(profiles.release, self.engines)

    async def warmup(self) -> None:
        """Load models in the background so the first turn is fast; connections work meanwhile."""
        t0 = time.monotonic()
        # First run: the speech engines download their weights during warmup; the Ollama model is pulled alongside.
        if self.profile != "lite":
            await first_run.note_speech(self.cfg)
        llm_ready = asyncio.create_task(first_run.ensure_llm(self.cfg))
        speech_ok = True
        for eng in () if self.profile == "lite" else (self.engines.stt, self.engines.tts):
            fn = getattr(eng, "warmup", None)
            if fn:
                try:
                    await asyncio.to_thread(fn)
                except Exception as e:  # noqa: BLE001
                    speech_ok = False
                    log.warning("%s warmup failed: %s", eng.name, e)
        first_run.speech_done(speech_ok)
        await llm_ready
        if self.profile == "lite":
            return
        llm_warm = getattr(self.engines.llm, "warmup", None)
        if llm_warm:
            await llm_warm()
        self.prime_llm()
        if self._prime_task:
            await self._prime_task
        try:  # open-mic turn models last: push-to-talk doesn't need them
            await self.detector_factory()
        except Exception as e:  # noqa: BLE001 — loaded again on the first open-mic chunk
            log.warning("turn-taking models not loaded yet: %s", e)
        log.info("models ready in %.1f s", time.monotonic() - t0)


# The desktop app's webview origins (Tauri on macOS, and `pnpm dev`'s Vite server).
APP_ORIGINS = frozenset(
    {
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
        "http://localhost:1420",
        "http://127.0.0.1:1420",
    }
)


def create_app(cfg: Config, engines: Engines | None = None, warmup: bool = True) -> FastAPI:
    recording = Recording.load(cfg.replay_turn) if cfg.replay_turn is not None else None
    if recording is not None:
        cfg = replace(cfg, engines="mock")  # no speech models, including the open-mic detector
    engines = engines or build(cfg)
    hub = Hub(cfg, engines, recording)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log.info("engines: %s", engines.describe())
        task = asyncio.create_task(hub.warmup()) if warmup else None
        watchdog = asyncio.create_task(hub.open_mic_watchdog())
        release = asyncio.create_task(hub.release_idle())
        index = asyncio.create_task(hub.index_memory()) if hub.memory and hub.memory.embed else None
        if cfg.proactive and recording is None:
            hub._proactive_task = asyncio.create_task(hub.proactive_loop())
        yield
        for t in (
            task,
            index,
            release,
            hub._prime_task,
            watchdog,
            hub._memory_task,
            hub._rest_task,
            hub._proactive_task,
        ):
            if t:
                t.cancel()
        for t in list(hub._tool_tasks):
            if t:
                t.cancel()
        await hub.cancel_turn(None, None, why="shutdown")
        if close := getattr(engines.llm, "aclose", None):
            await close()
        await hub.lab.close()
        for engine in (engines.stt, getattr(engines.tts, "inner", engines.tts)):
            if close_speech := getattr(engine, "close", None):
                close_speech()
        if hub.memory is not None:
            hub.memory.close()

    app = FastAPI(title="Hikari core", version=PROTOCOL_VERSION, lifespan=lifespan)
    app.state.hub = hub

    @app.get("/health")
    async def health(request: Request, response: Response) -> dict:
        # The app's onboarding polls this from its webview (another origin): let only the app's origins read it.
        if request.headers.get("origin") in APP_ORIGINS:
            response.headers["Access-Control-Allow-Origin"] = request.headers["origin"]
        return {
            "ok": True,
            "protocolVersion": PROTOCOL_VERSION,
            "engines": engines.describe(),
            "profile": hub.profile,
            "setup": first_run.STATUS,  # first-run downloads (first_run.py)
        }

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        # Only the packaged WebView and the local Vite project may drive desktop actions from a browser.
        # Native clients (the console, bridges and tests) send no Origin header.
        if "origin" in ws.headers and ws.headers["origin"] not in APP_ORIGINS:
            await ws.close(code=1008)
            return
        await ws.accept()
        client = Client(ws)
        hub.clients[ws] = client
        try:
            while ws.application_state == WebSocketState.CONNECTED:  # the core may close it (version mismatch)
                await hub.handle(client, await ws.receive_text())
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.pop(ws, None)
            log.info("%s disconnected", client.role)
            if client.detector is not None:
                # A sentence held for its continuation would otherwise vanish with the client (its reply was
                # cancelled unremembered): answer it, so it at least reaches the history and any other app window.
                with contextlib.suppress(Exception):
                    await hub.close_open_mic(client, "disconnected")

    return app
