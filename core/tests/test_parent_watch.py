"""The core exits when the app that started it dies (parent_watch.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading

from hikari_core import parent_watch


def test_parent_pid_reads_only_a_real_pid():
    assert parent_watch.parent_pid({"HIKARI_PARENT_PID": "4242"}) == 4242
    for raw in ("", "abc", "1", "0", "-5"):
        assert parent_watch.parent_pid({"HIKARI_PARENT_PID": raw}) is None
    assert parent_watch.parent_pid({}) is None


def test_alive():
    assert parent_watch.alive(os.getpid())


def test_watch_fires_once_the_process_is_gone():
    app = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    gone = threading.Event()
    t = parent_watch.watch(app.pid, interval=0.05, on_gone=gone.set)
    assert not gone.wait(0.3)  # still running: nothing happens
    app.kill()  # like `kill -9` on Hikari.app
    app.wait()
    assert gone.wait(5)
    t.join(1)
    assert not t.is_alive()
