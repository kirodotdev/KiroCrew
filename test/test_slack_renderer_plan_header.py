"""SlackRenderer: a message whose plan has a tool call that did not succeed is
headed with how many of its calls did.

The recording client and scripted provider are ``test_slack_renderer.py``'s.
"""

from __future__ import annotations

import asyncio

from test_slack_renderer import _Provider, _RecSlack

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
)
from kiro_crew.messaging import TurnDriver
from kiro_crew.slack.renderer import SlackRenderer


def _call(tool_call_id, status=None, title="grep"):
    events = [AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=tool_call_id, title=title)]
    if status:
        events.append(
            AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id=tool_call_id, tool_status=status)
        )
    return events


class TestPlanHeaderCount:
    """A message whose plan has a call that did not succeed is headed, just
    before its stream stops, with how many of that message's calls did."""

    def _run(self, *events):
        rec = _RecSlack()
        renderer = SlackRenderer(rec, "C1", "t1", reactions_enabled=False)
        done = [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="done"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]
        provider = _Provider([e for group in events for e in group] + done)
        asyncio.run(TurnDriver(provider, renderer, approval_mode="auto").run("hi"))
        methods = [m for m, _ in rec.calls]
        titles = [kw["title"] for m, kw in rec.calls if m == "set_plan_title"]
        return rec, methods, titles

    def test_a_failed_call_heads_the_plan_with_the_count_before_the_stop(self):
        rec, methods, titles = self._run(
            _call("a", "completed"), _call("b", "failed"), _call("c", "completed")
        )
        assert titles == ["2 of 3 tool calls succeeded"]
        assert methods.index("set_plan_title") < methods.index("stop_stream")
        cards = [kw["status"] for m, kw in rec.calls if m == "append_task"]
        assert set(cards) == {"in_progress", "complete"}

    def test_a_plan_whose_calls_all_succeeded_keeps_its_header(self):
        _, _, titles = self._run(_call("a", "completed"), _call("b"))
        assert titles == []

    def test_a_refused_call_did_not_succeed(self):
        _, _, titles = self._run(_call("a", "refused"))
        assert titles == ["0 of 1 tool call succeeded"]

    def test_each_message_counts_only_its_own_calls(self):
        # The wait ends the first message; the call after it is on the second.
        _, methods, titles = self._run(
            _call("a", "failed"), _call("w", title="wait"), _call("c", "completed")
        )
        assert titles == ["1 of 2 tool calls succeeded"]
        assert methods.index("set_plan_title") < methods.index("stop_stream")
        assert methods.count("start_stream") == 2

    def test_a_late_failure_counts_against_its_closed_card(self):
        _, _, titles = self._run(
            _call("a"),
            _call("b"),
            [AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="a", tool_status="failed")],
        )
        assert titles == ["1 of 2 tool calls succeeded"]

    def test_a_failure_after_a_wait_stopped_its_stream_is_not_counted_later(self):
        # The wait's card closes when the wait starts; its failure lands with no
        # stream to draw on, so the next message must not count it.
        _, _, titles = self._run(
            _call("w", "failed", title="wait"),
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="back")],
            _call("c", "failed"),
        )
        assert titles == ["0 of 1 tool call succeeded"]
