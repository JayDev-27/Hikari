"""Local Voice Lab operations. Only the event loop writes the database or publishes a fit."""

import asyncio
import json
import logging
import re
import sqlite3
import uuid

import numpy as np

from ..audio import TTS_RATE
from .adapter import Fit
from .dataset import clip, consent, database, evaluation
from .script import script

log = logging.getLogger("hikari.voicelab")
MIN_CLIPS = 12


class VoiceLab:
    def __init__(self, path, tts, publish):
        self.db = database(path)
        self.tts = tts
        self.engine = getattr(tts, "inner", tts)
        self.publish = publish
        self.jobs: dict[str, asyncio.Task] = {}
        self.progress: dict[str, float] = {}
        self.pending: dict[str, str] = {}
        chosen = self.db.execute("SELECT weights FROM voices WHERE selected=1 AND consent IS NOT NULL").fetchone()
        if chosen and self.supported:
            self.select(json.loads(chosen["weights"]))

    def select(self, weights):
        self.engine.select_adapter(weights)
        if clear := getattr(self.tts, "clear", None):
            clear()

    @property
    def supported(self):
        return hasattr(self.engine, "select_adapter")

    async def close(self):
        for job in self.jobs.values():
            job.cancel()
        await asyncio.gather(*self.jobs.values(), return_exceptions=True)
        self.db.close()

    def voice(self, row):
        vid = row["id"]
        info = json.loads(row["consent"] or "{}")
        n, size = self.db.execute("SELECT count(*),sum(length(pcm)) FROM clips WHERE voice=?", (vid,)).fetchone()
        status = "ready" if row["weights"] else "recording" if info else "consent"
        return {
            "id": vid,
            "name": row["name"],
            "language": row["language"],
            "clips": n,
            "minClips": MIN_CLIPS,
            "targetClips": len(script(row["language"])),
            "minutes": (size or 0) / (2 * TTS_RATE * 60),
            "consentOk": bool(info),
            "owner": info.get("owner"),
            "speakerName": info.get("speakerName"),
            "progress": self.progress.get(vid, 0),
            "status": "training" if vid in self.jobs else status,
            "selected": bool(row["selected"] and self.supported),
        }

    def row(self, vid):
        row = self.db.execute("SELECT * FROM voices WHERE id=?", (vid,)).fetchone()
        if not row:
            raise ValueError("Unknown voice.")
        return row

    def listing(self):
        return {"voices": [self.voice(row) for row in self.db.execute("SELECT * FROM voices ORDER BY rowid")]}

    async def handle(self, op, vid, data, send):
        d = data if isinstance(data, dict) else {}
        try:
            with self.db:
                replies = self.request(op, vid, d)
        except (ValueError, sqlite3.Error) as e:
            reason = str(e) if isinstance(e, ValueError) else "Could not save Voice Lab data."
            if op == "consent.record":
                replies = [("consent.check", {"ok": False, "reason": reason})]
            elif op == "clip.saved":
                replies = [
                    ("clip.ack", {"ok": False, "reason": reason, "lineId": d.get("lineId"), "take": d.get("take")})
                ]
            else:
                replies = [("error", {"about": op, "message": reason})]
        for name, body in replies:
            await send({"op": name, "data": body, **({"voiceId": vid} if vid else {})})

    def request(self, op, vid, d):
        sql = self.db.execute
        if op == "voices.list":
            return [(op, self.listing())]
        if not vid or not re.fullmatch(r"[a-z0-9_-]{1,64}", vid):
            raise ValueError("Invalid voice ID.")
        if op == "voice.create":
            name, lang = d.get("name"), d.get("language")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or lang not in ("hi", "en", "hinglish"):
                raise ValueError("Choose a name and script language.")
            sql("INSERT INTO voices(id,name,language) VALUES(?,?,?)", (vid, name.strip(), lang))
            return [("voice.updated", {"voice": self.voice(self.row(vid))})]
        row = self.row(vid)
        if op == "consent.check":
            return [(op, json.loads(row["consent"] or '{"ok":false}'))]
        if op == "train.cancel":
            if job := self.jobs.pop(vid, None):
                self.progress.pop(vid, None)
                job.cancel()
                return [
                    ("train.progress", {"stage": "cancelled", "progress": 0}),
                    ("voice.updated", {"voice": self.voice(row)}),
                ]
            return []
        if op == "voice.delete":
            if job := self.jobs.pop(vid, None):
                job.cancel()
            self.pending.pop(vid, None)
            self.progress.pop(vid, None)
            sql("DELETE FROM voices WHERE id=?", (vid,))
            if row["selected"] and self.supported:
                self.select(None)
            return [("voice.deleted", {})]
        if op == "consent.record":
            if row["consent"]:
                return [("consent.check", json.loads(row["consent"]))]
            info = consent(d)
            sql("UPDATE voices SET consent=?, evidence=? WHERE id=?", (json.dumps(info), json.dumps(d), vid))
            return [("consent.check", info), ("voice.updated", {"voice": self.voice(self.row(vid))})]
        if not row["consent"]:
            raise ValueError("Record consent first.")
        lang = row["language"]
        lines = script(lang)
        if op == "script.get":
            recorded = [r["line"] for r in sql("SELECT line FROM clips WHERE voice=?", (vid,))]
            return [
                (
                    op,
                    {"lines": [{"id": k, "text": v, "language": lang} for k, v in lines.items()], "recorded": recorded},
                )
            ]
        if vid in self.jobs:
            raise ValueError("Wait for training to finish or cancel it.")
        if op == "clip.saved":
            line = d.get("lineId")
            if not isinstance(line, str) or line not in lines or d.get("text") != lines[line]:
                raise ValueError("This line is not in the script.")
            pcm = clip(d).tobytes()
            if sql("SELECT 1 FROM clips WHERE voice=? AND line<>? AND pcm=?", (vid, line, pcm)).fetchone():
                raise ValueError("Record each line separately.")
            sql("INSERT OR REPLACE INTO clips VALUES(?,?,?,?)", (vid, line, lines[line], pcm))
            sql("UPDATE voices SET weights=NULL, report=NULL, selected=0 WHERE id=?", (vid,))
            self.pending.pop(vid, None)
            if row["selected"] and self.supported:
                self.select(None)
            v = self.voice(self.row(vid))
            return [
                ("clip.ack", {"lineId": line, "ok": True, "take": d.get("take"), "clips": v["clips"]}),
                ("voice.updated", {"voice": v}),
            ]
        if op == "train.start":
            if self.jobs:
                raise ValueError("Another training job is running.")
            if not self.supported:
                raise ValueError("Select local Kokoro for voice training.")
            if self.voice(row)["clips"] < MIN_CLIPS:
                raise ValueError(f"Record at least {MIN_CLIPS} different lines.")
            self.jobs[vid] = asyncio.create_task(self.train(vid, lang))
            return [("train.progress", {"stage": "queued", "progress": 0})]
        if not row["weights"]:
            raise ValueError("Train this voice first.")
        if op == "voice.select":
            if not self.supported:
                raise ValueError("Select local Kokoro for voice adaptation.")
            active = d.get("selected") is True
            sql("UPDATE voices SET selected=0")
            sql("UPDATE voices SET selected=? WHERE id=?", (active, vid))
            self.select(json.loads(row["weights"]) if active else None)
            return [("voices.list", self.listing())]
        report = json.loads(row["report"])
        if op == "eval.get":
            if d.get("rerun"):
                if self.jobs or not self.supported:
                    raise ValueError("Evaluation needs an available local Kokoro engine.")
                self.jobs[vid] = asyncio.create_task(self.train(vid, lang, json.loads(row["weights"])))
                return []
            return [("eval.report", report)]
        if op == "ab.next":
            pair = self.pending[vid] = uuid.uuid4().hex
            return [("ab.pair", {"pairId": pair, "text": report["samples"][0]["text"], "samples": report["samples"]})]
        if op == "ab.result":
            pair = self.pending.get(vid)
            shown = d.get("shown")
            choice = d.get("choice")
            if (
                not pair
                or pair != d.get("pairId")
                or d.get("listened") != {"A": True, "B": True}
                or (
                    choice not in ("A", "B", "same")
                    or shown not in ({"A": "base", "B": "adapter"}, {"B": "base", "A": "adapter"})
                    or d.get("preferred") != shown.get(choice)
                )
            ):
                raise ValueError("Invalid or expired comparison.")
            sql("INSERT INTO comparisons VALUES(?,?,?)", (vid, pair, json.dumps(d)))
            self.pending.pop(vid)
            return []
        raise ValueError("Unknown Voice Lab operation.")

    async def train(self, vid, lang, weights=None):
        async def emit(op, data):
            await self.publish({"op": op, "voiceId": vid, "data": data})

        async def progress(stage, value, **extra):
            self.progress[vid] = value
            await emit("train.progress", {"stage": stage, "progress": value, **extra})

        rerun = weights is not None
        try:
            clips = self.db.execute("SELECT text,pcm FROM clips WHERE voice=? ORDER BY line", (vid,)).fetchall()

            def samples(row):
                return np.frombuffer(row["pcm"], dtype="<i2").astype(np.float32) / 32768

            held = clips.pop()
            if not rerun:
                await progress("preparing", 0)
                fit = await asyncio.to_thread(Fit)
                for i, row in enumerate(clips, 1):
                    loss = await asyncio.to_thread(fit.step, self.engine, row["text"], samples(row))
                    await progress("training", 0.9 * i / len(clips), step=i, totalSteps=len(clips), loss=loss)
                weights = fit.weights()
                await progress("evaluating", 0.92)
            report = await asyncio.to_thread(evaluation, self.engine, held["text"], lang, weights, samples(held))
            with self.db:
                row = self.row(vid)
                self.db.execute(
                    "UPDATE voices SET weights=?, report=? WHERE id=?",
                    (json.dumps(weights, allow_nan=False), json.dumps(report), vid),
                )
                if row["selected"]:
                    self.select(weights)
            self.pending.pop(vid, None)
            if not rerun:
                await progress("done", 1)
            await emit("eval.report", report)
        except asyncio.CancelledError:
            if self.jobs.get(vid) is asyncio.current_task():
                await progress("cancelled", 0)
        except Exception:
            log.exception("Local voice fit failed")
            if rerun:
                await emit(
                    "error", {"about": "eval.get", "message": "Evaluation failed. The previous report is available."}
                )
            else:
                await progress("failed", 0, message="Check that Kokoro and its local voices are installed.")
        finally:
            if self.jobs.get(vid) is asyncio.current_task():
                self.jobs.pop(vid)
                self.progress.pop(vid, None)
                await emit("voice.updated", {"voice": self.voice(self.row(vid))})
