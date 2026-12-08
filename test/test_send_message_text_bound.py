"""send_message tells the model the bound its validator holds ``text`` to.

``SEND_MESSAGE_SCHEMA`` refuses a longer ``text`` outright, so a model that is not
told the bound before it writes finds out only after composing the whole message,
and nothing is delivered. The served schema must carry the validator's own bound.
"""

from __future__ import annotations

import pytest

from kiro_crew.mcp_tools.messaging import schemas
from kiro_crew.validation import SEND_MESSAGE_SCHEMA, ValidationError, validate_tool_args
from kiro_crew.validation_parts.json_schema_args import validate_mcp_tool_arguments

_TEXT_MAX = next(f.max_len for f in SEND_MESSAGE_SCHEMA.fields if f.name == "text")


def _served_text() -> dict:
    tool = next(s for s in schemas() if s["name"] == "send_message")
    return tool["inputSchema"]["properties"]["text"]


def test_the_served_text_bound_is_the_validators():
    assert _served_text().get("maxLength") == _TEXT_MAX


def test_the_text_description_names_the_bound():
    assert f"HARD LIMIT: {_TEXT_MAX} characters" in _served_text()["description"]


@pytest.mark.parametrize("size", [_TEXT_MAX - 1, _TEXT_MAX, _TEXT_MAX + 1])
def test_the_served_schema_and_the_validator_agree_on_every_size(size):
    text = "x" * size
    served = {"type": "object", "properties": {"text": _served_text()}}
    try:
        validate_mcp_tool_arguments({"text": text}, served)
        served_ok = True
    except ValidationError:
        served_ok = False
    try:
        validate_tool_args({"text": text}, SEND_MESSAGE_SCHEMA)
        validator_ok = True
    except ValidationError:
        validator_ok = False
    assert served_ok == validator_ok == (size <= _TEXT_MAX)
