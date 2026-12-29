"""Long-term memory: one SQLite file, searched lexically (docs/research/04-llm-memory.md §3).

- `memories` holds protocol MemoryItems (fact · episode · self · summary), namespaced by character id.
- Two FTS5 indexes over the text: `unicode61` words (Devanagari-safe: combining marks count as letters) and `trigram`
  (romanised Hinglish spelled many ways, "chai"/"chaai", and typos). Search fuses both with reciprocal-rank fusion
  (k=60, trigram weighted 0.5), then weights by importance and recency, as the research design picks.
- Replaced facts are kept with `valid_to` set ("you used to…"), hidden from search and listing.
- Local EmbeddingGemma or Qwen vectors add semantic matches when the model and sqlite-vec are installed.

Timestamps are milliseconds since the epoch.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

KINDS = ("fact", "episode", "self", "summary")
RRF_K = 60
W_WORDS, W_TRIGRAM = 1.0, 0.5
HALF_LIFE_DAYS = 30.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories(
  rowid INTEGER PRIMARY KEY,
  id TEXT UNIQUE NOT NULL,
  namespace TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL CHECK(kind IN ('fact','episode','self','summary')),
  text TEXT NOT NULL,
  confidence REAL,
  importance REAL,
  emotion TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  source_turn_id TEXT,
  valid_to INTEGER,
  superseded_by TEXT,
  last_accessed INTEGER,
  access_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS memory_vectors(id TEXT PRIMARY KEY,model TEXT NOT NULL,vec BLOB NOT NULL);
CREATE TRIGGER IF NOT EXISTS vectors_delete AFTER DELETE ON memories BEGIN
  DELETE FROM memory_vectors WHERE id=old.id;
END;
CREATE TRIGGER IF NOT EXISTS vectors_edit AFTER UPDATE OF text,namespace,valid_to ON memories BEGIN
  DELETE FROM memory_vectors WHERE id=old.id;
END;
CREATE INDEX IF NOT EXISTS memories_ns ON memories(namespace, valid_to, updated_at);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  text, content='memories', content_rowid='rowid',
  tokenize="unicode61 remove_diacritics 0 categories 'L* N* Co M*'");
CREATE VIRTUAL TABLE IF NOT EXISTS memories_tri USING fts5(
  text, content='memories', content_rowid='rowid', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, text) VALUES (new.rowid, new.text);
  INSERT INTO memories_tri(rowid, text) VALUES (new.rowid, new.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
  INSERT INTO memories_tri(memories_tri, rowid, text) VALUES ('delete', old.rowid, old.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
  INSERT INTO memories_tri(memories_tri, rowid, text) VALUES ('delete', old.rowid, old.text);
  INSERT INTO memories_fts(rowid, text) VALUES (new.rowid, new.text);
  INSERT INTO memories_tri(rowid, text) VALUES (new.rowid, new.text);
END;
"""

_COLS = (
    "id, namespace, kind, text, confidence, importance, emotion, created_at, updated_at, source_turn_id, "
    "valid_to, last_accessed"
)
# Python's \w misses Indic vowel signs and viramas (Mc/Mn), which would cut "चाय" into "च" and "य": count the Indic
# script blocks (Devanagari to Sinhala) as word characters too.
_WORD = re.compile(r"(?:\w|[\u0900-\u0DFF])+")


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Memory:
    id: str
    kind: str
    text: str
    namespace: str = ""
    confidence: float | None = None
    importance: float | None = None
    emotion: str | None = None
    created_at: int = field(default_factory=now_ms)
    updated_at: int = field(default_factory=now_ms)
    source_turn_id: str | None = None
    valid_to: int | None = None
    last_accessed: int | None = None

    def to_item(self) -> dict:
        """The protocol MemoryItem (camelCase; optional fields only when set)."""
        item = {
            "id": self.id,
            "kind": self.kind,
            "text": self.text,
            "namespace": self.namespace,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }
        for key, value in (
            ("confidence", self.confidence),
            ("importance", self.importance),
            ("emotion", self.emotion),
            ("sourceTurnId", self.source_turn_id),
        ):
            if value is not None:
                item[key] = value
        return item


def _to_ms(t: float | int | None) -> int | None:
    """The app may send seconds or milliseconds (DECISIONS 2026-11-26 M5: below 1e12 is seconds)."""
    if t is None:
        return None
    return int(t * 1000) if t < 1e12 else int(t)


def _fts_query(text: str, min_len: int = 1) -> str | None:
    """An FTS5 MATCH string that ORs the words of `text`, each quoted, so user text can't be a syntax error."""
    words = [w for w in _WORD.findall(text.lower()) if len(w) >= min_len]
    words = list(dict.fromkeys(words))[:24]
    return " OR ".join('"' + w.replace('"', "") + '"' for w in words) or None


