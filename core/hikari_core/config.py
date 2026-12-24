"""Core configuration: CLI flags override environment variables override defaults."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PORT = 8765

# LLM providers the OpenAI-compatible adapter knows by name (base URL + default model).
# Keys come from HIKARI_KEY_<PROVIDER> (DECISIONS 2026-11-26: the sidecar supervisor will pass Keychain keys this way).
PROVIDERS: dict[str, dict[str, str]] = {
    "ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen3.5:4b", "api": "ollama"},
    "nvidia": {
        "base_url": "https://integrate.api.nvidia.com/v1",
        "model": "meta/llama-3.3-70b-instruct",
        "api": "openai",
    },
    "groq": {"base_url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile", "api": "openai"},
    "cerebras": {"base_url": "https://api.cerebras.ai/v1", "model": "llama-3.3-70b", "api": "openai"},
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openrouter/free",
        "api": "openai",
    },
    "openai": {"base_url": "https://api.openai.com/v1", "model": "gpt-4.1-mini", "api": "openai"},
    # The rest of the app's Settings catalogue, through each provider's OpenAI-compatible endpoint.
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-3.5-flash-lite",
        "api": "openai",
    },
    "anthropic": {"base_url": "https://api.anthropic.com/v1", "model": "claude-haiku-5-5", "api": "openai"},
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api": "openai"},
    "mistral": {"base_url": "https://api.mistral.ai/v1", "model": "mistral-small-latest", "api": "openai"},
}


@dataclass
class Config:
    port: int = DEFAULT_PORT
    profile: str = "auto"
    language: str = "auto"
    stt_provider: str = "local"
    tts_provider: str = "local"
    speech_model: str = ""
    engines: str = "auto"  # auto | mock | say  (see README)
    # STT: hima (Hima-ASR, default, falls back to whisper if unavailable) | whisper
    stt: str = "hima"
    stt_model: str | None = None  # repo for the chosen engine; None = its default
    # LLM
    llm_provider: str = "ollama"
    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = field(default=None, repr=False)
    llm_temperature: float = 0.8
    llm_max_tokens: int = 300
    llm_num_ctx: int = 8192  # context size; the core drops the oldest history to fit it (prompt.fit_history)
    # Providers to fail over to, in order (engines/router.py): "auto" = local Ollama when the main provider is a cloud
    # one, nothing otherwise (a local conversation never goes to the cloud unless asked); "none"; or "groq,cerebras".
    llm_fallback: str = "auto"
    llm_first_token_s: float = 8.0  # a provider with no first token by then is skipped for this reply
    history_turns: int = 12
    # Long-term memory (memory/): ":memory:" keeps nothing on disk (tests); the CLI default is a file
    embed_model: str | None = None
    memory: bool = True
    memory_db: str = ":memory:"
    memory_recall: int = 6  # memories added to each user message
    # Quiet time before new exchanges are turned into memories. The pass evicts the LLM's prompt cache and primes it
    # again (~10 s in all on an M2); at 20 s it often collided with a normal pause, making the next reply ~4 s slower.
    memory_idle_s: float = 45.0
    # She speaks first now and then (proactive.py). Off by default here (tests); the CLI turns it on.
    proactive: bool = False
    # TTS
    voice_db: str = ":memory:"
    tts_voice_en: str = "af_heart"
    tts_voice_hi: str = "hf_alpha"
    tts_speed: float = 1.0
    tts_device: str = "cpu"  # cpu | mps (Kokoro)
    tts_cache: bool = True  # replay short chunks already synthesised (engines/tts_cache.py)
    say_voice_en: str = "Samantha"
    say_voice_hi: str = "Lekha"
    # The app's audio output latency (device buffer, Bluetooth…), for the always-listening echo guard's playback
    # timeline. 160 ms = measured with Bluetooth headphones on an M2 (docs/PLAN.md avsync); built-in speakers are lower.
    output_latency_ms: float = 160.0
    log_level: str = "INFO"
    replay_turn: Path | None = None

    @property
    def llm(self) -> dict[str, str | None]:
        preset = PROVIDERS.get(self.llm_provider, {"api": "openai", "base_url": "", "model": ""})
        return {
            "api": preset["api"],
            "base_url": self.llm_base_url or preset["base_url"],
            "model": self.llm_model or preset["model"],
            "key": self.llm_api_key or os.environ.get(f"HIKARI_KEY_{self.llm_provider.upper()}"),
        }

    @property
    def llm_fallbacks(self) -> list[str]:
        """Preset names to fail over to, in order, without the main provider."""
        value = self.llm_fallback.strip().lower()
        if value == "auto":
            names = [] if PROVIDERS.get(self.llm_provider, {}).get("api") == "ollama" else ["ollama"]
        elif value in ("", "none", "off"):
            names = []
        else:
            names = [n.strip() for n in value.split(",") if n.strip()]
        out: list[str] = []
        for n in names:
            if n not in PROVIDERS:
                raise SystemExit(f"unknown fallback LLM provider {n!r} (one of {', '.join(PROVIDERS)})")
            if n != self.llm_provider and n not in out:
                out.append(n)
        return out


def stt_engine_for(model: str | None) -> str:
    """The STT engine when only a model is given. Before Hima-ASR became the default, HIKARI_STT_MODEL always named a
    Whisper repo; such an override keeps working on Whisper instead of being handed to Hima-ASR."""
    return "whisper" if model and "whisper" in model.lower() else Config.stt


DEFAULT_MEMORY_DB = Path.home() / "Library" / "Application Support" / "Hikari" / "memory.sqlite3"


def from_env_and_args(argv: list[str] | None = None) -> Config:
    env = os.environ
    p = argparse.ArgumentParser(prog="hikari-core", description="Hikari core: ws://127.0.0.1:<port>/ws")
    p.add_argument("--port", type=int, default=int(env.get("HIKARI_PORT", DEFAULT_PORT)))
    p.add_argument(
        "--engines",
        choices=["auto", "mock", "say"],
        default=env.get("HIKARI_ENGINES", "auto"),
        help="auto: STT + LLM + Kokoro (falls back to macOS say); say: macOS say for TTS; "
        "mock: no models at all (tests/CI)",
    )
    p.add_argument(
        "--stt",
        choices=["hima", "whisper"],
        default=env.get("HIKARI_STT"),
        help="hima: Hima-ASR (~0.1 s, Indic + English); whisper: mlx-whisper (~1.4 s, any language). "
        "Default: hima, or whisper when --stt-model names a Whisper model",
    )
    p.add_argument(
        "--stt-model",
        default=env.get("HIKARI_STT_MODEL"),
        help="model repo for the chosen --stt engine (default: Prahaladha/hima-asr-mlx-4bit or "
        "mlx-community/whisper-large-v3-turbo-q4)",
    )
    p.add_argument(
        "--llm-provider",
        default=env.get("HIKARI_LLM_PROVIDER", Config.llm_provider),
        help=f"one of {', '.join(PROVIDERS)} or any OpenAI-compatible name with --llm-base-url",
    )
    p.add_argument("--llm-model", default=env.get("HIKARI_LLM_MODEL"))
    p.add_argument(
        "--llm-fallback",
        default=env.get("HIKARI_LLM_FALLBACK", Config.llm_fallback),
        help="providers to fail over to, in order, e.g. groq,ollama; 'none'; default 'auto' = local Ollama when the "
        "main provider is a cloud one (keys from HIKARI_KEY_<NAME>)",
    )
    p.add_argument("--llm-base-url", default=env.get("HIKARI_LLM_BASE_URL"))
    p.add_argument(
        "--llm-num-ctx",
        type=int,
        default=int(env.get("HIKARI_LLM_NUM_CTX", Config.llm_num_ctx)),
        help="context size in tokens; the oldest history is dropped to fit it (default 8192)",
    )
    p.add_argument("--voice-en", default=env.get("HIKARI_VOICE_EN", Config.tts_voice_en))
    p.add_argument("--voice-hi", default=env.get("HIKARI_VOICE_HI", Config.tts_voice_hi))
    p.add_argument("--tts-device", choices=["cpu", "mps"], default=env.get("HIKARI_TTS_DEVICE", "cpu"))
    p.add_argument(
        "--no-tts-cache",
        dest="tts_cache",
        action="store_false",
        default=env.get("HIKARI_TTS_CACHE", "1") != "0",
        help="synthesise every chunk, even a short reaction heard before (for benchmarking)",
    )
    p.add_argument(
        "--output-latency-ms",
        type=float,
        default=float(env.get("HIKARI_OUTPUT_LATENCY_MS", Config.output_latency_ms)),
        help="the app's audio output latency, for the always-listening echo guard (default 160)",
    )
    p.add_argument(
        "--memory-db",
        default=env.get("HIKARI_MEMORY_DB"),
        help=f"long-term memory file (default {DEFAULT_MEMORY_DB}; ':memory:' keeps nothing)",
    )
    p.add_argument(
        "--no-memory",
        dest="memory",
        action="store_false",
        default=env.get("HIKARI_MEMORY", "1") != "0",
        help="don't remember anything between conversations",
    )
    p.add_argument(
        "--no-proactive",
        dest="proactive",
        action="store_false",
        default=env.get("HIKARI_PROACTIVE", "1") != "0",
        help="never speak first (no welcome back, no check-ins)",
    )
    p.add_argument("--log-level", default=env.get("HIKARI_LOG_LEVEL", "INFO"))
    p.add_argument(
        "--replay-turn",
        type=Path,
        default=env.get("HIKARI_REPLAY_TURN"),
        help="replay a recorded JSONL turn on each request without loading models",
    )
    a = p.parse_args(argv)
    # A scripted turn should never read or change the speaker's personal data by default.
    transient = a.engines == "mock" or a.replay_turn is not None
    voice_path = ":memory:" if transient else str(DEFAULT_MEMORY_DB.with_name("voices.sqlite3"))
    return Config(
        port=a.port,
        profile=env.get("HIKARI_PROFILE", "auto"),
        language=env.get("HIKARI_LANGUAGE", "auto"),
        stt_provider=env.get("HIKARI_STT_PROVIDER", "local"),
        tts_provider=env.get("HIKARI_TTS_PROVIDER", "local"),
        speech_model=env.get("HIKARI_TTS_MODEL", ""),
        engines=a.engines,
        stt=a.stt or stt_engine_for(a.stt_model),
        stt_model=a.stt_model,
        llm_provider=a.llm_provider,
        llm_model=a.llm_model,
        llm_fallback=a.llm_fallback,
        llm_base_url=a.llm_base_url,
        llm_num_ctx=a.llm_num_ctx,
        tts_voice_en=a.voice_en,
        tts_voice_hi=a.voice_hi,
        tts_device=a.tts_device,
        tts_cache=a.tts_cache,
        output_latency_ms=a.output_latency_ms,
        memory=a.memory,
        embed_model=env.get("HIKARI_EMBED_MODEL", "embeddinggemma") if not transient else None,
        memory_db=a.memory_db or (":memory:" if transient else str(DEFAULT_MEMORY_DB)),
        voice_db=env.get("HIKARI_VOICE_DB", voice_path),
        proactive=a.proactive,
        log_level=a.log_level.upper(),
        replay_turn=a.replay_turn,
    )
