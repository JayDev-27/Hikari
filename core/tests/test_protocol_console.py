"""The generated protocol module is current, and the real protocol console (Person A's reference
client, apps/desktop/dev/protocol-console) passes a text turn and a voice turn against the core."""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from hikari_core.protocol import PAYLOADS

REPO = Path(__file__).resolve().parents[2]
CONSOLE = REPO / "apps/desktop/dev/protocol-console/console.mjs"


def test_generated_protocol_is_current():
    r = subprocess.run([sys.executable, str(REPO / "scripts/gen_protocol.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_every_message_type_has_a_payload_model():
    import json

    schema = json.loads((REPO / "packages/protocol/schema/protocol.schema.json").read_text())
    assert set(PAYLOADS) == set(schema["x-payloads"])


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def mock_core():
    if not shutil.which("node") or not CONSOLE.exists():
        pytest.skip("node or the protocol console isn't available")
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "hikari_core", "--engines", "mock", "--port", str(port)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    deadline = time.time() + 20
    while time.time() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("core didn't start")
    yield f"ws://127.0.0.1:{port}/ws"
    proc.terminate()
    proc.wait(timeout=10)


def _console(url: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["node", str(CONSOLE), "--url", url, "--timeout", "15", *args],
                          capture_output=True, text=True, timeout=30)


def test_console_text_turn(mock_core):
    r = _console(mock_core, "--say", "hello")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "tts.end" in r.stdout and "What are we doing today?" in r.stdout


def test_console_voice_turn(mock_core, tmp_path):
    wav = tmp_path / "speech.wav"
    rate = 16000
    x = (0.3 * np.sin(2 * np.pi * 200 * np.arange(rate * 2) / rate) * 32767).astype("<i2")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(x.tobytes())
    r = _console(mock_core, "--wav", str(wav), "--fast")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "(mock) 2.0 seconds of speech" in r.stdout
