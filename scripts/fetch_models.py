#!/usr/bin/env python3
"""Download the core's default models (never committed; see docs/LICENSES.md).

    uv --directory core run python ../scripts/fetch_models.py [--no-llm] [--llm-model qwen3.5:4b]

- Hima-ASR     Prahaladha/hima-asr-mlx-4bit (pinned)     (Apache-2.0 + Gemma Terms of Use, 0.38 GB) → HF cache
- Whisper STT  mlx-community/whisper-large-v3-turbo-q4   (MIT, 0.46 GB; `--stt whisper`, skip with --no-whisper)
- Kokoro TTS   hexgrad/Kokoro-82M + the en/hi voices        (Apache-2.0, ~0.35 GB) → Hugging Face cache
- Turn-taking  onnx-community/silero-vad + pipecat-ai/smart-turn-v3 (pinned; MIT / BSD-2, 11 MB) → HF cache
- LLM          `ollama pull qwen3.5:4b`                      (~4 GB) → Ollama's store

Needs `uv sync --extra speech` first. Override the cache with HF_HOME.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys

WHISPER = "mlx-community/whisper-large-v3-turbo-q4"
# Same repo, revision and files as core/hikari_core/engines/stt_hima.py (the core never runs code from the repo).
HIMA = "Prahaladha/hima-asr-mlx-4bit"
HIMA_REVISION = "d29cb7b2786e00f5c0fdcc9ae741181b3aca15ba"
HIMA_FILES = ["config.json", "model.safetensors", "mel_filters.npy", "tokenizer.json", "tokenizer_config.json",
              "preprocessor_config.json", "LICENSE", "NOTICE"]
KOKORO = "hexgrad/Kokoro-82M"
KOKORO_FILES = ["config.json", "kokoro-v1_0.pth", "voices/af_heart.pt", "voices/hf_alpha.pt"]
# Same as core/hikari_core/turns.py SILERO / SMART_TURN.
TURN_MODELS = [
    ("onnx-community/silero-vad", "e71cae966052b992a7eca6b17738916ce0eca4ec", "onnx/model.onnx"),
    ("pipecat-ai/smart-turn-v3", "f766f81d3cfdf7737ac64aad813d91bbfd56bf93", "smart-turn-v3.2-cpu.onnx"),
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-llm", action="store_true", help="skip `ollama pull` (e.g. when using a cloud LLM)")
    ap.add_argument("--llm-model", default="qwen3.5:4b")
    ap.add_argument("--no-whisper", action="store_true", help="skip Whisper (only needed for `--stt whisper`)")
    ap.add_argument("--voices", nargs="*", default=[], help="extra Kokoro voices, e.g. af_bella hm_omega")
    a = ap.parse_args()

    try:
        from huggingface_hub import hf_hub_download, snapshot_download
    except ImportError:
        print("huggingface_hub missing: run `uv sync --extra speech` in core/ first", file=sys.stderr)
        return 1

    print(f"→ {HIMA} @ {HIMA_REVISION[:8]} (Gemma Terms of Use apply to its text decoder; see docs/LICENSES.md)")
    snapshot_download(HIMA, revision=HIMA_REVISION, allow_patterns=HIMA_FILES)
    if not a.no_whisper:
        print(f"→ {WHISPER}")
        snapshot_download(WHISPER)
    print(f"→ {KOKORO}")
    for f in KOKORO_FILES + [f"voices/{v}.pt" for v in a.voices]:
        hf_hub_download(KOKORO, f)
    for repo, revision, name in TURN_MODELS:  # always-listening mode
        print(f"→ {repo} {name}")
        hf_hub_download(repo, name, revision=revision)

    if not a.no_llm:
        if not shutil.which("ollama"):
            print("ollama not found: install it from https://ollama.com (or pass --no-llm and use a cloud provider)",
                  file=sys.stderr)
            return 1
        print(f"→ ollama pull {a.llm_model}")
        if subprocess.run(["ollama", "pull", a.llm_model]).returncode != 0:
            print("ollama pull failed — is the Ollama app running?", file=sys.stderr)
            return 1
    print("models ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
