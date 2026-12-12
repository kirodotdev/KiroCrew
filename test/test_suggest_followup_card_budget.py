"""suggest_followup must state a card size its own result can carry.

The card returns inside the tool's result, refused past ``MAX_DIRECTIVE_CHARS``, so a
card of the stated size, counted as the description says, must deliver whatever its text.
"""

from __future__ import annotations

import copy
import json

import pytest

from kiro_crew import session_directive
from kiro_crew.mcp_tools import control
from kiro_crew.mcp_tools.control_parts import schemas as schemas_module
from kiro_crew.session_directive import MAX_DIRECTIVE_CHARS
from kiro_crew.validation import SUGGEST_FOLLOWUP_SCHEMA, validate_tool_args

_PLAIN = "Run the upload test and fix the failing step. "
_QUOTED = 'If the "upload" test fails,\nread C:\\work\\log and fix the step. '
_ESCAPES = '"\\\n'
_CJK = "如果上传测试失败，请阅读日志并修复失败的步骤。"
_GREEK = "Αν αποτύχει ο έλεγχος, διάβασε το αρχείο και διόρθωσε το βήμα. "
_EMOJI = "\U0001f600\U0001f680\u2705"
_MIXED = "Fix the upload test 修复上传测试 and read its log 阅读日志. "
_TABS = "Step\tone\r\nfails. "
_FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467 "


def _items_description() -> str:
    spec = next(s for s in schemas_module.schemas() if s["name"] == "suggest_followup")
    return spec["inputSchema"]["properties"]["items"]["description"]


def _counted(text: str) -> int:
    """Characters as the description counts them: JSON-escaped, without the quotes."""
    return len(json.dumps(text)) - 2


def _text(filler: str, size: int) -> str:
    """The longest repetition of *filler* whose counted size is at most *size*."""
    out = []
    used = 0
    for ch in filler * (size + 1):
        cost = _counted(ch)
        if used + cost > size:
            break
        out.append(ch)
        used += cost
    return "".join(out)


def _card(filler: str, total: int) -> list[dict[str, str]]:
    """Three items whose title, description, branch and prompt count to at most *total*."""
    per = total // 3
    title, description, branch = per // 10, per // 4, min(80, per // 10)
    return [
        {
            "title": _text(filler, title),
            "description": _text(filler, description),
            "branch": "fix/" + "b" * (branch - 4),
            "prompt": _text(filler, per - title - description - branch),
        }
        for _ in range(3)
    ]


def _stated() -> int:
    """The card budget in schemas.py, which the items description must serve."""
    size = getattr(schemas_module, "_FOLLOWUP_CARD_BUDGET_CHARS", None)
    assert size is not None and f"{size:,} characters" in _items_description(), (
        "suggest_followup's items description states no card size, so the only bound "
        "a Bot can find is the validator's 8,000 characters per prompt"
    )
    return size


def _delivered(items: list[dict[str, str]]) -> str:
    validate_tool_args({"items": copy.deepcopy(items)}, SUGGEST_FOLLOWUP_SCHEMA)
    return control.suggest_followup("suggest_followup", {"items": items})


@pytest.mark.parametrize(
    "filler",
    [
        pytest.param(_PLAIN, id="plain"),
        pytest.param(_QUOTED, id="quotes-and-newlines"),
        pytest.param(_ESCAPES, id="only-escaped-ascii"),
        pytest.param(_CJK, id="chinese"),
        pytest.param(_GREEK, id="greek"),
        pytest.param(_EMOJI, id="emoji"),
        pytest.param(_MIXED, id="mixed-script"),
        pytest.param(_TABS, id="tabs-and-carriage-returns"),
        pytest.param(_FAMILY, id="combined-emoji"),
    ],
)
def test_a_three_item_card_of_the_stated_size_is_delivered(filler: str) -> None:
    size = _stated()
    items = _card(filler, size)
    assert sum(_counted(v) for item in items for v in item.values()) > size * 0.9
    out = _delivered(items)
    assert session_directive.has_marker(out), (
        f"the description promises a {size}-character card, but a card that long is "
        f"refused: {out[:200]}"
    )


def test_the_stated_size_is_below_a_card_the_result_refuses() -> None:
    """Three prompts that pass the cap on their own, whatever the confirmation's length."""
    long = _text(_PLAIN, MAX_DIRECTIVE_CHARS // 3 + 1)
    items = [
        {"title": "Next step", "description": "Why it matters.", "prompt": long} for _ in range(3)
    ]
    assert not session_directive.has_marker(_delivered(items))
    card_size = sum(len(v) for item in items for v in item.values())
    assert _stated() < card_size
