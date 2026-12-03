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


def test_rolling_history_stays_capped_and_evicts_the_oldest(bench):
    start = bench.prompt_messages("hiyori", 12, 12)[1:]
    assert len(start) == 24
    h = start
    for n in range(1, 4):
        h = bench.rolling_history(h, n, 12)
        assert len(h) == 24  # never more than the production cap of 12 exchanges
        assert h[-2]["content"].startswith(f"Quick one, number {n}")
    assert h[0] == start[6]  # three new exchanges pushed the three oldest out
    assert [m["role"] for m in h] == ["user", "assistant"] * 12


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


def test_rolling_history_grows_until_the_cap(bench):
    h = bench.rolling_history([], 1, 3)
    h = bench.rolling_history(h, 2, 3)
    assert len(h) == 4
    h = bench.rolling_history(bench.rolling_history(h, 3, 3), 4, 3)
    assert len(h) == 6 and h[0]["content"].startswith("Quick one, number 2")
