"""Long-term memory: the store, extraction, and the hub's protocol + turn integration (mock engines)."""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from hikari_core.config import Config
from hikari_core.engines import Engines
from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
from hikari_core.memory.extract import apply_ops, build_prompt, extract, parse_ops
from hikari_core.memory.store import MemoryStore, similarity
from hikari_core.protocol import PROTOCOL_VERSION
from hikari_core.server import create_app


@pytest.fixture
def store():
    s = MemoryStore()
    yield s
    s.close()


# ---------- store ----------


def test_upsert_query_edit_delete(store):
    a = store.add("mao", "fact", "The user's name is Riya.", importance=0.9)
    store.add("mao", "fact", "The user loves masala chai.")
    store.add("reze", "fact", "The user plays guitar.")
    items, total = store.query(namespace="mao")
    assert total == 2 and items[0].text == "The user loves masala chai."  # newest first
    store.upsert({**a.to_item(), "text": "The user's name is Riya Sharma.", "updatedAt": time.time()})  # seconds
    assert store.get(a.id).text == "The user's name is Riya Sharma." and store.get(a.id).updated_at > 1e12
    assert store.query(q="Sharma")[0][0].id == a.id  # the index followed the edit
    assert store.delete([a.id, "missing"]) == 1
    assert store.query(q="Sharma") == ([], 0) and store.query()[1] == 2  # all namespaces


def test_upsert_rejects_bad_items(store):
    with pytest.raises(ValueError):
        store.upsert({"kind": "fact", "text": "  "})
    with pytest.raises(ValueError):
        store.upsert({"kind": "wish", "text": "x"})


def test_search_hindi_and_romanised_hinglish(store):
    store.add("mao", "fact", "उपयोगकर्ता को अदरक वाली चाय पसंद है।")
    store.add("mao", "fact", "User ki behen ka naam Priya hai.")
    store.add("mao", "fact", "The user works as a nurse in Pune.")
    assert "चाय" in store.search("मुझे चाय बना दो", namespace="mao")[0].text
    # trigram: a different romanisation still finds it ("behan" vs "behen")
    assert "Priya" in store.search("meri behan kal aa rahi hai", namespace="mao")[0].text
    assert store.search("nurse", namespace="mao")[0].text.endswith("Pune.")
    assert store.search("nurse", namespace="reze") == []  # namespaced
    assert store.search("?!") == []  # punctuation only: no FTS syntax error


def test_search_weights_importance_and_hides_superseded(store):
    old = store.add("mao", "fact", "The user lives in Delhi.", importance=0.5)
    new = store.supersede(old.id, "mao", "The user moved to Bengaluru from Delhi.")
    hits = store.search("where does the user live Delhi", namespace="mao")
    assert [m.id for m in hits] == [new.id]  # the old fact is kept but hidden
    assert store.get(old.id).valid_to is not None and store.query(namespace="mao")[1] == 1
    store.add("mao", "fact", "The user likes Delhi street food.", importance=0.1)
    store.add("mao", "fact", "The user was born in Delhi.", importance=1.0)
    assert store.search("Delhi", namespace="mao")[0].text == "The user was born in Delhi."


def test_query_paging_and_kind(store):
    for i in range(5):
        store.add("mao", "fact" if i % 2 else "self", f"memory number {i} about tea")
    page, total = store.query(q="tea", namespace="mao", limit=2, offset=2)
    assert total == 5 and len(page) == 2
    assert store.query(kind="self", namespace="mao")[1] == 3


def test_store_persists_to_a_file(tmp_path):
    path = tmp_path / "sub" / "memory.sqlite3"
    s = MemoryStore(path)
    s.add("mao", "fact", "The user has a cat named Momo.")
    s.close()
    s = MemoryStore(path)
    assert s.search("cat", namespace="mao")[0].text == "The user has a cat named Momo."
    s.close()


def test_to_item_is_a_valid_protocol_item(store, assert_valid):
    from hikari_core.protocol import MemoryItem

    m = store.add("mao", "self", "Mao likes rainy days.", importance=0.4, source_turn_id="t1")
    item = MemoryItem.model_validate(m.to_item())
    assert item.sourceTurnId == "t1" and item.kind == "self"


