"""Turn finished exchanges into long-term memories (mem0's ADD / UPDATE / NOOP pattern, research 04 §3.4).

The LLM sees the new exchanges and the existing memories most like them (with ids) and answers with JSON operations:
  {"op": "add", "kind": "fact" | "self", "text": "...", "importance": 0..1}
  {"op": "update", "id": "<existing id>", "text": "...", "importance": 0..1}
`fact` is about the user (name, likes, plans, people in their life); `self` is something she said about herself that
she should stay consistent with. An update supersedes the old memory (kept, hidden). Anything else is ignored.

This runs off the hot path (the hub calls it when the conversation goes quiet), so it can't slow a reply.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime

from ..prompt import APP_NAME
from .store import MemoryStore, contained, differs_in_detail, similarity

log = logging.getLogger("hikari.memory")

DUPLICATE = 0.8  # trigram similarity above which a new memory is the same as an existing one
MAX_TEXT = 200

PROMPT = """You maintain {name}'s long-term memory about the user. Read the new conversation and decide what is \
worth remembering for future conversations.

Remember durable things: the user's name, likes and dislikes, people and pets in their life (with their names), \
upcoming events and plans (who, what and when, with the real date, e.g. "The user's sister Priya gets married \
on 11 December 2026"), \
where they live, work or study, and things {name} said about herself that she should stay consistent with. \
Do not remember small talk, greetings, questions without answers, or things already in the existing memories \
unless they changed.

{name_rule}
Today is {today}. Write dates, never "today", "tomorrow" or "next week".

Existing memories (id: text):
{existing}

New conversation:
{conversation}

Answer with only a JSON array, no other text. Each element is one of:
{{"op": "add", "kind": "fact", "text": "<one short sentence about the user, in English>", "importance": <0 to 1>}}
{{"op": "add", "kind": "episode", "text": "<dated significant event the user described>", "importance": <0 to 1>}}
{{"op": "add", "kind": "self", "text": "<one short sentence about {name}>", "importance": <0 to 1>}}
{{"op": "update", "id": "<id of a memory that changed>", "text": "<the new sentence>", "importance": <0 to 1>}}
Answer [] if nothing is worth remembering."""


@dataclass
class Op:
    op: str
    text: str
    kind: str = "fact"
    id: str | None = None
    importance: float | None = None


def build_prompt(
    name: str, exchanges: list[dict[str, str]], existing: list[tuple[str, str]], now: datetime | None = None
) -> str:
    who = {"user": "User", "assistant": name}
    conversation = "\n".join(f"{who.get(m['role'], m['role'])}: {m['content']}" for m in exchanges)
    known = "\n".join(f"{mid}: {text}" for mid, text in existing) or "(none)"
    today = (now or datetime.now()).strftime("%A %-d %B %Y")
    names = " and ".join(f'"{n}"' for n in her_names(name))
    name_rule = f"{names} are {name}'s names, never the user's: a user saying \"Hi {name}\" is greeting her."
    return PROMPT.format(name=name, existing=known, conversation=conversation, today=today, name_rule=name_rule)


def her_names(name: str) -> list[str]:
    return [name] if name == APP_NAME else [name, APP_NAME]


def misnames_user(text: str, name: str) -> bool:
    """A fact that gives the user one of her names ("The user's name is Hikari"): a small model's mix-up."""
    low = text.lower()
    return any(
        re.search(rf"\buser(?:'s)? (?:name is|is called|is named) {re.escape(n.lower())}\b", low)
        for n in her_names(name)
    )


def parse_ops(reply: str, known_ids: set[str]) -> list[Op]:
    """Operations from the model's reply. Tolerates code fences, prose around the array, and bad elements."""
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL)
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return []
    ops: list[Op] = []
    for d in data if isinstance(data, list) else []:
        if not isinstance(d, dict):
            continue
        op, body = str(d.get("op", "")).lower(), " ".join(str(d.get("text") or "").split())[:MAX_TEXT]
        try:
            importance = min(1.0, max(0.0, float(d["importance"]))) if "importance" in d else None
        except (TypeError, ValueError):
            importance = None
        if not body:
            continue
        if op == "add":
            kind = d.get("kind") if d.get("kind") in ("fact", "self", "episode") else "fact"
            ops.append(Op("add", body, kind, importance=importance))
        elif op == "update" and str(d.get("id")) in known_ids:
            ops.append(Op("update", body, id=str(d["id"]), importance=importance))
    return ops


def apply_ops(
    store: MemoryStore, namespace: str, ops: list[Op], source_turn_id: str | None = None, name: str | None = None
) -> list[str]:
    """Write the operations; returns a short log of what changed. A new memory that repeats a current one is
    skipped (or, when it says more, replaces it). One that changes a number or a name replaces the old one."""
    done: list[str] = []
    # Updates first, so an add that only repeats an update's new text is seen as already known.
    for op in sorted(ops, key=lambda o: o.op != "update"):
        if name and misnames_user(op.text, name):
            log.info("memory: skipped a fact that gives the user her name: %s", op.text)
            continue
        if op.op == "update" and op.id:
            old = store.get(op.id)
            if not old or old.namespace != namespace or old.valid_to is not None:
                continue
            new = store.supersede(op.id, namespace, op.text, old.kind, op.importance, source_turn_id)
            done.append(f"updated {op.id} → {new.id}: {op.text}")
            continue
        near = store.search(op.text, namespace=namespace, k=3, touch=False)
        if any(contained(op.text, m.text, at_least=1.0) for m in near):
            continue  # every word of it is already in a memory ("lives in Pune" ⊂ "moved from Delhi, lives in Pune")
        changed = [m for m in near if m.kind == op.kind and differs_in_detail(op.text, m.text)]
        if changed:  # the plan moved from the 12th to the 14th: the old date is no longer true
            new = store.supersede(changed[0].id, namespace, op.text, op.kind, op.importance, source_turn_id)
            done.append(f"updated {changed[0].id} → {new.id}: {op.text}")
            continue
        twins = [m for m in near if similarity(m.text, op.text) >= DUPLICATE]
        if twins:
            if len(op.text) > len(twins[0].text):
                store.supersede(twins[0].id, namespace, op.text, op.kind, op.importance, source_turn_id)
                done.append(f"refined {twins[0].id}: {op.text}")
            continue
        m = store.add(namespace, op.kind, op.text, op.importance, source_turn_id=source_turn_id)
        done.append(f"added {m.id}: {op.text}")
    return done


async def extract(
    llm,
    store: MemoryStore,
    namespace: str,
    name: str,
    exchanges: list[dict[str, str]],
    source_turn_id: str | None = None,
) -> list[str]:
    """One extraction pass over `exchanges` for character `namespace`; returns what changed."""
    if not exchanges:
        return []
    probe = " ".join(m["content"] for m in exchanges if m["role"] == "user")
    existing = store.search(probe, namespace=namespace, k=12, touch=False) if probe.strip() else []
    prompt = build_prompt(name, exchanges, [(m.id, m.text) for m in existing])
    reply = "".join([d async for d in llm.stream([{"role": "user", "content": prompt}])])
    # The owner can edit, forget or replace a target while the model streams. Only accept
    # updates to the same visible content the model saw. Recall counters do not affect edits.
    unchanged = {
        m.id
        for m in existing
        if (current := store.get(m.id)) is not None and current.valid_to is None and current.to_item() == m.to_item()
    }
    ops = parse_ops(reply, unchanged)
    done = apply_ops(store, namespace, ops, source_turn_id, name=name)
    log.info("memory: %d change(s) for %s%s", len(done), namespace, "".join(f"\n  {d}" for d in done))
    return done
