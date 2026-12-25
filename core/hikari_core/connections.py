"""One confirmed desktop request per process. No agent launcher on the core WebSocket."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import sys
import tempfile
from pathlib import Path

FREE_MODEL = re.compile(r"opencode/[A-Za-z0-9._-]+-free")
MAX_REPLY = 16000


class ConnectionFailure(Exception):
    pass


def agent_args(name: str, model: str = "") -> list[str]:
    if name == "claude":
        return ["claude", "-p", "--no-session-persistence", "--strict-mcp-config", "--tools", ""]
    if name == "codex":
        return [
            "codex",
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "-",
        ]
    if name == "hermes":
        return ["hermes", "chat", "--query-file", "-", "--oneshot", "--quiet"]
    if name == "opencode":
        if not model or not FREE_MODEL.fullmatch(model):
            raise ConnectionFailure("Select a free OpenCode model in Settings.")
        return ["opencode", "run", "--standalone", "--agent", "plan", "--model", model]
    raise ConnectionFailure("Unknown agent.")


async def ask_agent(name: str, text: str, model: str) -> str:
    return await _run_cli(agent_args(name, model), text)


async def _run_cli(args: list[str], text: str) -> str:
    name = args[0]
    home = Path.home()
    env = {k: os.environ[k] for k in ("HOME", "USER", "LANG", "TMPDIR") if k in os.environ}
    env["PATH"] = os.pathsep.join(
        [
            str(home / ".local/bin"),
            str(home / ".local/node/bin"),
            str(home / ".hermes/hermes-agent/venv/bin"),
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            os.environ.get("PATH", ""),
        ]
    )
    env["NO_COLOR"] = "1"
    with tempfile.TemporaryDirectory(prefix="hikari-ask-") as cwd:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=cwd,
                env=env,
                start_new_session=True,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            raise ConnectionFailure(f"Install {name} and sign in with its CLI first.") from exc
        try:
            assert proc.stdin and proc.stdout
            proc.stdin.write(text.encode())
            await proc.stdin.drain()
            proc.stdin.close()
            output = bytearray()
            while data := await proc.stdout.read(8192):
                output.extend(data)
                if len(output) > 512 * 1024:
                    raise ConnectionFailure("Agent response exceeded the size limit.")
            code = await proc.wait()
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
    answer = output.decode(errors="replace").strip()
    if code or not answer:
        raise ConnectionFailure(f"{name} returned no answer. Check its CLI version, sign-in and model availability.")
    return answer


DESKTOP_SERVERS = {
    "peekaboo": ("peekaboo", "mcp"),
    "macos": ("macos-mcp", "serve"),
}
# Explicit, single UI operations. Never dispatch a shell, arbitrary script, or autonomous agent.
DESKTOP_TOOLS = {
    "peekaboo": {"permissions", "list", "see", "click", "type", "press", "scroll", "move", "window", "menu"},
    "macos": {"snapshot", "click", "type", "scroll", "move", "shortcut", "wait"},
}


def parse_call(text: str) -> tuple[str, dict]:
    tool, *rest = text.split(maxsplit=1)
    try:
        args = json.loads(rest[0]) if rest else {}
        if not isinstance(args, dict) or (tool == "list" and rest):
            raise ValueError
    except ValueError as exc:
        raise ConnectionFailure('Use list or tool_name {"argument":"value"}.') from exc
    return tool, args


async def mcp_request(read, write, tool, args, allowed=None):
    from mcp import ClientSession

    async with ClientSession(read, write) as session:
        await session.initialize()
        if tool == "list":
            page = await session.list_tools()
            return (
                "\n".join(
                    f"{t.name}  {json.dumps(t.inputSchema)}"
                    for t in page.tools
                    if allowed is None or t.name.lower() in allowed
                )
                or "No supported tools."
            )
        result = await session.call_tool(tool, args)
        body = "\n".join(c.text for c in result.content if c.type == "text")
        if not body and result.structuredContent is not None:
            body = json.dumps(result.structuredContent, ensure_ascii=False)
        return ("Tool error: " if result.isError else "") + (body or "No text returned.")


async def desktop_mcp(name: str, text: str) -> str:
    from mcp import StdioServerParameters
    from mcp.client.stdio import stdio_client

    command, subcommand = DESKTOP_SERVERS[name]
    tool, args = parse_call(text)
    allowed = DESKTOP_TOOLS[name]
    if tool != "list" and tool.lower() not in allowed:
        raise ConnectionFailure("Unsupported desktop tool. Use list to see allowed operations.")
    locations = [Path.home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    binary = next(
        (
            folder / command
            for folder in locations
            if (folder / command).is_file() and os.access(folder / command, os.X_OK)
        ),
        None,
    )
    if not binary:
        raise ConnectionFailure(f"Install {command} in ~/.local/bin, /opt/homebrew/bin or /usr/local/bin first.")
    path = os.pathsep.join([*map(str, locations), "/usr/bin", "/bin"])
    # MCP's stdio transport passes only a minimal platform environment plus these fields.
    with tempfile.TemporaryDirectory(prefix="hikari-desktop-") as cwd:
        params = StdioServerParameters(command=str(binary), args=[subcommand], env={"PATH": path}, cwd=cwd)
        async with stdio_client(params) as (read, write):
            return await mcp_request(read, write, tool, args, allowed)


async def ask_mcp(url: str, text: str) -> str:
    import httpx
    from mcp.client.streamable_http import streamable_http_client

    if not url:
        raise ConnectionFailure("Add a Streamable HTTP server in Settings → Connections first.")
    tool, args = parse_call(text)
    async with httpx.AsyncClient(follow_redirects=False, timeout=60) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            return await mcp_request(read, write, tool, args)


async def models(provider: str, url: str) -> list[str]:
    """Explicit discovery only. No user messages, system prompts or memories in these requests."""
    import httpx

    from .config import PROVIDERS

    if provider == "opencode":
        lines = (await _run_cli(["opencode", "models"], "")).splitlines()
        ids = [line.strip() for line in lines if FREE_MODEL.fullmatch(line.strip())]
    else:
        local = provider == "local"
        if provider != "custom":
            url = PROVIDERS["ollama" if local else provider]["base_url"]
        key = os.environ.get("HIKARI_DISCOVERY_KEY")
        headers = {"Authorization": f"Bearer {key}"} if key and not local else {}
        path = "/api/tags" if local else "/models"
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(url.rstrip("/") + path, headers=headers)
            if response.status_code != 200:
                raise ConnectionFailure(
                    f"Model list unavailable (HTTP {response.status_code}). Check the key or enter an ID."
                )
            items = response.json().get("models" if local else "data", [])
            ids = [item.get("name" if local else "id") for item in items if isinstance(item, dict)]
    allowed = {s for s in ids if isinstance(s, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/@+#-]{0,199}", s)}
    if not allowed:
        raise ConnectionFailure("No models found. You can enter an ID manually.")
    return sorted(allowed)[:2000]


async def run(request: dict) -> str:
    if request["name"] == "models":
        async with asyncio.timeout(15):
            return json.dumps(await models(request["provider"], request["url"]))
    name, text = request["name"], request["text"].strip()
    if not text or len(text) > 4000:
        raise ConnectionFailure("Send between 1 and 4000 characters.")
    async with asyncio.timeout(120):
        if name == "mcp":
            answer = await ask_mcp(request["url"], text)
        elif name in DESKTOP_SERVERS:
            answer = await desktop_mcp(name, text)
        else:
            answer = await ask_agent(name, text, request["model"])
    return answer if len(answer) <= MAX_REPLY else answer[:MAX_REPLY] + "\n… (truncated)"


def main() -> None:
    try:
        print(asyncio.run(run(json.load(sys.stdin))))
    except ConnectionFailure as exc:
        sys.exit(str(exc))
    except TimeoutError:
        sys.exit("Connection timed out.")
    except Exception:
        sys.exit("Connection failed. Check the agent or MCP server and its permissions.")
