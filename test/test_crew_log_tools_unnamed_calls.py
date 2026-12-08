"""A tool call the harness named no tool for is not one tool called "".

``tool/called.name`` is the TRUSTED tool name and may be empty (entry_types_exchange:
"Trusted tool name; may be empty."). It is empty on every claude-agent-acp, OpenCode,
Copilot, DeepSeek, MiMo Code, pi and Strands built-in call: their ``tool_call`` frames
carry a display title and no identity channel (``classify_tool_call``), as the recorded
frames under ``test/fixtures/acp_frames/<harness>/*.expected.json`` show.

An empty name identifies nothing, the same way an empty ``call_id`` does. Keyed, it turns
every unnamed call of the session into ONE ``by_name`` row called "", which the crew-log
panel draws as a blank-named tool, and which the root card's ``_tool_record`` hands the
card model as ``tools_called == [""]`` with ``tools_whole`` True -- telling it the list of
tools called is complete when not one real tool name is in it.

The test drives the real emitter (a claude-shaped turn: three built-in calls with no
trusted name, one named call), folds ``tools`` over the log it wrote, and passes the
render to the root card's ``_tool_record``. It counts rows and flags; nothing is timed.
"""

from __future__ import annotations

from crew_log_drain import assert_drained
from crew_log_emit_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    SESSION,
    _isolated_home,
    _open_session,
)

from kiro_crew.crew_log import emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.dashboard import card_lifecycle


def _claude_turn() -> None:
    """One turn as the chat path records it on claude-agent-acp.

    ``_on_tool_call`` passes ``name=event.tool_name or ""``; a claude built-in frame
    (Terminal, Edit, Read) carries no ``tool_name``. One named call stands beside
    them, so the test also shows a real name keeps its row.
    """
    _open_session()
    emit.on_turn_started(SESSION, 1, "user")
    for index in range(3):
        call_id = f"toolu_{index}"
        emit.on_tool_called(SESSION, 1, name="", kind="execute", call_id=call_id, args="{}")
        emit.on_tool_completed(SESSION, 1, status="completed", call_id=call_id, result="ok")
    emit.on_tool_called(
        SESSION, 1, name="search_docs", server="docs-mcp", kind="other", call_id="toolu_9"
    )
    emit.on_tool_completed(SESSION, 1, status="completed", call_id="toolu_9", result="ok")
    emit.on_turn_completed(SESSION, 1, stop_reason="end_turn")
    assert_drained()


def _tools_value() -> dict:
    return crew_log.fold_session(SESSION, ("tools",)).projection("tools").value


def test_unnamed_calls_get_no_blank_named_row():
    _claude_turn()
    value = _tools_value()
    # The totals stay exact: four calls, four completions.
    assert (value["calls"], value["completed"], value["open"]) == (4, 4, 0)
    # Only a real name is a row; "" is not a tool.
    assert sorted(value["by_name"]) == ["search_docs"]


def test_unnamed_calls_are_reported_as_detail_left_out():
    _claude_turn()
    value = _tools_value()
    # The unnamed calls are detail the per-name table does not hold, and how many
    # distinct tools they were cannot be known, so the count is a floor.
    assert value["names_omitted"] == 1
    assert value["names_omitted_saturated"] is True


def test_the_root_card_is_not_told_its_tool_list_is_whole():
    _claude_turn()
    value = {**_tools_value(), "units_whole": True}
    record = card_lifecycle._tool_record(value)
    assert record["tools_called"] == ["search_docs"]
    # Three calls ran under no name, so "never called" claims must stay closed.
    assert record["tools_omitted"] >= 1
    assert record["tools_whole"] is False


def test_named_calls_alone_are_unchanged():
    _open_session()
    emit.on_turn_started(SESSION, 1, "user")
    emit.on_tool_called(SESSION, 1, name="fs_read", call_id="c1", args="{}")
    emit.on_tool_completed(SESSION, 1, status="completed", call_id="c1")
    emit.on_turn_completed(SESSION, 1, stop_reason="end_turn")
    assert_drained()
    value = _tools_value()
    assert sorted(value["by_name"]) == ["fs_read"]
    assert (value["names_omitted"], value["names_omitted_saturated"]) == (0, False)
    record = card_lifecycle._tool_record({**value, "units_whole": True})
    assert record == {"tools_called": ["fs_read"], "tools_omitted": 0, "tools_whole": True}
