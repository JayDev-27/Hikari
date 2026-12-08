from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((REPO / "packages/protocol/schema/protocol.schema.json").read_text())


def _validator(def_name: str) -> Draft202012Validator:
    # Resolve $refs against the whole schema document.
    return Draft202012Validator({"$ref": f"#/$defs/{def_name}", "$defs": SCHEMA["$defs"]})


ENVELOPE = _validator("Envelope")
PAYLOAD_VALIDATORS = {t: _validator(name) for t, name in SCHEMA["x-payloads"].items()}


def schema_errors(env: dict) -> list[str]:
    """Validate a whole frame (envelope + payload) against protocol.schema.json."""
    errs = [f"envelope: {e.message}" for e in ENVELOPE.iter_errors(env)]
    v = PAYLOAD_VALIDATORS.get(env.get("type"))
    if v:
        errs += [f"{env['type']}.{'.'.join(map(str, e.path))}: {e.message}" for e in v.iter_errors(env["payload"])]
    return errs


@pytest.fixture
def assert_valid():
    def check(frames: list[dict]) -> None:
        bad = {i: schema_errors(f) for i, f in enumerate(frames)}
        bad = {i: e for i, e in bad.items() if e}
        assert not bad, f"invalid frames: {[(frames[i]['type'], e) for i, e in bad.items()]}"

    return check
