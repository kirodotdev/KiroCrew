"""A turn kiro-cli stopped at its per-turn request cap says so.

kiro-cli ends a turn that made too many model requests with the stop reason
``max_turn_requests``. The classifier did not know it, so the dashboard posted
nothing and the chat went quiet with no reply, no error and no way on. The turn
now ends with one card naming the step limit, with the continue remedy, on the
dashboard and on a channel thread alike.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from test_slack_renderer import _Provider, _RecSlack

from kiro_crew.acp.types import EVENT_COMPLETE as ACP_EVENT_COMPLETE
from kiro_crew.acp.types import EVENT_TEXT_CHUNK as ACP_EVENT_TEXT_CHUNK
from kiro_crew.acp.types import EVENT_TOOL_CALL as ACP_EVENT_TOOL_CALL
from kiro_crew.acp.types import (
    STOP_CLASS_FAILED,
    STOP_REASON_END_TURN,
    AcpEvent,
    classify_stop_reason,
)
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.messaging import TurnDriver, empty_turn_copy
from kiro_crew.slack.renderer import SlackRenderer

_STEP_LIMIT = "max_turn_requests"
# Read by name so the file collects, and each case fails on its own assertion,
# before the notice exists.
STEP_LIMIT_TURN_NOTICE = getattr(empty_turn_copy, "STEP_LIMIT_TURN_NOTICE", "<missing notice>")
_STEP_LIMIT_TOKEN = getattr(gn, "GATEWAY_NOTICE_TURN_STEP_LIMIT", "<missing token>")


@pytest.mark.parametrize("reason", [_STEP_LIMIT, "max_tokens"])
def test_the_classifier_knows_the_limit_stops(reason: str) -> None:
    cls = classify_stop_reason(reason)
    # A cut turn is not a success, and resending it would re-run its steps.
    assert cls.name == STOP_CLASS_FAILED
    assert cls.known is True
    assert cls.retryable is False
    assert cls.recoverable is False


class TestDashboardTurn:
    def _state_and_slot(self, tmp_path):
        from kiro_crew.dashboard.chat_runner import _run_chat

        state = _make_state(tmp_path)
        state.sessions.get_or_create = AsyncMock(return_value=(MagicMock(), False, False))
        state.sessions.release = MagicMock()
        state.sessions.reset = AsyncMock()
        state.sessions.set_approval_policy = MagicMock()
        state.sessions.check_context_usage = MagicMock()
        state.sessions.record_success = MagicMock()
        state.sessions.get_slack_link = MagicMock(return_value=(None, None))
        state.broadcast_ws = MagicMock()
        state.push_slots_update = MagicMock()
        state.is_yolo_active = MagicMock(return_value=False)
        state._background_tasks = set()
        slot = state.get_or_create_slot("step-limit-slot")
        slot.append("user", "poll the build", "msg msg-u")
        client = state.sessions.get_or_create.return_value[0]
        client.is_kiro_backend = True
        client.context_usage_pct = MagicMock(return_value=50.0)
        client.shutdown = AsyncMock()
        return state, slot, client, _run_chat

    async def _run(self, tmp_path: Path, *, text: str, stop_reason: str):
        from kiro_crew.providers.base import (
            EVENT_COMPLETE,
            EVENT_TEXT_CHUNK,
            EVENT_TOOL_CALL,
            EVENT_TOOL_RESULT,
            LLMEvent,
        )

        state, slot, client, _run_chat = self._state_and_slot(tmp_path)

        async def _stream(_msg):
            if text:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
            yield LLMEvent(
                kind=EVENT_TOOL_CALL,
                title="wait",
                tool_kind="other",
                tool_input="{}",
                tool_call_id="tc-1",
                tool_name="wait",
                mcp_server_name="kirocrew-core",
                tool_identity_trusted=True,
            )
            yield LLMEvent(
                kind=EVENT_TOOL_RESULT, tool_call_id="tc-1", tool_output="ok", tool_final=True
            )
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason)

        client.stream = _stream
        client.stream_command = _stream
        with patch(
            "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
            new=AsyncMock(return_value=False),
        ):
            await _run_chat(state, slot, "poll the build", _directive_user_origin=True)
            tasks = list(state._background_tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        return slot

    @staticmethod
    def _step_limit_rows(slot) -> list[dict]:
        return [
            m
            for m in slot.messages
            if (m.get("meta") or {}).get(gn.GATEWAY_NOTICE_META_KEY) == _STEP_LIMIT_TOKEN
        ]

    @pytest.mark.asyncio
    async def test_a_turn_cut_at_the_cap_after_text_gets_the_card(self, tmp_path: Path) -> None:
        slot = await self._run(tmp_path, text="Still waiting on CI.", stop_reason=_STEP_LIMIT)
        rows = self._step_limit_rows(slot)
        assert len(rows) == 1, slot.messages
        assert rows[0]["role"] == "error"
        assert rows[0]["content"] == STEP_LIMIT_TURN_NOTICE
        # The card follows what the turn wrote, and nothing re-runs on its own.
        reply_rows = [i for i, m in enumerate(slot.messages) if m.get("role") == "assistant"]
        assert reply_rows and slot.messages.index(rows[0]) > max(reply_rows), slot.messages
        assert not slot._queue

    @pytest.mark.asyncio
    async def test_a_textless_turn_cut_at_the_cap_gets_only_the_card(self, tmp_path: Path) -> None:
        slot = await self._run(tmp_path, text="", stop_reason=_STEP_LIMIT)
        assert len(self._step_limit_rows(slot)) == 1, slot.messages
        # The empty-turn ladder does not also answer it: no second card and no
        # automatic continue that would spend another full cap of requests.
        assert not [m for m in slot.messages if m.get("role") == "notice"], slot.messages
        assert not slot._queue

    @pytest.mark.asyncio
    async def test_a_finished_turn_gets_no_card(self, tmp_path: Path) -> None:
        slot = await self._run(tmp_path, text="CI is green.", stop_reason=STOP_REASON_END_TURN)
        assert not self._step_limit_rows(slot)


def _channel_turn(events) -> tuple[str, str, TurnDriver]:
    rec = _RecSlack()
    renderer = SlackRenderer(rec, "C1", "t1", reactions_enabled=False)
    driver = TurnDriver(_Provider(events), renderer, approval_mode="auto")
    returned = asyncio.run(driver.run("x"))
    streamed = "".join(kw["text"] for m, kw in rec.calls if m == "append_stream")
    return streamed, returned, driver


def _channel_reply(events) -> str:
    return _channel_turn(events)[0]


def test_a_textless_channel_turn_records_the_notice_in_its_returned_text() -> None:
    # The dispatcher writes the transcript row and judges delivery from what the
    # driver returns, so a textless cut turn must not return nothing.
    streamed, returned, driver = _channel_turn(
        [
            AcpEvent(kind=ACP_EVENT_TOOL_CALL, tool_call_id="a", title="wait"),
            AcpEvent(kind=ACP_EVENT_COMPLETE, stop_reason=_STEP_LIMIT),
        ]
    )
    assert returned == STEP_LIMIT_TURN_NOTICE, returned
    # Delivered once: as the reply text, not again as a DONE verdict.
    assert streamed == STEP_LIMIT_TURN_NOTICE and driver.empty_turn_notice == ""


def test_a_channel_turn_cut_at_the_cap_ends_with_the_notice() -> None:
    reply = _channel_reply(
        [
            AcpEvent(kind=ACP_EVENT_TOOL_CALL, tool_call_id="a", title="wait"),
            AcpEvent(kind=ACP_EVENT_TEXT_CHUNK, text="Still waiting on CI."),
            AcpEvent(kind=ACP_EVENT_COMPLETE, stop_reason=_STEP_LIMIT),
        ]
    )
    assert reply == f"Still waiting on CI.\n\n{STEP_LIMIT_TURN_NOTICE}", reply


def test_a_textless_channel_turn_cut_at_the_cap_gets_the_notice_alone() -> None:
    reply = _channel_reply(
        [
            AcpEvent(kind=ACP_EVENT_TOOL_CALL, tool_call_id="a", title="wait"),
            AcpEvent(kind=ACP_EVENT_COMPLETE, stop_reason=_STEP_LIMIT),
        ]
    )
    assert reply == STEP_LIMIT_TURN_NOTICE, reply