class MemoryStore:
    def __init__(self, path: str | Path = ":memory:", embed_model: str | None = None) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._db.execute("PRAGMA journal_mode=WAL")

        self.embed = None
        self._closed = False
        if embed_model:
            self._enable_vectors(embed_model)

    def _enable_vectors(self, model: str) -> None:
        """Load only the bundled sqlite-vec library, with extension loading disabled afterwards."""
        try:
            import sqlite_vec

            from .semantic import LocalEmbeddings

            self._db.enable_load_extension(True)
            try:
                sqlite_vec.load(self._db)
            finally:
                self._db.enable_load_extension(False)
            self.embed = LocalEmbeddings(model)
        except (ImportError, AttributeError, OSError, sqlite3.Error, ValueError):
            logging.getLogger(__name__).warning("Local embeddings unavailable, using lexical recall")

    def index_pending(self, limit=32) -> int:
        """Embed a bounded batch outside the DB lock. Recheck text before inserting after an edit or deletion."""
        if not self.embed:
            return 0
        with self._lock:
            if self._closed:
                return 0
            rows = self._db.execute(
                "SELECT m.id,m.text FROM memories m LEFT JOIN memory_vectors v ON m.id=v.id AND v.model=? "
                "WHERE v.id IS NULL AND m.valid_to IS NULL ORDER BY m.updated_at DESC LIMIT ?",
                (self.embed.model, limit),
            ).fetchall()
        vectors = self.embed.encode([r["text"] for r in rows])
        if not vectors:
            return 0
        with self._lock:
            if self._closed:
                return 0
            with self._db:
                result = self._db.executemany(
                    "INSERT OR REPLACE INTO memory_vectors SELECT id, ?, ? FROM memories "
                    "WHERE id=? AND text=? AND valid_to IS NULL",
                    [(self.embed.model, v, r["id"], r["text"]) for r, v in zip(rows, vectors, strict=True)],
                )
                return result.rowcount

    def recall(self, text: str, namespace: str, k: int) -> list[Memory]:
        """Blend lexical and semantic matches. Reserve room for at most two enduring core facts."""
        if not namespace.strip() or k <= 0:
            return []
        vector = None
        if self.embed:
            with self._lock:
                exists = self._db.execute(
                    "SELECT 1 FROM memory_vectors v JOIN memories m ON m.id=v.id WHERE m.namespace=? "
                    "AND v.model=? AND m.valid_to IS NULL LIMIT 1",
                    (namespace, self.embed.model),
                ).fetchone()
            if exists and (encoded := self.embed.encode([text], query=True)):
                vector = encoded[0]
        matches = self.search(text, namespace=namespace, k=k, vector=vector)
        with self._lock:
            core = self._db.execute(
                f"SELECT {_COLS} FROM memories WHERE namespace=? AND valid_to IS NULL "
                "AND (kind='self' OR (kind='fact' AND importance>=0.9)) "
                "ORDER BY importance DESC,updated_at DESC LIMIT 2",
                (namespace,),
            ).fetchall()
        ranked = [*matches[:1], *(self._row(r) for r in core), *matches[1:]]
        return list({m.id: m for m in ranked}.values())[:k]

    def consolidate(self, namespace: str) -> str:
        """Merge exact repeats within one kind, then build an extractive digest from the live rows.

        Never persist a second copy of the digest. Editing or forgetting a source changes it immediately.
        """
        if not namespace.strip():
            return ""
        with self._lock, self._db:
            rows = self._db.execute(
                "SELECT id,kind,text FROM memories WHERE namespace=? AND valid_to IS NULL "
                "ORDER BY coalesce(importance,0.5) DESC,updated_at DESC LIMIT 200",
                (namespace,),
            ).fetchall()
            kept = {}
            for row in rows:
                key = (row["kind"], " ".join(row["text"].split()))
                if key in kept:
                    self._db.execute(
                        "UPDATE memories SET superseded_by=?,valid_to=? WHERE id=?", (kept[key], now_ms(), row["id"])
                    )
                else:
                    kept[key] = row["id"]
        return self.digest(namespace)

    def digest(self, namespace: str) -> str:
        """A short character-specific summary. Old, rarely used episodes naturally lose priority."""
        with self._lock:
            rows = self._db.execute(
                "SELECT text FROM memories WHERE namespace=? AND valid_to IS NULL AND kind IN ('episode','summary') "
                "ORDER BY (coalesce(last_accessed,updated_at)+coalesce(importance,0.5)*?) DESC LIMIT 3",
                (namespace, HALF_LIFE_DAYS * 86_400_000),
            ).fetchall()
        return " · ".join(r["text"][:160] for r in rows)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._db.close()
        if self.embed:
            self.embed.close()

    # ---------- protocol operations ----------

    def query(
        self, q: str = "", kind: str | None = None, namespace: str | None = None, limit: int = 40, offset: int = 0
    ) -> tuple[list[Memory], int]:
        """memory.query: newest first, or best match first when `q` is given. Returns a page and the total."""
        limit, offset = max(1, min(limit or 40, 200)), max(0, offset or 0)
        if q.strip():
            ranked = self.search(q, namespace=namespace, kind=kind, k=1000, touch=False)
            return ranked[offset : offset + limit], len(ranked)
        where, args = self._filters(kind, namespace)
        with self._lock:
            total = self._db.execute(f"SELECT count(*) FROM memories WHERE {where}", args).fetchone()[0]
            rows = self._db.execute(
                f"SELECT {_COLS} FROM memories WHERE {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        return [self._row(r) for r in rows], total

    def upsert(self, item: dict) -> Memory:
        """memory.upsert: edit an item by id, or add it (a missing id gets one). Raises ValueError on bad input."""
        text = str(item.get("text") or "").strip()
        kind = item.get("kind") or "fact"
        if not text:
            raise ValueError("a memory needs text")
        if kind not in KINDS:
            raise ValueError(f"unknown memory kind {kind!r}")
        mid = str(item.get("id") or uuid.uuid4().hex)
        now = now_ms()
        with self._lock, self._db:
            existing = self._db.execute("SELECT created_at FROM memories WHERE id = ?", (mid,)).fetchone()
            fields = {
                "namespace": item.get("namespace") or "",
                "kind": kind,
                "text": text,
                "confidence": item.get("confidence"),
                "importance": item.get("importance"),
                "emotion": item.get("emotion"),
                "updated_at": _to_ms(item.get("updatedAt")) or now,
                "source_turn_id": item.get("sourceTurnId"),
            }
            if existing:
                sets = ", ".join(f"{k} = ?" for k in fields)
                self._db.execute(f"UPDATE memories SET {sets} WHERE id = ?", [*fields.values(), mid])
            else:
                fields["created_at"] = _to_ms(item.get("createdAt")) or now
                cols = ", ".join(["id", *fields])
                marks = ", ".join("?" * (len(fields) + 1))
                self._db.execute(f"INSERT INTO memories({cols}) VALUES ({marks})", [mid, *fields.values()])
        return self.get(mid)  # type: ignore[return-value]

    def delete(self, ids: list[str]) -> int:
        """memory.delete: hard delete (the indexes follow through the triggers)."""
        if not ids:
            return 0
        with self._lock, self._db:
            cur = self._db.execute(f"DELETE FROM memories WHERE id IN ({','.join('?' * len(ids))})", ids)
        return cur.rowcount

    def get(self, mid: str) -> Memory | None:
        with self._lock:
            row = self._db.execute(f"SELECT {_COLS} FROM memories WHERE id = ?", (mid,)).fetchone()
        return self._row(row) if row else None

    # ---------- the core's own use ----------

    def add(
        self,
        namespace: str,
        kind: str,
        text: str,
        importance: float | None = None,
        confidence: float | None = None,
        source_turn_id: str | None = None,
    ) -> Memory:
        return self.upsert(
            {
                "namespace": namespace,
                "kind": kind,
                "text": text,
                "importance": importance,
                "confidence": confidence,
                "sourceTurnId": source_turn_id,
            }
        )

    def supersede(
        self,
        old_id: str,
        namespace: str,
        text: str,
        kind: str = "fact",
        importance: float | None = None,
        source_turn_id: str | None = None,
    ) -> Memory:
        """Replace a memory with a newer one; the old one is kept, hidden, pointing at the new one."""
        old = self.get(old_id)
        new = self.add(
            namespace,
            kind,
            text,
            importance if importance is not None else (old.importance if old else None),
            source_turn_id=source_turn_id,
        )
        with self._lock, self._db:
            self._db.execute(
                "UPDATE memories SET valid_to = ?, superseded_by = ? WHERE id = ?", (now_ms(), new.id, old_id)
            )
        return new

    def search(
        self,
        text: str,
        namespace: str | None = None,
        kind: str | None = None,
        k: int = 8,
        touch: bool = True,
        vector: bytes | None = None,
    ) -> list[Memory]:
        """Best current memories for `text`: RRF over word and trigram matches × importance × recency."""
        words, tri = _fts_query(text), _fts_query(text, min_len=3)
        if not words:
            return []
        where, args = self._filters(kind, namespace, prefix="m.")
        ranks: dict[int, float] = {}
        with self._lock:
            for table, query, weight in (("memories_fts", words, W_WORDS), ("memories_tri", tri, W_TRIGRAM)):
                if not query:
                    continue
                rows = self._db.execute(
                    f"SELECT m.rowid FROM {table} f JOIN memories m ON m.rowid = f.rowid "
                    f"WHERE {table} MATCH ? AND {where} ORDER BY bm25({table}) LIMIT 60",
                    [query, *args],
                ).fetchall()
                for rank, row in enumerate(rows):
                    ranks[row[0]] = ranks.get(row[0], 0.0) + weight / (RRF_K + rank + 1)
            if vector and self.embed:
                nearest = self._db.execute(
                    f"SELECT m.rowid,vec_distance_cosine(v.vec,?) AS dist FROM memories m "
                    f"JOIN memory_vectors v ON m.id=v.id WHERE {where} AND v.model=? AND length(v.vec)=? "
                    "ORDER BY dist LIMIT 12",
                    [vector, *args, self.embed.model, len(vector)],
                ).fetchall()
                for rank, row in enumerate(nearest):
                    similarity = 1 - row["dist"]
                    if similarity >= 0.45:
                        ranks[row[0]] = ranks.get(row[0], 0.0) + 1.4 * similarity / (RRF_K + rank + 1)
            if not ranks:
                return []
            rows = self._db.execute(
                f"SELECT rowid, {_COLS} FROM memories WHERE rowid IN ({','.join('?' * len(ranks))})", list(ranks)
            ).fetchall()
        now = now_ms()
        scored = []
        for r in rows:
            m = self._row(r)
            age_days = (now - (m.last_accessed or m.updated_at)) / 86_400_000
            recency = 0.5 ** (max(0.0, age_days) / HALF_LIFE_DAYS)
            score = ranks[r["rowid"]] * (1 + 0.3 * (m.importance or 0.5)) * (0.5 + 0.5 * recency)
            scored.append((score, m))
        best = [m for _, m in sorted(scored, key=lambda s: -s[0])[:k]]
        if touch and best:
            with self._lock, self._db:
                self._db.executemany(
                    "UPDATE memories SET last_accessed = ?, access_count = access_count + 1 WHERE id = ?",
                    [(now, m.id) for m in best],
                )
        return best

    # ---------- helpers ----------

    @staticmethod
    def _filters(kind: str | None, namespace: str | None, prefix: str = "") -> tuple[str, list]:
        where, args = [f"{prefix}valid_to IS NULL"], []
        if kind:
            where.append(f"{prefix}kind = ?")
            args.append(kind)
        if namespace:
            where.append(f"{prefix}namespace = ?")
            args.append(namespace)
        return " AND ".join(where), args

    @staticmethod
    def _row(r: sqlite3.Row) -> Memory:
        return Memory(**{k: r[k] for k in Memory.__dataclass_fields__})


def similarity(a: str, b: str) -> float:
    """Trigram Jaccard similarity of two texts, 0..1 (near-duplicate check without embeddings)."""

    def grams(s: str) -> set[str]:
        s = " ".join(_WORD.findall(s.lower()))
        return {s[i : i + 3] for i in range(max(1, len(s) - 2))}

    ga, gb = grams(a), grams(b)
    return len(ga & gb) / len(ga | gb) if ga and gb else 0.0


def contained(a: str, b: str, at_least: float = 0.85) -> bool:
    """Whether nearly every word of `a` also appears in `b` (a says nothing b doesn't)."""
    wa, wb = set(_WORD.findall(a.lower())), set(_WORD.findall(b.lower()))
    return bool(wa) and len(wa & wb) / len(wa) >= at_least


def differs_in_detail(new: str, old: str, at_least: float = 0.85) -> bool:
    """Whether two nearly identical sentences disagree on a number, date or name (both sides have their own)."""
    a, b = _WORD.findall(new), _WORD.findall(old)
    la, lb = {w.lower() for w in a}, {w.lower() for w in b}
    if not la or not lb or len(la & lb) / max(len(la), len(lb)) < at_least:
        return False

    def has_detail(words: list[str], other: set[str]) -> bool:
        # a digit, or a capitalised word other than the one that starts the sentence
        return any(
            w.lower() not in other and (any(c.isdigit() for c in w) or (i > 0 and w[0].isupper()))
            for i, w in enumerate(words)
        )

    return has_detail(a, lb) and has_detail(b, la)
