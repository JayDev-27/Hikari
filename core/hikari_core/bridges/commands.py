"""Chat commands the bridge answers itself, without a core turn: /help, /status, /persona, /voice.

Only allowlisted chats reach this (the channels filter first), so replies may say what's going on on the Mac.
Switching the model/provider from the phone isn't here: the core picks its LLM at start-up and the protocol has no
message to change it (see DECISIONS 2026-12-09, "bridge chat commands").
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("hikari.bridge")

DEFAULT_CHARACTERS_DIR = Path(__file__).resolve().parents[3] / "characters"
VOICE_ARGS = {"on": "always", "always": "always", "off": "off", "mirror": "mirror", "auto": "mirror"}

COMMANDS = {
    "status": "Check whether the Mac is answering, which character is active, and voice reply settings",
    "persona": "List characters or switch the desktop character with /persona <id>",
    "voice": "Set voice replies with /voice on, /voice off, or /voice mirror",
    "memories": "See what she remembers: /memories, or /memories <words> to search",
    "forget": "Delete a memory from the last /memories list: /forget <number>",
    "help": "Show this command list",
}
HELP = "\n".join(
    [
        "Commands:",
        *(f"/{name}: {description}" for name, description in COMMANDS.items()),
        "Anything else goes to Hikari.",
    ]
)


@dataclass(frozen=True)
class Pack:
    id: str
    display_name: str
    persona: str
    default_language: str | None


def characters_dir() -> Path:
    return Path(os.environ.get("HIKARI_CHARACTERS_DIR") or DEFAULT_CHARACTERS_DIR)


def load_packs(root: Path | None = None) -> dict[str, Pack]:
    """Character packs under `root` (each `<id>/character.json` + its persona file), by id. Broken packs are skipped."""
    root = root or characters_dir()
    packs: dict[str, Pack] = {}
    for manifest in sorted(root.glob("*/character.json")):
        try:
            d = json.loads(manifest.read_text(encoding="utf-8"))
            pid = str(d.get("id") or manifest.parent.name)
            persona_file = manifest.parent / str(d.get("persona") or "persona.md")
            persona = persona_file.read_text(encoding="utf-8") if persona_file.is_file() else ""
            packs[pid] = Pack(pid, str(d.get("displayName") or pid), persona, d.get("defaultLanguage"))
        except (OSError, ValueError) as e:
            log.warning("skipping character pack %s: %s", manifest.parent.name, e)
    return packs


def parse_command(text: str | None) -> tuple[str, str] | None:
    """'/Persona  reze' → ('persona', 'reze'); Telegram's '/help@HikariBot' → ('help', ''). None if not a command."""
    if not text or not text.startswith("/"):
        return None
    head, _, rest = text.strip()[1:].partition(" ")
    name = head.split("@", 1)[0].lower()
    return (name, rest.strip()) if name.isalpha() else None
