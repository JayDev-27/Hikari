"""Memory policy. A profile never changes where a user's conversations go."""

import gc
import os
import subprocess
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    idle_seconds: float
    cache_entries: int
    keep_alive: str


PROFILES = {
    "lite": Profile(90, 32, "2m"),
    "standard": Profile(600, 128, "10m"),
    "max": Profile(float("inf"), 256, "30m"),
}


def ram_bytes() -> int:
    try:
        if sys.platform == "darwin":
            return int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], timeout=1))
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        return 0


def choose(name: str, total: int) -> str:
    if name in PROFILES:
        return name
    gib = total / (0.95 * 2**30)
    return "max" if gib >= 32 else "standard" if gib >= 16 else "lite"


def apply(engines, profile: str):
    policy = PROFILES[profile]
    if resize := getattr(engines.tts, "resize", None):
        resize(policy.cache_entries)
    for llm in [engines.llm, *(s.llm for s in getattr(engines.llm, "chain", ()))]:
        if hasattr(llm, "keep_alive"):
            llm.keep_alive = policy.keep_alive


def release(engines):
    for engine in (engines.stt, engines.tts):
        if unload := getattr(engine, "unload", None):
            unload()
    # MLX retains freed Metal allocations in a process-wide cache after model references disappear.
    if "mlx.core" in sys.modules:
        import mlx.core as mx

        gc.collect()
        mx.clear_cache()
