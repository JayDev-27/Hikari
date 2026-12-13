"""She speaks first, now and then (M7 proactive scheduler; DECISIONS 2026-12-10).

Two kinds of line, each a turn of her own (`Hub.start_turn(..., own=True)`, like a timer ringing):

- **Welcome back:** you were away from the Mac (no keyboard or mouse input) for 20+ minutes and just came back.
- **Check-in:** you're at the Mac but haven't talked to her for 2.5+ hours: a short, natural line (something she
  remembers, or a break).

Presence is macOS's own idle time (`HIDIdleTime` from `ioreg`, the time since the last keyboard/mouse input; it keeps
growing while the screen is locked), so she never talks to an empty room and needs nothing from the app. Limits: only
while a stage (role "ui") is connected and quiet, never two lines within 20 minutes, no welcome between midnight and
7:00, no check-in outside 9:00–22:00. Without idle time (not macOS) she never speaks first. `--no-proactive` /
`HIKARI_PROACTIVE=0` turns it off.

`Proactive.step` is pure (time, idle time and hour passed in) so the rules are tested without waiting hours.
"""

from __future__ import annotations

import re
import subprocess
import time
from dataclasses import dataclass

AWAY_S = 20 * 60  # this long without input = away
BACK_IDLE_S = 30.0  # input this recent = at the Mac again
ACTIVE_IDLE_S = 60.0  # a check-in needs input within this
CHECK_IN_QUIET_S = 2.5 * 3600  # no conversation for this long
MIN_GAP_S = 20 * 60  # between two lines she starts
WELCOME_HOURS = range(7, 24)
CHECK_IN_HOURS = range(9, 22)
POLL_S = 15.0

_IDLE = re.compile(rb'"HIDIdleTime"\s*=\s*(\d+)')


def idle_seconds() -> float | None:
    """Seconds since the last keyboard/mouse input on this Mac, or None when it can't be read."""
    try:
        out = subprocess.run(
            ["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True, timeout=3, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = _IDLE.search(out)
    return int(m.group(1)) / 1e9 if m else None


@dataclass(frozen=True)
class Nudge:
    kind: str  # "welcome_back" | "check_in"
    minutes: int  # how long they were away / how long since you talked


class Proactive:
    def __init__(self, now: float) -> None:
        self.last_talk = now  # last conversation (either side), or the core's start: for check-ins
        self.last_spoken: float | None = None  # last real conversation only: for "nobody talked meanwhile"
        self.last_nudge = now - MIN_GAP_S  # none yet
        self.away_since: float | None = None

    def talked(self, now: float) -> None:
        self.last_talk = self.last_spoken = now

    def step(self, now: float, idle: float | None, hour: int, can_speak: bool) -> Nudge | None:
        if idle is None:
            return None
        if idle >= AWAY_S:
            start = now - idle
            if self.away_since is None or start < self.away_since:
                self.away_since = start
            return None
        if self.away_since is not None:
            away = now - idle - self.away_since
            self.away_since = None  # one welcome per return, spoken or not
            if (
                idle <= BACK_IDLE_S  # just came back (not a stray mouse nudge a while ago)
                and away >= AWAY_S
                and can_speak
                and hour in WELCOME_HOURS
                and now - self.last_nudge >= MIN_GAP_S
                and (self.last_spoken is None or self.last_spoken <= now - away)  # nobody talked meanwhile (phone)
            ):
                return self._nudge(now, Nudge("welcome_back", round(away / 60)))
            return None
        if (
            idle <= ACTIVE_IDLE_S
            and can_speak
            and hour in CHECK_IN_HOURS
            and now - self.last_talk >= CHECK_IN_QUIET_S
            and now - self.last_nudge >= max(MIN_GAP_S, CHECK_IN_QUIET_S)
        ):
            return self._nudge(now, Nudge("check_in", round((now - self.last_talk) / 60)))
        return None

    def _nudge(self, now: float, n: Nudge) -> Nudge:
        self.last_nudge = now
        self.last_talk = self.last_spoken = now  # what she says counts as talking
        return n


def _span(minutes: int) -> str:
    if minutes < 90:
        return f"about {minutes} minutes"
    hours = round(minutes / 60)
    return "about an hour" if hours == 1 else f"about {hours} hours"


# Without this, small models write "Welcome back, [name]!" and the dropped tag leaves "Welcome back, !".
_NO_PLACEHOLDER = "Use their name only if you know it; never write a placeholder like [name]."


def instruction(n: Nudge, clock: str | None = None) -> str:
    """The note her own turn starts from (never shown as something the user said)."""
    clock = clock or time.strftime("%H:%M")
    if n.kind == "welcome_back":
        return (
            f"(They just came back to the computer after {_span(n.minutes)} away; it's {clock}. Greet them back in one "
            "short, warm line, in character. At most one light question. Don't say how you know they were away. "
            f"{_NO_PLACEHOLDER})"
        )
    return (
        f"(You two haven't talked for {_span(n.minutes)}, and they're at the computer; it's {clock}. Start a short, "
        "natural check-in in one line, in character: something you remember about them, how their work is going, or "
        "a gentle nudge to take a break or drink water. Don't say you were told to, and don't ask more than one "
        f"question. {_NO_PLACEHOLDER})"
    )
