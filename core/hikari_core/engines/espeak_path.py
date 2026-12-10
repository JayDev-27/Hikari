"""Keep espeak-ng's data path short enough for espeak-ng to use it.

libespeak-ng copies its data path into a fixed 160-byte buffer, after resolving symlinks. A longer path is ignored
without a warning, and it falls back to the path compiled into the wheel (`/Users/runner/work/...`). Then the first
Hindi sentence kills the process ("Error processing file … phontab"). The bundled app keeps the data under
`…/Hikari.app/Contents/Resources/hikari-core/python/lib/python3.12/site-packages/espeakng_loader/espeak-ng-data`
(122 bytes from /Applications, more anywhere deeper), and a worktree checkout's `.venv` can go over too. So for a long
path we copy the data (~20 MB, once per espeak build) to ~/Library/Caches/Hikari/ and point espeak there. A symlink
doesn't help: espeak resolves it. `engines.build` calls `ensure_short()` before misaki is imported, because misaki
reads the path once, at import time.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
from pathlib import Path

log = logging.getLogger("hikari.tts")

LIMIT = 140  # espeak-ng: N_PATH_HOME 160, minus room for "/espeak-ng-data" it tries appending first
CACHE = Path.home() / "Library" / "Caches" / "Hikari"


def short_path(data: str, cache: Path = CACHE) -> str:
    """`data`, or a copy of it under `cache` when its real path is too long for espeak-ng."""
    real = os.path.realpath(data)
    if len(os.fsencode(real)) < LIMIT:
        return data
    stat = os.stat(os.path.join(real, "phontab"))
    key = hashlib.sha256(f"{real}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:10]
    dest = cache / f"espeak-ng-data-{key}"
    if (dest / "phontab").is_file():
        return str(dest)
    try:
        cache.mkdir(parents=True, exist_ok=True)
        tmp = cache / f".espeak-ng-data-{key}.{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(real, tmp)
        try:
            os.rename(tmp, dest)  # atomic; another core may have won the race
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)
        for old in cache.glob("espeak-ng-data-*"):  # copies of earlier builds
            if old != dest:
                shutil.rmtree(old, ignore_errors=True)
        log.info("espeak-ng data copied to %s (its path was %d bytes, over espeak's limit)", dest, len(real))
        return str(dest)
    except OSError as e:
        log.warning("espeak-ng data path is %d bytes and couldn't be copied (%s); Hindi may fail", len(real), e)
        return data


def ensure_short() -> None:
    try:
        import espeakng_loader
    except ImportError:
        return
    data = espeakng_loader.get_data_path()
    short = short_path(data)
    if short != data:
        espeakng_loader.get_data_path = lambda: short
