"""Messaging bridges: chat with Hikari from a phone over WhatsApp (Cloud API) or Telegram (Bot API).

The bridge is a separate process (`hikari-bridge`) and a protocol client of the running core, like the desktop app
or the protocol console: each phone message becomes a `text.in` (or push-to-talk audio for a voice note) on
ws://127.0.0.1:8765/ws, and her reply (the sentences she spoke, `tts.chunk.text`) goes back to the chat.
See core/README.md "Messaging bridge" and DECISIONS.md 2026-12-09.
"""