# ---------- extraction ----------


def test_parse_ops_tolerates_fences_prose_and_junk():
    reply = """<think>hmm</think>Sure! Here you go:
```json
[{"op": "add", "kind": "fact", "text": "The user's name is Riya.", "importance": 0.9},
 {"op": "add", "kind": "wish", "text": "Kind falls back to fact."},
 {"op": "update", "id": "m1", "text": "The user moved to Pune.", "importance": "high"},
 {"op": "update", "id": "nope", "text": "Unknown id is ignored."},
 {"op": "delete", "id": "m1", "text": "Unsupported op is ignored."},
 {"op": "add", "text": ""}, 5, "x"]
```"""
    ops = parse_ops(reply, {"m1"})
    assert [(o.op, o.kind, o.text) for o in ops] == [
        ("add", "fact", "The user's name is Riya."),
        ("add", "fact", "Kind falls back to fact."),
        ("update", "fact", "The user moved to Pune."),
    ]
    assert ops[0].importance == 0.9 and ops[2].importance is None and ops[2].id == "m1"
    assert parse_ops("no json here", set()) == [] and parse_ops("[not json", set()) == []


def test_apply_ops_skips_duplicates_and_refines(store):
    from hikari_core.memory.extract import Op

    first = apply_ops(store, "mao", [Op("add", "The user loves masala chai.")])
    again = apply_ops(store, "mao", [Op("add", "The user loves masala chai")])
    assert len(first) == 1 and again == [] and store.query(namespace="mao")[1] == 1
    assert similarity("The user loves masala chai.", "The user loves masala chai") > 0.8


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("The user has an exam on 12 December 2026", "The user has an exam on 14 December 2026"),
        ("The user's flight to Delhi is on 5 January 2027", "The user's flight to Mumbai is on 5 January 2027"),
        (
            "The user has a dentist appointment on 3 January 2027 at 10:00",
            "The user has a dentist appointment on 3 January 2027 at 11:00",
        ),
        ("The user works at Infosys in Pune as a designer", "The user works at Wipro in Pune as a designer"),
    ],
)
def test_apply_ops_replaces_a_fact_whose_detail_changed(store, old, new):
    from hikari_core.memory.extract import Op

    store.add("mao", "fact", old)
    apply_ops(store, "mao", [Op("add", new)])
    items, total = store.query(namespace="mao")
    assert total == 1 and items[0].text == new


def test_apply_ops_keeps_true_repeats_and_different_likes(store):
    from hikari_core.memory.extract import Op

    store.add("mao", "fact", "The user moved from Delhi, lives in Pune")
    store.add("mao", "fact", "The user likes Naruto")
    assert apply_ops(store, "mao", [Op("add", "The user lives in Pune")]) == []
    apply_ops(store, "mao", [Op("add", "The user likes Bleach")])
    assert store.query(namespace="mao")[1] == 3  # two likes can both be true


def test_extract_end_to_end_with_a_scripted_llm(store):
    old = store.add("mao", "fact", "The user lives in Delhi.")

    class Scripted(MockLLM):
        prompts: list[str] = []

        async def stream(self, messages):
            self.prompts.append(messages[-1]["content"])
            yield (
                f'[{{"op": "update", "id": "{old.id}", "text": "The user moved to Pune."}},'
                '{"op": "add", "kind": "fact", "text": "The user has a dog named Bruno.", "importance": 0.7}]'
            )

    llm = Scripted()
    exchanges = [
        {"role": "user", "content": "I moved to Pune from Delhi with my dog Bruno"},
        {"role": "assistant", "content": "Oh wow, Pune! Bruno must love it."},
    ]
    done = asyncio.run(extract(llm, store, "mao", "Mao", exchanges))
    assert len(done) == 2
    assert old.id in llm.prompts[0] and "Mao: Oh wow, Pune!" in llm.prompts[0]  # existing memories + transcript
    texts = {m.text for m in store.query(namespace="mao")[0]}
    assert texts == {"The user moved to Pune.", "The user has a dog named Bruno."}


