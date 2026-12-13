"""Agent tools, core side (M7): things she can do on the Mac, behind the app's safety tiers.

Requests are recognised in the user's words before the LLM sees them (English and common Hinglish), not left to the
model: a 4B local model calls tools unreliably, and a missed or invented call is worse here than a missed chat line.
Each call goes to the app as `tool.request` with a tier, and the reply gets a note so she talks about it truthfully:

- `open_app` (tier **act**): the app shows a confirm dialog; the app is opened only on `tool.confirm {approved}`.
- `timer.set` / `timer.cancel` (tier **read**: they only touch her own state, nothing on the Mac): run at once and
  logged. When a timer rings she says so herself, in a turn of her own.

Every call ends with `tool.result`, so the app's Activity log and "working" signal see the outcome. `tool.confirm
{callId: "*"}` (the panic hotkey) refuses everything still waiting.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("hikari.tools")

APP_DIRS = (
    Path("/Applications"),
    Path("/Applications/Utilities"),
    Path("/System/Applications"),
    Path("/System/Applications/Utilities"),
    Path.home() / "Applications",
)
# What people say → the app's real name (checked against what's installed).
APP_ALIASES = {
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "code": "Visual Studio Code",
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "settings": "System Settings",
    "system preferences": "System Settings",
    "preferences": "System Settings",
    "mail": "Mail",
    "email": "Mail",
    "music": "Music",
    "apple music": "Music",
    "messages": "Messages",
    "imessage": "Messages",
    "facetime": "FaceTime",
    "notes": "Notes",
    "calendar": "Calendar",
    "photos": "Photos",
    "maps": "Maps",
    "finder": "Finder",
    "terminal": "Terminal",
    "iterm": "iTerm",
    "word": "Microsoft Word",
    "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint",
    "teams": "Microsoft Teams",
    "whatsapp": "WhatsApp",
    "calculator": "Calculator",
    "app store": "App Store",
}
_FINDER = "/System/Library/CoreServices/Finder.app"

_VERB = r"(?:open|launch|start|run|fire up|pull up|bring up)"
_HI_VERB = r"(?:khol(?:o|do|na|iye|ke)?|chalu karo|chala(?:o|do))"
_OPEN_EN = re.compile(
    rf"\b{_VERB}\s+(?:up\s+)?(?:the\s+|my\s+)?(?P<app>[a-z0-9][\w .+&-]{{0,40}}?)(?:\s+(?:app|application))?"
    r"(?=\s*$|\s*[.,!?]|\s+(?:and|then|please|pls|for me|now|na|yaar|real quick)\b)",
    re.IGNORECASE,
)
_OPEN_HI = re.compile(rf"(?:^|[,.!?]\s*)(?:zara\s+)?(?P<app>[a-z0-9][\w .+&-]{{0,40}}?)\s+{_HI_VERB}\b", re.IGNORECASE)
# "open Spotify" / "Hikari, can you launch Figma?": clearly asking, so a name we can't find is worth mentioning.
_ASKS_TO_OPEN = re.compile(
    r"^\W*(?:(?:hey\s+)?\w+,\s*)?(?:please\s+|pls\s+|can you\s+|could you\s+)?(?:open|launch)\b", re.I
)
_NOT_A_REQUEST = re.compile(r"\b(?:don'?t|do not|never|didn'?t|did you|have you|why did)\b", re.IGNORECASE)

_NUM_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "twenty-five": 25, "thirty": 30, "forty": 40,
    "forty-five": 45, "sixty": 60, "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "das": 10, "pandrah": 15,
    "bees": 20, "pachees": 25, "tees": 30,
}  # fmt: skip
_N = r"(?P<n>\d+(?:\.\d+)?|" + "|".join(sorted(_NUM_WORDS, key=len, reverse=True)) + ")"
_UNIT = r"(?P<unit>sec(?:ond)?s?|min(?:ute)?s?|mins?|hours?|hrs?|ghante?|minat)"
_TIMER = [
    re.compile(rf"\b{_N}[\s-]*{_UNIT}\s+(?:(?:ka|ki|ke|long)\s+)?(?:timer|alarm)\b", re.IGNORECASE),
    re.compile(rf"\b(?:timer|alarm)\s+(?:for|of|in)\s+{_N}\s*{_UNIT}\b", re.IGNORECASE),
    re.compile(rf"\bremind me in\s+{_N}\s*{_UNIT}(?:\s+to\s+(?P<what>[^.!?]{{1,60}}))?", re.IGNORECASE),
]
_HALF_HOUR = re.compile(r"\bhalf an? hour\s+(?:timer|alarm)\b|\b(?:timer|alarm)\s+for\s+half an? hour\b", re.I)
_CANCEL_TIMER = re.compile(r"\b(?:cancel|stop|clear|turn off|band karo)\b.{0,20}\b(?:timer|alarm)s?\b", re.I)
MAX_TIMER_S = 24 * 3600


@dataclass
class Call:
    tool: str
    tier: str  # read | act | sensitive (protocol ToolRequest.tier)
    summary: str  # exactly what the confirm dialog / Activity log shows
    args: dict
    call_id: str = field(default_factory=lambda: f"c-{uuid.uuid4().hex[:10]}")


@dataclass
class Detected:
    calls: list[Call]
    notes: list[str]  # for the LLM, with this message only (never stored)


def installed_apps(dirs: tuple[Path, ...] = APP_DIRS) -> dict[str, str]:
    """lower-case name → app name, for every .app in the usual folders."""
    apps: dict[str, str] = {"finder": "Finder"}
    for d in dirs:
        try:
            for p in d.iterdir():
                if p.suffix == ".app":
                    apps.setdefault(p.stem.lower(), p.stem)
        except OSError:
            continue
    return apps


def find_app(query: str, apps: dict[str, str]) -> str | None:
    q = re.sub(r"\s+", " ", query.lower().strip(" .,!?'\"")).removesuffix(" app")
    q = re.sub(r"^(?:the|my)\s+", "", q)
    if not q or len(q) > 40:
        return None
    alias = APP_ALIASES.get(q)
    if alias and alias.lower() in apps:
        return apps[alias.lower()]
    if q in apps:
        return apps[q]
    if len(q) >= 4:  # "visual studio" → Visual Studio Code, "chrome canary" → Google Chrome Canary
        hits = sorted((n for n in apps if n.startswith(q) or f" {q}" in f" {n}"), key=len)
        if hits:
            return apps[hits[0]]
    return None


def _seconds(n: str, unit: str) -> int:
    value = float(n) if re.fullmatch(r"\d+(?:\.\d+)?", n) else _NUM_WORDS[n.lower()]
    u = unit.lower()
    mult = 1 if u.startswith("sec") else 3600 if u.startswith(("hour", "hr", "ghant")) else 60
    return int(value * mult)


def label(seconds: int) -> str:
    """25-minute, 1-hour, 90-second, 1 hour 30 minute (for "a … timer")."""
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if seconds < 60:
        return f"{s}-second"
    parts = ([f"{h}-hour"] if h else []) + ([f"{m}-minute"] if m else []) + ([f"{s}-second"] if s and not h else [])
    return " ".join(parts)


def detect(text: str, apps: dict[str, str] | None = None, timers: int = 0) -> Detected:
    """The tool calls in one user message, and what to tell the LLM about them. `timers` = how many are running."""
    out = Detected([], [])
    if not text.strip():
        return out
    # Timers first: "start a 25 minute timer" is a timer, not an app called "a 25 minute timer".
    seconds, what = None, None
    if _CANCEL_TIMER.search(text):
        out.calls.append(Call("timer.cancel", "read", "Cancel the running timer(s)", {}))
        out.notes.append(
            "(You just cancelled their timer, as they asked. Say so in a few words.)"
            if timers
            else "(They asked you to cancel a timer, but none is running. Tell them briefly.)"
        )
    elif _HALF_HOUR.search(text):
        seconds = 1800
    else:
        for rx in _TIMER:
            if m := rx.search(text):
                seconds = _seconds(m.group("n"), m.group("unit"))
                what = (m.groupdict().get("what") or "").strip() or None
                break
    if seconds:
        if not 1 <= seconds <= MAX_TIMER_S:
            out.notes.append("(They asked for a timer you can't set: up to 24 hours only. Tell them briefly.)")
        else:
            about = f" to {what}" if what else ""
            out.calls.append(
                Call(
                    "timer.set",
                    "read",
                    f"Set a {label(seconds)} timer{about}",
                    {"seconds": seconds, **({"label": what} if what else {})},
                )
            )
            out.notes.append(
                f"(Already done: a {label(seconds)} timer{about} is running for them, and you'll tell them when "
                "it rings. Mention it in a few words.)"
            )
    if _NOT_A_REQUEST.search(text):
        return out
    apps = installed_apps() if apps is None else apps
    for rx in (_OPEN_EN, _OPEN_HI):
        for m in rx.finditer(text):
            query = m.group("app")
            if re.search(r"\b(?:timer|alarm)\b", query, re.I):
                continue
            name = find_app(query, apps)
            if name and not any(c.args.get("app") == name for c in out.calls):
                out.calls.append(Call("open_app", "act", f"Open {name}", {"app": name}))
                out.notes.append(
                    f"(Waiting for their OK: {name} opens once they click Allow in the confirm dialog on their "
                    f"screen. That dialog is only for {name}. Tell them in a few words; don't say it's open yet.)"
                )
            elif not name and rx is _OPEN_EN and len(text.split()) <= 8 and _ASKS_TO_OPEN.match(text):
                out.notes.append(
                    f'(They asked you to open "{query.strip()}", but no app by that name is installed on this Mac. '
                    "Tell them briefly and ask which app they mean.)"
                )
    if len(out.notes) > 1:  # small models mention one and forget the rest unless told there are several
        items = " ".join(f"{i}) {n.strip('()')}" for i, n in enumerate(out.notes, 1))
        out.notes = [f"(They asked for {len(out.notes)} things; mention each one, briefly: {items})"]
    return out


async def open_app(name: str) -> None:
    target = _FINDER if name == "Finder" else name
    proc = await asyncio.create_subprocess_exec(
        "open", "-a", target, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(err.decode(errors="replace").strip() or f"open exited {proc.returncode}")
