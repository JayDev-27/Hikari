"""The latency benchmark builds prompts shaped like production's (scripts/bench_pipeline.py)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "bench_pipeline.py"


@pytest.fixture(scope="module")
def bench():
    spec = importlib.util.spec_from_file_location("bench_pipeline", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bench_pipeline"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_rolling_history_stores_like_the_hub_and_the_window_matches_it(bench):
    """The bench stores history as Hub._remember does (4 * cap messages) and picks the window with cache_window, so
    prompts extend the previous one between jumps, as in the app."""
    from hikari_core.prompt import cache_window

    start = bench.prompt_messages("hiyori", 12, 12)[1:]
    assert len(start) == 24
    h, anchor, prev = start, start[0], None
    jumps = 0
    for n in range(1, 31):
        h = bench.rolling_history(h, n, 12)
        assert len(h) <= 48 and h[-2]["content"].startswith(f"Quick one, number {n}")
        window, anchor = cache_window(h, anchor, 24, 12)
        assert 12 <= len(window) <= 24 and window[0]["role"] == "user"
        if prev is not None and window[: len(prev)] != prev:
            jumps += 1
        prev = window
    assert 1 <= jumps <= 5  # 30 turns, a jump every 6


def test_benchmark_turns_get_the_production_context_budget(bench):
    """run_case trims history with the same budget Hub.start_turn uses (--llm-num-ctx minus max tokens)."""
    import asyncio
    import inspect

    from hikari_core.engines import Engines
    from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS

    class Recording(MockLLM):
        def __init__(self):
            super().__init__()
            self.calls = []

        async def stream(self, messages):
            self.calls.append(messages)
            async for d in super().stream(messages):
                yield d

    assert "context_budget" in inspect.signature(bench.run_case).parameters
    llm = Recording()
    engines = Engines(stt=MockSTT(), llm=llm, tts=MockTTS())
    tts_t = bench.Timed(engines.tts.synthesize)
    engines.tts.synthesize = tts_t
    messages = bench.prompt_messages("hiyori", 12, 12)
    asyncio.run(bench.run_case(engines, None, tts_t, ("text-en", "hi"), None, messages, 1200))
    sent = llm.calls[0]
    assert sent[0]["role"] == "system" and len(sent) < len(messages) + 1  # older history was dropped to fit


def test_rolling_history_grows_until_the_storage_cap(bench):
    h = []
    for n in range(1, 8):
        h = bench.rolling_history(h, n, 3)
    assert len(h) == 12 and h[0]["content"].startswith("Quick one, number 2")