def test_prompt_names_the_character_and_today():
    from datetime import datetime

    p = build_prompt("Reze", [{"role": "user", "content": "hi"}], [], now=datetime(2026, 12, 10))
    assert "Reze's long-term memory" in p and "(none)" in p and "Today is Thursday 10 December 2026" in p


# ---------- hub ----------


def env(type_: str, payload: dict, **kw) -> dict:
    return {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload, **kw}


class MemoryLLM(MockLLM):
    """Replies like MockLLM to turns; answers extraction prompts with a scripted memory."""

    def __init__(self, memories: str = '[{"op": "add", "kind": "fact", "text": "The user loves masala chai."}]'):
        super().__init__()
        self.memories = memories
        self.calls: list[list[dict]] = []
        self.primed = 0

    async def stream(self, messages):
        self.calls.append(messages)
        if "long-term memory" in messages[-1]["content"]:
            yield self.memories
            return
        async for d in super().stream(messages):
            yield d

    async def prime(self, system, history=None):
        self.primed += 1


def make(llm=None, **cfg):
    llm = llm or MemoryLLM()
    app = create_app(
        Config(engines="mock", **cfg), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False
    )
    return TestClient(app), llm, app.state.hub


def hello(ws):
    ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
    ws.receive_json()


def until_done(ws):
    """Until this turn completes (a stray tts.end from cancelling the previous turn's tail doesn't count)."""
    while True:
        f = ws.receive_json()
        if f["type"] == "tts.end" and f["payload"]["reason"] in ("complete", "error"):
            return


def sync(ws, tag="s"):
    ws.send_json(env("memory.query", {"q": "zzz-sync"}, id=tag))
    while ws.receive_json().get("replyTo") != tag:
        pass


def test_memories_window_round_trip(assert_valid):
    client, _, hub = make()
    hub.memory.add("mao", "fact", "The user's name is Riya.")
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("memory.query", {"namespace": "mao", "limit": 40, "offset": 0}, id="q1"))
        r1 = ws.receive_json()
        item = r1["payload"]["items"][0]
        ws.send_json(env("memory.upsert", {**item, "text": "The user's name is Riya Sharma."}, id="u1"))
        ws.send_json(env("memory.query", {"q": "Sharma"}, id="q2"))
        r2 = ws.receive_json()
        ws.send_json(env("memory.delete", {"ids": [item["id"]]}, id="d1"))
        ws.send_json(env("memory.query", {"q": "", "namespace": "mao"}, id="q3"))
        r3 = ws.receive_json()
    assert r1["replyTo"] == "q1" and r1["payload"]["total"] == 1
    assert r2["replyTo"] == "q2" and r2["payload"]["items"][0]["text"] == "The user's name is Riya Sharma."
    assert r3["replyTo"] == "q3" and r3["payload"] == {"items": [], "total": 0}
    assert_valid([r1, r2, r3])


def test_memory_failures_are_reported_for_rollback():
    client, _, _ = make(memory=False)
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("memory.query", {"q": "x"}, id="q1"))
        e1 = ws.receive_json()
        ws.send_json(env("memory.upsert", {"id": "a", "kind": "fact", "text": "x"}, id="u1"))
        e2 = ws.receive_json()
    assert e1["payload"]["code"] == "memory.query_failed" and e1["replyTo"] == "q1"
    assert e2["payload"]["code"] == "memory.upsert_failed"


def test_recalled_memories_go_with_the_message_not_the_cached_prefix():
    client, llm, hub = make()
    hub.memory.add("hikari", "fact", "The user loves masala chai.")
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "Should I make chai now?"}))
        until_done(ws)
        ws.send_json(env("text.in", {"text": "Okay."}))
        until_done(ws)
    first, second = llm.calls[0], llm.calls[1]
    assert "masala chai" in first[-1]["content"] and "Things you remember" in first[-1]["content"]
    assert "masala chai" not in first[0]["content"]  # not in the system prompt
    assert second[1] == {"role": "user", "content": "Should I make chai now?"}  # history keeps the bare text
    assert second[0] == first[0]


