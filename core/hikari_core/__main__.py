"""`uv run hikari-core [--port 8765] [--engines auto|say|mock]` (see core/README.md)."""

from __future__ import annotations

import logging
import os
import sys
import warnings


def main(argv: list[str] | None = None) -> None:
    from .config import from_env_and_args

    args = argv if argv is not None else sys.argv[1:]
    if args == ["--mcp"]:
        from .mcp_server import main as serve

        return serve()
    if args == ["--connection"]:
        from .connections import main as connect

        return connect()
    cfg = from_env_and_args(args)
    logging.basicConfig(level=cfg.log_level, format="%(asctime)s.%(msecs)03d %(name)s %(message)s", datefmt="%H:%M:%S")
    # Quiet third-party noise (torch/transformers warnings from Kokoro).
    warnings.filterwarnings("ignore")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    for noisy in ("httpx", "httpx2", "httpcore", "huggingface_hub", "phonemizer", "transformers", "torch"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    import uvicorn

    from .server import create_app

    try:
        app = create_app(cfg)
    except ValueError as exc:
        if cfg.replay_turn is None:
            raise
        raise SystemExit(str(exc)) from exc
    logging.getLogger("hikari.core").info("Hikari core on ws://127.0.0.1:%d/ws", cfg.port)
    from . import parent_watch

    if (pid := parent_watch.parent_pid()) is not None:
        parent_watch.watch(pid)  # started by the app: exit if the app is killed (parent_watch.py)
    # 16 MiB frames: Voice Lab clips are ~2 MB of base64 (DECISIONS 2026-11-26 asks for ≥ 4 MB).
    uvicorn.run(app, host="127.0.0.1", port=cfg.port, ws_max_size=16 * 1024 * 1024, log_level="warning")


if __name__ == "__main__":
    main()
