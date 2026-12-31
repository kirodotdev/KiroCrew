"""The Rust types can send ``{}`` for an optional free-form object in a request body.

typify writes a plain ``Map`` skipped when empty for an optional object, so a Rust
caller could not send ``"avatar": {}``, the Owner PATCH's avatar reset.
``rust_spec.py`` makes such a field nullable in a closed (request) object, so typify
writes ``Option<Map>``: ``None`` leaves it out and ``Some({})`` sends ``{}``.
"""

from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "packages" / "crew-sdk" / "tools"
sys.path.insert(0, str(TOOLS))

import rust_spec  # noqa: E402


def _body(closed: bool) -> dict:
    schema = {
        "type": "object",
        "properties": {
            "avatar": {"type": "object"},
            "shape": {"type": "object", "properties": {"x": {"type": "string"}}},
            "picked": {"type": "object"},
        },
        "required": ["picked"],
    }
    if closed:
        schema["additionalProperties"] = False
    return rust_spec._convert(schema)


def test_an_optional_free_form_object_in_a_request_body_becomes_nullable() -> None:
    props = _body(closed=True)["properties"]
    assert props["avatar"]["type"] == ["object", "null"]
    # A required field, and an object with its own properties, keep their type.
    assert props["picked"]["type"] == "object"
    assert props["shape"]["type"] == "object"


def test_an_open_object_keeps_its_free_form_fields_as_they_were() -> None:
    assert _body(closed=False)["properties"]["avatar"]["type"] == "object"