def test_quiet_conversation_is_turned_into_memories_then_reprimed():
    client, llm, hub = make(memory_idle_s=0.05)
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("character.select", {"id": "mao", "displayName": "Mao", "persona": "# Mao"}))
        ws.send_json(env("text.in", {"text": "echo: I just love masala chai."}))
        until_done(ws)
        primed_before = llm.primed
        deadline = time.time() + 3
        while time.time() < deadline and not hub.memory.query(namespace="mao")[1]:
            sync(ws)
            time.sleep(0.05)
        sync(ws, "after")
        remembered = [m.text for m in hub.memory.query(namespace="mao")[0]]
    assert remembered == ["The user loves masala chai."]
    prompt = next(c for c in llm.calls if "long-term memory" in c[-1]["content"])[-1]["content"]
    assert "Mao's long-term memory" in prompt and "User: echo: I just love masala chai." in prompt
    assert llm.primed > primed_before and not hub.memory_pending  # re-primed, nothing left


def test_a_new_turn_cancels_extraction_and_keeps_the_exchanges():
    class SlowMemoryLLM(MemoryLLM):
        async def stream(self, messages):
            if "long-term memory" in messages[-1]["content"]:
                await asyncio.sleep(0.5)
            async for d in super().stream(messages):
                yield d

    client, llm, hub = make(SlowMemoryLLM(), memory_idle_s=0.01)
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "echo: My dog is Bruno."}))
        until_done(ws)
        sync(ws)
        time.sleep(0.1)  # extraction has started and is waiting on the slow LLM
        ws.send_json(env("text.in", {"text": "echo: And my cat is Momo."}))
        until_done(ws)
        sync(ws, "x")
        pending = [m["content"] for m in hub.memory_pending["hikari"][1]]
        written = hub.memory.query()[1]
    assert "echo: My dog is Bruno." in pending and "echo: And my cat is Momo." in pending
    assert written == 0  # nothing half-written


def test_memory_off_means_no_recall_and_no_pending():
    client, llm, hub = make(memory=False)
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("text.in", {"text": "echo: Remember chai."}))
        until_done(ws)
    assert hub.memory is None and not hub.memory_pending
    assert "Things you remember" not in llm.calls[0][-1]["content"]


def test_cli_memory_flags(monkeypatch, tmp_path):
    from hikari_core.config import DEFAULT_MEMORY_DB, from_env_and_args

    monkeypatch.delenv("HIKARI_MEMORY_DB", raising=False)
    monkeypatch.delenv("HIKARI_MEMORY", raising=False)
    cfg = from_env_and_args([])
    assert cfg.memory and cfg.memory_db == str(DEFAULT_MEMORY_DB) and "Application Support" in cfg.memory_db
    assert not from_env_and_args(["--no-memory"]).memory
    assert from_env_and_args(["--memory-db", str(tmp_path / "m.db")]).memory_db.endswith("m.db")
    assert Config().memory_db == ":memory:"  # the dataclass default never touches the disk (tests)


def test_stale_desktop_edit_cannot_recreate_a_forgotten_memory():
    client, _, hub = make()
    item = hub.memory.add("hikari", "fact", "Old draft").to_item()
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        ws.send_json(env("memory.query", {"namespace": "hikari"}, id="list"))
        assert ws.receive_json()["payload"]["items"][0]["id"] == item["id"]
        hub.memory.delete([item["id"]])
        ws.send_json(env("memory.upsert", {**item, "text": "Stale edit"}, id="edit"))
        error = ws.receive_json()
        assert error["replyTo"] == "edit" and error["payload"]["code"] == "memory.upsert_failed"
        assert hub.memory.get(item["id"]) is None


def test_ui_can_create_timestamped_memory():
    client, _, hub = make()
    with client, client.websocket_connect("/ws") as ws:
        hello(ws)
        item = {"id": "new", "kind": "fact", "text": "New memory", "createdAt": 1765000000000}
        ws.send_json(env("memory.upsert", item, id="add"))
        ws.send_json(env("memory.query", {}, id="list"))
        assert ws.receive_json()["payload"]["items"][0]["createdAt"] == item["createdAt"]


