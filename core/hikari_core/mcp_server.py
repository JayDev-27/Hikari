"""Opt-in stdio bridge for local MCP hosts. Never starts a listener or a second core."""

import os

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .bridges.core_client import CoreClient

server = FastMCP("Hikari")
core = CoreClient(f"ws://127.0.0.1:{int(os.environ.get('HIKARI_PORT', '8765'))}/ws")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def hikari_status() -> dict:
    """Check the running desktop core and list its capabilities."""
    return {"connected": True, "capabilities": await core.ping()}


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, openWorldHint=True))
async def ask_hikari(message: str) -> str:
    """Send one message to the active character. Shares history, memory and voice output with the desktop
    and can interrupt a turn. Use only on the user's request. Her configured provider may be remote.
    """
    if not message.strip() or len(message) > 4000:
        raise ValueError("Send between 1 and 4000 characters.")
    reply = await core.ask_text(message.strip())
    if not reply.text:
        raise RuntimeError(reply.error or f"No response ({reply.reason})")
    return reply.text


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
