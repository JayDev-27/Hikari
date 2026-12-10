"""Exit when the app that started this core is gone (DECISIONS 2026-12-10, "The app starts the core itself").

The app's core supervisor stops the core on a normal quit. When the app is killed instead (force quit, `kill -9`, a
crash), nothing would stop it, and an orphaned core keeps a few GB of models in memory. So the supervisor passes its
own pid as `HIKARI_PARENT_PID`, and the core polls it: once that process is gone, the core shuts itself down the
normal way (SIGTERM to itself, so uvicorn runs its shutdown), and hard-exits if that hangs. A core started by hand
(`pnpm core`) has no `HIKARI_PARENT_PID` and never watches anything.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from collections.abc import Callable

log = logging.getLogger("hikari.core")

INTERVAL_S = 2.0
HARD_EXIT_S = 10.0


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # exists, owned by someone else
        return True
    return True


def parent_pid(env: dict[str, str] | None = None) -> int | None:
    raw = (env if env is not None else os.environ).get("HIKARI_PARENT_PID", "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 1 else None


def _shut_down() -> None:
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(HARD_EXIT_S)
    log.warning("core: shutdown took over %.0f s after the app went away; exiting now", HARD_EXIT_S)
    os._exit(0)


def watch(pid: int, interval: float = INTERVAL_S, on_gone: Callable[[], None] = _shut_down) -> threading.Thread:
    """Poll `pid` on a daemon thread; call `on_gone` once when it no longer exists."""

    def run() -> None:
        while alive(pid):
            time.sleep(interval)
        log.info("core: the app that started me (pid %d) is gone; shutting down", pid)
        on_gone()

    t = threading.Thread(target=run, name="parent-watch", daemon=True)
    t.start()
    return t