@pytest.mark.parametrize("replace", [False, True])
def test_pending_extraction_skips_deleted_or_replaced_target(store, replace):
    old = store.add("mao", "fact", "The user lives in Delhi.")

    class Delayed(MockLLM):
        async def stream(self, messages):
            assert old.id in messages[-1]["content"]
            store.delete([old.id])
            if replace:
                store.upsert({**old.to_item(), "text": "Replacement"})
            yield f'[{{"op":"update","id":"{old.id}","text":"Moved to Pune."}}]'

    exchanges = [{"role": "user", "content": "I moved to Pune from Delhi"}]
    assert asyncio.run(extract(Delayed(), store, "mao", "Mao", exchanges)) == []
    assert [m.text for m in store.query(namespace="mao")[0]] == (["Replacement"] if replace else [])


def test_personal_core_and_digest_follow_edits_and_deletion(store):
    a = store.add("a", "fact", "I prefer mangoes", importance=1)
    store.add("a", "fact", "I prefer mangoes")
    b = store.add("a", "episode", "We baked bread.")
    store.add("b", "self", "Another character")
    assert store.consolidate("a") == "We baked bread."
    assert store.query(namespace="a")[1] == 2
    assert [x.id for x in store.recall("weather", "a", 5)] == [a.id]
    store.delete([a.id, b.id])
    assert not store.recall("mangoes", "a", 5) and not store.digest("a")


def test_real_sqlite_vec_with_stub_encoder(tmp_path, monkeypatch):
    pytest.importorskip("sqlite_vec")
    import numpy as np

    from hikari_core.memory.semantic import LocalEmbeddings

    def encode(self, texts, query=False):
        return [np.array([0, 1] if "cat" in t else [1, 0], dtype="<f4").tobytes() for t in texts]

    monkeypatch.setattr(LocalEmbeddings, "encode", encode)
    store = MemoryStore(tmp_path / "test.db", "embeddinggemma")
    if not store.embed:
        pytest.skip("SQLite extension loading unavailable")
    a = store.add("a", "fact", "masala chai")
    store.add("a", "fact", "pet cat")
    store.add("b", "fact", "coffee")
    assert store.index_pending() == 3
    assert [x.id for x in store.recall("beverage", "a", 3)] == [a.id]
    store.upsert({**a.to_item(), "text": "another cat"})
    assert not store.recall("beverage", "a", 3)
    assert store.index_pending() == 1
    store.delete([a.id])
    assert store._db.execute("SELECT count(*) FROM memory_vectors").fetchone()[0] == 2
    store.close()


@pytest.mark.parametrize(
    ("lang", "fact", "query"),
    [
        ("en", "Priya is the user's younger sibling.", "my sister"),
        ("hi", "प्रिया घर की सबसे छोटी बेटी है।", "मेरी बहन"),
        ("hinglish", "Aarav roz subah gym jaata hai.", "workout routine kaisi"),
    ],
)
def test_paraphrase_recall_multilingual(tmp_path, lang, fact, query):
    pytest.importorskip("sqlite_vec")
    import os

    model = os.environ.get("HIKARI_EMBED_MODEL", "embeddinggemma")
    sem = MemoryStore(tmp_path / f"{lang}.db", model)
    try:
        if not sem.embed:
            pytest.skip("SQLite extension loading unavailable")
        try:
            # Warm with the longer non-query timeout before checking the query deadline.
            probe = sem.embed.encode(["ping"], query=False)
            if probe:
                probe = sem.embed.encode(["ping"], query=True)
        except Exception:
            probe = []
        if not probe:
            pytest.skip(f"Local Ollama embedding model {model!r} not available")

        distractor = "The user bought a blue bicycle on Tuesday."
        fts = MemoryStore(":memory:")
        try:
            fts.add(lang, "fact", fact)
            fts.add(lang, "fact", distractor)
            assert not fts.recall(query, lang, 3), "Expected FTS-only recall to miss paraphrase"
        finally:
            fts.close()

        target = sem.add(lang, "fact", fact)
        sem.add(lang, "fact", distractor)
        assert sem.index_pending() == 2
        hits = sem.recall(query, lang, 3)
        assert hits and hits[0].id == target.id
    finally:
        sem.close()
