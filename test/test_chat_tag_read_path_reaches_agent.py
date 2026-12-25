"""chat_tag must not send an agent to a tag list its own result never carries.

The applier's text, which lists the tags, lands only on the dashboard's tool row
(``dashboard/chat_turn/tool_results.py``), so the texts must name the ``[BOARD]`` line.
"""

from __future__ import annotations

import re

import pytest
from test_chat_tag_directive import (  # noqa: F401
    _VOCAB,
    _apply,
    _FakeSlot,
    _FakeState,
    _hermetic_signing_secret,
    _no_disk,
)

from kiro_crew import session_directive
from kiro_crew.mcp_tools import control
from kiro_crew.mcp_tools.control_parts.schemas import schemas

#: What tells the agent that its own result carries the session's tags.
_RESULT_LISTS_TAGS = re.compile(
    r"result reports the session's resulting tag|how you READ your own current tags",
    re.IGNORECASE,
)


def _description() -> str:
    return next(s for s in schemas() if s["name"] == "chat_tag")["description"]


@pytest.mark.asyncio
async def test_the_read_call_does_not_promise_tags_its_result_lacks() -> None:
    slot = _FakeSlot(tags=["review", "urgent"])
    # A call that only reads: "a no-op add of a tag already present".
    args = {"add": ["urgent"]}
    agent_reads = session_directive.strip_marker(control.chat_tag("chat_tag", dict(args)))
    applied = await _apply(_FakeState(_VOCAB), slot, args)
    # The applier knows the tags; its text goes to the dashboard row only.
    assert applied == "No change. This session currently carries: Review, Urgent."
    assert "Review" not in agent_reads
    told = [
        where
        for where, text in (("description", _description()), ("result", agent_reads))
        if _RESULT_LISTS_TAGS.search(text)
    ]
    assert not told, (
        f"the {' and '.join(told)} tell the agent its result lists the session's tags, "
        f"but the result it reads lists none: {agent_reads[:240]!r}"
    )
    assert "[BOARD]" in _description(), "the description must name where the tags are"
    assert "[BOARD]" in agent_reads, "the reply must name where the tags are"


@pytest.mark.asyncio
async def test_a_set_state_result_does_not_promise_tags_it_does_not_carry() -> None:
    slot = _FakeSlot(tags=["review"])
    args = {"set_state": "done"}
    agent_reads = session_directive.strip_marker(control.chat_tag("chat_tag", dict(args)))
    applied = await _apply(_FakeState(_VOCAB), slot, args)
    assert applied == "Board tags updated. This session now carries: Done."
    assert "Done." not in agent_reads
    assert not _RESULT_LISTS_TAGS.search(agent_reads), agent_reads[:240]


@pytest.mark.parametrize(
    ("tool", "args", "claim"),
    [
        ("chat_rename", {"title": "Audit"}, "result reports the title"),
        (
            "suggest_followup",
            {"items": [{"title": "t", "description": "d", "prompt": "p"}]},
            "tool result tells you",
        ),
    ],
)
def test_sibling_directive_texts_do_not_promise_an_outcome_in_the_result(tool, args, claim) -> None:
    """The same cause: their outcomes also reach only the dashboard row."""
    description = next(s for s in schemas() if s["name"] == tool)["description"]
    agent_reads = session_directive.strip_marker(getattr(control, tool)(tool, dict(args)))
    assert claim not in description
    assert claim not in agent_reads


def test_the_texts_do_not_deny_a_slot_bound_thread_its_board_line() -> None:
    """A linked Slack thread's turn runs on the slot, whose tags fill its [BOARD] line."""
    agent_reads = session_directive.strip_marker(control.chat_tag("chat_tag", {"add": ["review"]}))
    for where, text in (("description", _description()), ("result", agent_reads)):
        flat = " ".join(text.split())
        assert "messaging thread gets no [BOARD]" not in flat, where
        assert "standalone channel session with no slot gets no [BOARD] line" in flat, where
