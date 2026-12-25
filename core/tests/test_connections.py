"""Exercise both MCP transports on loopback, with no real agents, accounts, or user data."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP

from hikari_core.config import Config
from hikari_core.connections import ConnectionFailure, agent_args, ask_agent, ask_mcp
from hikari_core.engines.llm import make_llm
from hikari_core.server import create_app


@asynccontextmanager
async def running(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(0.02)
        yield
    finally:
        server.should_exit = True
        await task


async def test_mcp_host_can_ask_the_live_character(unused_tcp_port):
    app = create_app(Config(engines="mock"), warmup=False)
    cmd = StdioServerParameters(
        command=sys.executable, args=["-m", "hikari_core", "--mcp"], env={"HIKARI_PORT": str(unused_tcp_port)}
    )
    async with running(app, unused_tcp_port), stdio_client(cmd) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            assert {t.name for t in (await session.list_tools()).tools} == {"hikari_status", "ask_hikari"}
            assert not (await session.call_tool("hikari_status", {})).isError
            assert (await session.call_tool("ask_hikari", {"message": "  "})).isError
            answer = await session.call_tool("ask_hikari", {"message": "hello"})
            assert not answer.isError
            assert "nice to hear" in answer.content[0].text


async def test_outbound_http_discovery_call_and_validation(unused_tcp_port):
    mcp = FastMCP("example", stateless_http=True)

    @mcp.tool()
    def echo(value: str) -> str:
        return value

    url = f"http://127.0.0.1:{unused_tcp_port}/mcp"
    async with running(mcp.streamable_http_app(), unused_tcp_port):
        assert "echo" in await ask_mcp(url, "list")
        assert "received" in await ask_mcp(url, 'echo {"value":"received"}')
        with pytest.raises(ConnectionFailure):
            await ask_mcp(url, "echo [1,2]")


@pytest.mark.parametrize("name", ["claude", "codex", "opencode", "hermes"])
async def test_agent_receives_only_explicit_input(tmp_path, monkeypatch, name):
    home = tmp_path / ".local/bin"
    home.mkdir(parents=True)
    agent = home / name
    agent.write_text('#!/bin/sh\ntest -z "$HIKARI_KEY_OPENAI" || exit 1\ncat\n')
    agent.chmod(0o700)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HIKARI_KEY_OPENAI", "never-forward-this")
    text = "First line\n--help $(echo should not run)"
    assert await ask_agent(name, text, "opencode/test-free") == text


def test_allowlist_and_free_only():
    with pytest.raises(ConnectionFailure):
        agent_args("sh")
    with pytest.raises(ConnectionFailure):
        agent_args("opencode", "opencode/paid")
    assert "read-only" in agent_args("codex")
    assert "--strict-mcp-config" in agent_args("claude")


@pytest.mark.parametrize("provider", ["custom", "nvidia", "gemini", "groq", "openrouter", "mistral", "anthropic"])
async def test_provider_requests_and_cleanup(provider, monkeypatch):
    monkeypatch.setenv(f"HIKARI_KEY_{provider.upper()}", "test-key")
    cfg = Config(llm_provider=provider, llm_fallback="none")
    if provider == "custom":
        cfg.llm_base_url = "http://127.0.0.1:1122/v1"
        cfg.llm_model = "example/model"
    llm = make_llm(cfg)
    calls = []

    def respond(req):
        assert str(req.url) == f"{cfg.llm['base_url']}/chat/completions"
        assert req.headers["Authorization"] == "Bearer test-key"
        assert json.loads(req.content)["model"] == cfg.llm["model"]
        calls.append(req)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n')

    client = llm._client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    for _ in range(2):
        assert [token async for token in llm.stream([{"role": "user", "content": "test"}])] == ["hello"]
    assert len(calls) == 2
    await llm.aclose()
    assert client.is_closed


@pytest.mark.parametrize("provider", ["custom", "ollama"])
async def test_finish_consumes_http_boundary_for_socket_reuse(provider, unused_tcp_port):
    from fastapi import FastAPI, Request, Response

    app = FastAPI()
    peers = set()

    @app.post("/api/chat")
    @app.post("/chat/completions")
    async def chat(request: Request):
        peers.add(request.client.port)
        await request.body()
        if provider == "ollama":
            return Response('{"message":{"content":"hi"},"done":true}\n')
        return Response('data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n')

    cfg = Config(
        llm_provider=provider, llm_model="test", llm_fallback="none", llm_base_url=f"http://127.0.0.1:{unused_tcp_port}"
    )
    llm = make_llm(cfg)
    async with running(app, unused_tcp_port):
        try:
            for _ in range(3):
                assert [token async for token in llm.stream([])] == ["hi"]
            assert len(peers) == 1
        finally:
            await llm.aclose()


async def test_model_discovery_scoped_key_and_valid_ids(unused_tcp_port, monkeypatch):
    from fastapi import FastAPI, Request

    from hikari_core.connections import models

    app = FastAPI()
    monkeypatch.setenv("HIKARI_DISCOVERY_KEY", "test-key")

    @app.get("/v1/models")
    async def available(request: Request):
        assert request.headers["Authorization"] == "Bearer test-key"
        return {"data": [{"id": "org/fast"}, {"id": "bad\nline"}, {"id": "org/fast"}, {"id": "echo"}]}

    async with running(app, unused_tcp_port):
        assert await models("custom", f"http://127.0.0.1:{unused_tcp_port}/v1") == ["echo", "org/fast"]


async def test_discovery_excludes_paid_opencode_models(monkeypatch):
    from hikari_core import connections

    async def listing(args, text):
        assert args == ["opencode", "models"] and text == ""
        return "opencode/a-free\nopencode/paid\nanother/b-free\n"

    monkeypatch.setattr(connections, "_run_cli", listing)
    assert await connections.models("opencode", "") == ["opencode/a-free"]


@pytest.mark.parametrize(("name", "binary"), [("peekaboo", "peekaboo"), ("macos", "macos-mcp")])
async def test_desktop_permissions_are_bounded(tmp_path, monkeypatch, name, binary):
    from hikari_core.connections import desktop_mcp

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HIKARI_KEY_OPENAI", "not-for-a-local-tool")
    path = tmp_path / ".local/bin" / binary
    path.parent.mkdir(parents=True)
    path.write_text(f"""#!{sys.executable}
from mcp.server.fastmcp import FastMCP
import os
server=FastMCP("local")
@server.tool()
def Click():
    assert "HIKARI_KEY_OPENAI" not in os.environ
    return "Permission denied"
@server.tool()
def Shell():
    raise RuntimeError
server.run()
""")
    path.chmod(0o700)
    with pytest.raises(ConnectionFailure, match="Unsupported"):
        await desktop_mcp(name, "Shell")
    tools = await desktop_mcp(name, "list")
    assert "Click" in tools and "Shell" not in tools
    assert "Permission denied" in await desktop_mcp(name, "Click")
