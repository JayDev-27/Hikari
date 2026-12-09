"""`uv run hikari-bridge` — chat with Hikari from your phone (see core/README.md "Messaging bridge").

Secrets (tokens, the app secret) come only from environment variables, so they never show up in `ps`; everything
else can also be a flag. A platform is enabled when its token is set. The core must be running (`pnpm core`).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

import httpx

from .core_client import DEFAULT_CORE_URL, CoreClient
from .relay import VOICE_REPLY_MODES, Relay, parse_allowlist
from .telegram import TelegramChannel, TelegramConfig
from .voice import VoiceUnavailable, ffmpeg_path, profile_jpeg
from .whatsapp import GRAPH_VERSION, WEBHOOK_PATH, WhatsAppChannel, WhatsAppConfig

log = logging.getLogger("hikari.bridge")

DEFAULT_WHATSAPP_PORT = 8780
# Her DP: the Reze character pack's avatar, in this checkout.
DEFAULT_PHOTO = Path(__file__).resolve().parents[3] / "characters/reze/avatar.webp"


def load_env_file(path: Path, env: dict[str, str] | os._Environ = os.environ) -> int:
    """KEY=value lines (optionally `export KEY=value`, quotes stripped) into `env`, without overriding variables that
    are already set. Returns how many were loaded."""
    if not path.is_file():
        return 0
    n = 0
    for line in path.read_text().splitlines():
        line = line.strip().removeprefix("export ").strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key and value and key not in env:
            env[key] = value
            n += 1
    return n


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    env = os.environ
    p = argparse.ArgumentParser(prog="hikari-bridge", description="WhatsApp / Telegram bridge to the Hikari core")
    p.add_argument("--core-url", default=env.get("HIKARI_CORE_URL", DEFAULT_CORE_URL))
    p.add_argument(
        "--voice-replies",
        choices=VOICE_REPLY_MODES,
        default=env.get("HIKARI_BRIDGE_VOICE_REPLIES", "mirror"),
        help="mirror (default): answer a voice note with a voice note too; always; off. Needs ffmpeg",
    )
    p.add_argument("--whatsapp-allow", default=env.get("HIKARI_WHATSAPP_ALLOW"), help="numbers allowed to chat")
    p.add_argument("--whatsapp-phone-number-id", default=env.get("HIKARI_WHATSAPP_PHONE_NUMBER_ID"))
    p.add_argument(
        "--whatsapp-port",
        type=int,
        default=int(env.get("HIKARI_WHATSAPP_PORT", DEFAULT_WHATSAPP_PORT)),
        help=f"local port of the webhook (127.0.0.1:<port>{WEBHOOK_PATH}); point your tunnel here",
    )
    p.add_argument("--whatsapp-graph-version", default=env.get("HIKARI_WHATSAPP_GRAPH_VERSION", GRAPH_VERSION))
    p.add_argument(
        "--set-whatsapp-photo",
        nargs="?",
        const=str(DEFAULT_PHOTO),
        metavar="IMAGE",
        help="set the WhatsApp business profile picture and exit (default image: characters/reze/avatar.webp). "
        "Needs HIKARI_WHATSAPP_APP_ID and ffmpeg",
    )
    p.add_argument("--whatsapp-app-id", default=env.get("HIKARI_WHATSAPP_APP_ID"), help="the Meta app's id")
    p.add_argument("--telegram-allow", default=env.get("HIKARI_TELEGRAM_ALLOW"), help="chat ids allowed to chat")
    p.add_argument("--no-whatsapp", action="store_true", help="don't start WhatsApp even if its token is set")
    p.add_argument("--no-telegram", action="store_true", help="don't start Telegram even if its token is set")
    p.add_argument("--log-level", default=env.get("HIKARI_LOG_LEVEL", "INFO"))
    return p.parse_args(argv)


def build(a: argparse.Namespace, env: dict[str, str] | os._Environ = os.environ):
    relay = Relay(CoreClient(a.core_url), voice_replies=a.voice_replies)
    whatsapp = telegram = None
    if env.get("HIKARI_WHATSAPP_TOKEN") and not a.no_whatsapp:
        whatsapp = WhatsAppChannel(
            WhatsAppConfig(
                token=env["HIKARI_WHATSAPP_TOKEN"],
                phone_number_id=a.whatsapp_phone_number_id or "",
                app_secret=env.get("HIKARI_WHATSAPP_APP_SECRET", ""),
                verify_token=env.get("HIKARI_WHATSAPP_VERIFY_TOKEN", ""),
                allow=parse_allowlist(a.whatsapp_allow),
                graph_version=a.whatsapp_graph_version,
            ),
            relay,
        )
    if env.get("HIKARI_TELEGRAM_TOKEN") and not a.no_telegram:
        telegram = TelegramChannel(
            TelegramConfig(token=env["HIKARI_TELEGRAM_TOKEN"], allow=parse_allowlist(a.telegram_allow)), relay
        )
    if whatsapp is None and telegram is None:
        raise ValueError("nothing to do: set HIKARI_WHATSAPP_TOKEN and/or HIKARI_TELEGRAM_TOKEN (see core/env.example)")
    return whatsapp, telegram


async def set_whatsapp_photo(whatsapp: WhatsAppChannel, image: Path, app_id: str) -> None:
    jpeg = await profile_jpeg(image.read_bytes())
    await whatsapp.set_profile_photo(jpeg, app_id)
    log.info("WhatsApp profile picture set from %s", image)


async def run(a: argparse.Namespace, whatsapp: WhatsAppChannel | None, telegram: TelegramChannel | None) -> None:
    import uvicorn

    jobs = []
    if whatsapp is not None:
        server = uvicorn.Server(
            uvicorn.Config(whatsapp.app(), host="127.0.0.1", port=a.whatsapp_port, log_level="warning")
        )
        log.info("WhatsApp: webhook on http://127.0.0.1:%d%s (expose it with a tunnel)", a.whatsapp_port, WEBHOOK_PATH)
        jobs.append(server.serve())
    if telegram is not None:
        jobs.append(telegram.run())
    await asyncio.gather(*jobs)


def main(argv: list[str] | None = None) -> None:
    # core/.env (pnpm bridge runs in core/): tokens stay out of shell history. HIKARI_ENV_FILE picks another file.
    loaded = load_env_file(Path(os.environ.get("HIKARI_ENV_FILE", ".env")))
    a = parse_args(argv if argv is not None else sys.argv[1:])
    logging.basicConfig(level=a.log_level.upper(), format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpcore", "websockets"):  # httpx logs request URLs, and Telegram's contain the token
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        whatsapp, telegram = build(a)
    except ValueError as e:
        raise SystemExit(f"hikari-bridge: {e}") from e
    if a.set_whatsapp_photo:
        if whatsapp is None or not a.whatsapp_app_id:
            raise SystemExit("hikari-bridge: --set-whatsapp-photo needs WhatsApp configured and HIKARI_WHATSAPP_APP_ID")
        try:
            asyncio.run(set_whatsapp_photo(whatsapp, Path(a.set_whatsapp_photo), a.whatsapp_app_id))
        except (OSError, VoiceUnavailable, httpx.HTTPError) as e:
            raise SystemExit(f"hikari-bridge: {e}") from e
        return
    if ffmpeg_path() is None:
        log.warning("ffmpeg not found: voice notes are off (brew install ffmpeg)")
    if loaded:
        log.info("read %d settings from %s", loaded, os.environ.get("HIKARI_ENV_FILE", ".env"))
    log.info("relaying to the core at %s", a.core_url)
    try:
        asyncio.run(run(a, whatsapp, telegram))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
