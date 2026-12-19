"""``find_ui``'s ``lang``: the catalogue and the refusal both name the shape the server takes.

The catalogue (``mcp_guide_tool_list``) is what every agent engine reads before
the handlers load; the server then checks the call against
``MCP_GUIDE_SCHEMAS``. A tag outside that shape (a script and a region,
``zh-Hant-TW``) is refused and the search does not run, so the Bot must learn
the shape before the call and from the refusal. What is accepted stays as it
was: only the words change.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew import mcp_guide
from kiro_crew.mcp_guide_tool_list import _tool_definitions
from kiro_crew.validation import MCP_GUIDE_SCHEMAS


def _lang_hint() -> str:
    (spec,) = [f for f in MCP_GUIDE_SCHEMAS["find_ui"].fields if f.name == "lang"]
    return spec.pattern_hint


def _find_ui_lang() -> dict[str, Any]:
    tool = next(t for t in _tool_definitions() if t["name"] == "find_ui")
    lang: dict[str, Any] = tool["inputSchema"]["properties"]["lang"]
    return lang


def _answer(args: dict[str, Any]) -> str:
    """The guarded entry the stdio server calls: schema check, then the handler."""
    return mcp_guide._call_tool("find_ui", args)


#: Tags a model writes for "the language of their words", with whether the
#: server answers them, as it did before the catalogue named the shape.
_ACCEPTED = ["zh-CN", "zh-Hant", "zh_CN", "zh-cn", "en", "ja", "yue", "pt-BR", "es-419", ""]
_REFUSED = ["zh-Hant-TW", "sr-Latn-RS", "yue-Hant-HK", "Chinese", "e", "en-", "en-x", "zh CN"]


@pytest.mark.parametrize("tag", _ACCEPTED)
@pytest.mark.parametrize("mode", [{"query": "older sessions"}, {"area": "composer"}])
def test_a_tag_the_server_took_is_still_answered(tag: str, mode: dict[str, Any]) -> None:
    answer = _answer({**mode, "lang": tag})
    assert not answer.startswith("Error"), answer
    assert json.loads(answer)


@pytest.mark.parametrize("tag", _REFUSED)
@pytest.mark.parametrize("mode", [{"query": "older sessions"}, {"area": "composer"}])
def test_a_refused_tag_is_told_the_shape_to_send(tag: str, mode: dict[str, Any]) -> None:
    answer = _answer({**mode, "lang": tag})
    assert answer.startswith("Error: lang: invalid format"), answer
    hint = _lang_hint()
    assert hint, "the lang refusal names no shape"
    assert answer == f"Error: lang: invalid format ({hint})"


def test_the_catalogue_states_the_refusals_shape_before_the_call() -> None:
    lang = _find_ui_lang()
    hint = _lang_hint()
    assert hint.startswith("expected ")
    assert hint.removeprefix("expected ") in lang.get("description", "")
    # The advertised keywords are unchanged: an engine that checks the schema
    # admits and refuses what it did before.
    assert {k: v for k, v in lang.items() if k != "description"} == {
        "type": "string",
        "maxLength": 16,
    }
