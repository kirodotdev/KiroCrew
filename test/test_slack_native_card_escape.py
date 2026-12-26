"""A DM or group-channel approval card escapes its agent-authored text too.

Only a code channel's card escaped mrkdwn entities and swapped literal code
fences, so a command such as ``\\`\\`\\`x\\`\\`\\` <!here>`` closed the card's code
block and pinged in any other card. Every card now does both; buttons and the
rest of the card are unchanged.
"""

from __future__ import annotations

import json

from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack.approval_card import INPUT_HIDDEN
from kiro_crew.slack.format import CODE_FENCE_STAND_IN
from kiro_crew.slack.handler import _build_approval_blocks

_EVIL = "```x``` <!here>"


def _event(tool_input: str, title: str = "Run", purpose: str = "") -> LLMEvent:
    return LLMEvent(
        kind="permission_request",
        request_id="req-1",
        title=title,
        options=[],
        tool_input=tool_input,
        tool_purpose=purpose,
    )


def _texts(blocks: list[dict]) -> list[str]:
    out = []
    for b in blocks:
        if b.get("type") == "section":
            out.append(b["text"]["text"])
        elif b.get("type") == "context":
            out.extend(e["text"] for e in b["elements"])
    return out


def _code_text(blocks: list[dict]) -> str:
    return next(t for t in _texts(blocks) if t.startswith("```") and t.endswith("```"))


def test_dm_card_keeps_one_code_block_and_escapes_the_entity():
    code = _code_text(_build_approval_blocks(_event(_EVIL), is_dm=True))
    assert code.count("```") == 2
    assert CODE_FENCE_STAND_IN in code
    assert "<!here>" not in code and "&lt;!here&gt;" in code


def test_group_channel_card_escapes_title_and_purpose():
    blocks = _build_approval_blocks(
        _event("ls", title="t <!channel>", purpose="p <@U123>"), is_dm=False
    )
    footer = " ".join(_texts(blocks))
    assert "<!channel>" not in footer and "<@U123>" not in footer
    assert "&lt;!channel&gt;" in footer


def test_ampersand_and_angle_bracket_show_their_text_as_slack_renders_it():
    # Slack shows &amp; / &lt; / &gt; as & < >, which is the real command text.
    code = _code_text(_build_approval_blocks(_event("a && b < c"), is_dm=True))
    assert code == "```a &amp;&amp; b &lt; c```"


# Legit uses: unchanged.


def test_code_channel_card_is_unchanged():
    blocks = _build_approval_blocks(
        _event('{"command": "ls -la"}'), is_dm=False, channel_trust=True
    )
    actions = next(b for b in blocks if b["type"] == "actions")["elements"]
    assert [a["action_id"] for a in actions][-1] == "reject_tool"
    assert any("Trust" in a["text"]["text"] for a in actions)
    assert "ls -la" in _code_text(blocks)


def test_buttons_carry_the_same_request_id_and_trust_in_a_dm():
    blocks = _build_approval_blocks(_event(_EVIL), is_dm=True)
    actions = next(b for b in blocks if b["type"] == "actions")["elements"]
    assert len({a["value"] for a in actions}) == 1
    assert "req-1" in actions[0]["value"]
    assert len(actions) == 3  # Approve, Trust session, Reject


def test_plain_command_text_is_unchanged():
    assert _code_text(_build_approval_blocks(_event("ls -la"), is_dm=True)) == "```ls -la```"


def test_hidden_input_line_still_shown():
    texts = json.dumps(_build_approval_blocks(_event("ls \u202e x"), is_dm=True))
    assert json.dumps(INPUT_HIDDEN)[1:-1] in texts
