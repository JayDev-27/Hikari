"""Always-listening turn-taking: voice activity (Silero VAD) + end-of-turn (Pipecat Smart Turn v3.2).

Research 03 §2:
1. Silero detects 200 ms of silence after speech.
2. Smart Turn scores the last ≤ 8 s of audio; above 0.5 the user has finished, so the turn ends.
3. Otherwise keep listening, and end the turn anyway after 1.5 s of silence.

Both models are small ONNX files run with onnxruntime (no torch): `onnx-community/silero-vad` (MIT, 2.2 MB) and
`pipecat-ai/smart-turn-v3` → `smart-turn-v3.2-cpu.onnx` (BSD-2-Clause, 8.7 MB), pinned and fetched into the HF
cache. The inference code here is ours, written from the models' published interfaces.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger("hikari.turns")

RATE = 16000
FRAME = 512  # Silero v5 at 16 kHz: 32 ms frames
FRAME_MS = FRAME / RATE * 1000

SILERO = ("onnx-community/silero-vad", "e71cae966052b992a7eca6b17738916ce0eca4ec", "onnx/model.onnx")
SMART_TURN = ("pipecat-ai/smart-turn-v3", "f766f81d3cfdf7737ac64aad813d91bbfd56bf93", "smart-turn-v3.2-cpu.onnx")


def _model_path(spec: tuple[str, str, str]) -> str:
    from huggingface_hub import hf_hub_download

    repo, rev, name = spec
    try:
        return hf_hub_download(repo, name, revision=rev, local_files_only=True)
    except Exception:  # noqa: BLE001 — not cached yet
        return hf_hub_download(repo, name, revision=rev)


def _session(path: str):
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.inter_op_num_threads = 1
    so.intra_op_num_threads = 1
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(path, sess_options=so, providers=["CPUExecutionProvider"])


class SileroVAD:
    """Speech probability per 512-sample frame. One instance per audio stream (it is stateful)."""

    CONTEXT = 64

    def __init__(self, session=None) -> None:
        self.session = session or _session(_model_path(SILERO))
        self.reset()

    def reset(self) -> None:
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, self.CONTEXT), dtype=np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        x = np.concatenate([self.context, frame.reshape(1, -1).astype(np.float32)], axis=1)
        out, self.state = self.session.run(None, {"input": x, "state": self.state, "sr": np.array(RATE, np.int64)})
        self.context = x[:, -self.CONTEXT :]
        return float(out[0][0])


class EnergyVAD:
    """Loudness-based stand-in for tests and when the ONNX models aren't installed."""

    def __init__(self, threshold: float = 0.02) -> None:
        self.threshold = threshold

    def reset(self) -> None:
        pass

    def __call__(self, frame: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
        return min(1.0, rms / (2 * self.threshold))


def last_seconds(audio: np.ndarray, seconds: float) -> np.ndarray:
    """Exactly `seconds` of audio, ending with the most recent sample: longer clips keep their end, and shorter ones
    are zero-padded at the *start*. This is Smart Turn's own preprocessing (`truncate_audio_to_last_n_seconds` in
    pipecat-ai/smart-turn); the feature extractor would otherwise pad at the end and move the speech out of place."""
    n = int(seconds * RATE)
    audio = np.asarray(audio, dtype=np.float32)
    if len(audio) >= n:
        return audio[-n:]
    return np.concatenate([np.zeros(n - len(audio), np.float32), audio])


class SmartTurn:
    """Probability (0..1) that the speaker has finished their turn, from the last ≤ 8 s of audio."""

    SECONDS = 8

    def __init__(self) -> None:
        from transformers import WhisperFeatureExtractor

        self.session = _session(_model_path(SMART_TURN))
        self.features = WhisperFeatureExtractor(chunk_length=self.SECONDS)

    def __call__(self, audio: np.ndarray) -> float:
        audio = last_seconds(audio, self.SECONDS)
        f = self.features(
            audio,
            sampling_rate=RATE,
            return_tensors="np",
            padding="max_length",
            max_length=self.SECONDS * RATE,
            truncation=True,
            do_normalize=True,
        )
        x = f.input_features.astype(np.float32)
        return float(self.session.run(None, {"input_features": x})[0][0][0])


@dataclass
class TurnEvent:
    kind: str  # "speech_start" | "turn_end"
    audio: np.ndarray | None = None  # turn_end: the utterance (with pre-roll), 16 kHz
    reason: str = ""  # turn_end: "complete" (Smart Turn) | "silence" (forced) | "max_length"
    silence_ms: float = 0.0  # turn_end: silence since the last speech (time already passed since end of speech)
    onset_ago_ms: float = 0.0  # speech_start: how long ago the sound actually began (it is announced 250 ms later)


@dataclass
class TurnDetector:
    """Streams 16 kHz audio frame by frame and reports when an utterance starts and when the turn ends."""

    vad: Callable[[np.ndarray], float]
    is_complete: Callable[[np.ndarray], float] | None = None  # Smart Turn; None = silence-only endpointing
    threshold: float = 0.5
    start_ms: float = 96  # this much speech (3 frames) starts an utterance
    check_ms: float = 200  # silence before asking Smart Turn
    force_ms: float = 1500  # silence that ends the turn regardless
    weak_complete_threshold: float = 0.05  # Smart Turn score above pure silence; Hinglish (~0.11) lands here
    weak_force_ms: float = 500  # shorter forced end after a weak signal
    weak_complete_languages: frozenset[str] = frozenset({"hinglish"})  # score alone overlaps unfinished speech
    language: str | None = None  # what STT heard in the user's last turn; gates the weak early end
    silence_only_ms: float = 700  # endpoint without Smart Turn
    pre_roll_ms: float = 300
    min_speech_ms: float = 250  # shorter blips (a cough, a click) are dropped
    candidate_gap_ms: float = 100  # a pause this long before min_speech_ms is reached ends the candidate (a blip)
    max_s: float = 60
    _buf: np.ndarray = field(default_factory=lambda: np.zeros(0, np.float32))
    _pre: list = field(default_factory=list)
    _utt: list = field(default_factory=list)
    _in_speech: bool = False
    _speech_ms: float = 0.0
    _run_ms: float = 0.0  # consecutive speech before an utterance starts
    _silence_ms: float = 0.0
    _checked: bool = False
    _weak_complete: bool = False
    _announced: bool = False  # speech_start has been reported for the current utterance
    _since_onset_ms: float = 0.0  # audio fed since the utterance's first speech frame

    def reset(self) -> None:
        self._pre, self._utt = [], []
        self._in_speech, self._checked, self._weak_complete, self._announced = False, False, False, False
        self._since_onset_ms = 0.0
        self._speech_ms = self._run_ms = self._silence_ms = 0.0
        reset = getattr(self.vad, "reset", None)
        if reset:
            reset()

    def clear(self) -> None:
        """reset(), plus the not-yet-processed partial frame: for when the stream itself stopped (mute, mode switch,
        disconnect), so nothing from before the gap can combine with sound after it."""
        self.reset()
        self._buf = np.zeros(0, np.float32)

    @property
    def idle(self) -> bool:
        """No speech candidate, utterance or leftover audio of any size."""
        return not (self._in_speech or self._run_ms or self._pre or len(self._buf))

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def feed(self, samples: np.ndarray) -> list[TurnEvent]:
        self._buf = np.concatenate([self._buf, samples.astype(np.float32)])
        events: list[TurnEvent] = []
        while len(self._buf) >= FRAME:
            frame, self._buf = self._buf[:FRAME], self._buf[FRAME:]
            ev = self._frame(frame)
            if ev:
                events.append(ev)
        return events

    def _frame(self, frame: np.ndarray) -> TurnEvent | None:
        speech = self.vad(frame) >= self.threshold
        if not self._in_speech:
            self._pre.append(frame)
            keep = max(1, int(self.pre_roll_ms / FRAME_MS) + int(self.start_ms / FRAME_MS))
            del self._pre[:-keep]
            self._run_ms = self._run_ms + FRAME_MS if speech else 0.0
            if self._run_ms >= self.start_ms:
                self._in_speech, self._utt, self._pre = True, list(self._pre), []
                self._speech_ms, self._silence_ms, self._checked = self._run_ms, 0.0, False
                self._since_onset_ms = self._run_ms
                return self._announce()
            return None

        self._utt.append(frame)
        self._since_onset_ms += FRAME_MS
        if speech:
            self._speech_ms += FRAME_MS
            self._silence_ms, self._checked, self._weak_complete = 0.0, False, False
            if not self._announced:
                ev = self._announce()
                if ev:
                    return ev
        else:
            self._silence_ms += FRAME_MS
            if not self._announced and self._silence_ms >= self.candidate_gap_ms:
                # Not yet speech (under min_speech_ms) and now a pause: a blip. Forget it, so two short clicks or
                # coughs can't add up to "speech" across the gap.
                self.reset()
                return None
        if len(self._utt) * FRAME_MS >= self.max_s * 1000:
            return self._end("max_length")
        if self._silence_ms == 0:
            return None
        if self.is_complete is None:
            return self._end("silence") if self._silence_ms >= self.silence_only_ms else None
        if self._weak_complete and self._silence_ms >= self.weak_force_ms:
            return self._end("silence")
        if self._silence_ms >= self.force_ms:
            return self._end("silence")
        if self._silence_ms >= self.check_ms and not self._checked:
            self._checked = True  # ask once per pause; more speech re-arms it
            p = self.is_complete(np.concatenate(self._utt))
            log.debug("smart-turn %.2f after %.0f ms of silence", p, self._silence_ms)
            if p > 0.5:
                return self._end("complete")
            # A weak score overlaps unfinished speech in any language (0.01-0.41), so it only shortens the
            # wait when the user is speaking Hinglish (complete Hinglish scores ~0.11).
            if self.weak_complete_threshold <= p <= 0.5 and self.language in self.weak_complete_languages:
                self._weak_complete = True
        return None

    def _announce(self) -> TurnEvent | None:
        """speech_start goes out only once the sound has lasted min_speech_ms. A shorter blip (a cough, a click) must
        not cancel her reply or show her listening, because it is dropped and never ends in a turn_end."""
        if self._speech_ms >= self.min_speech_ms:
            self._announced = True
            return TurnEvent("speech_start", onset_ago_ms=self._since_onset_ms)
        return None

    def _end(self, reason: str) -> TurnEvent | None:
        audio, speech_ms, silence_ms = np.concatenate(self._utt), self._speech_ms, self._silence_ms
        announced = self._announced
        self.reset()
        if not announced or speech_ms < self.min_speech_ms:
            log.debug("dropped %.0f ms blip", speech_ms)
            return None
        return TurnEvent("turn_end", audio=audio, reason=reason, silence_ms=silence_ms)


def build_detector_factory(engines_mode: str) -> Callable[[], TurnDetector]:
    """Silero + Smart Turn when available (real engines); loudness-only otherwise (mock engines, missing deps)."""
    if engines_mode != "mock":
        try:
            silero_session = _session(_model_path(SILERO))
            smart = SmartTurn()
            log.info("turn-taking: Silero VAD + Smart Turn v3.2")
            return lambda: TurnDetector(vad=SileroVAD(silero_session), is_complete=smart)
        except Exception as e:  # noqa: BLE001 — ImportError, download failure…
            log.warning("Silero/Smart Turn unavailable (%s); always-listening uses a loudness VAD", e)
    return lambda: TurnDetector(vad=EnergyVAD())
