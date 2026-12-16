"""A Slack transport turn cut at its time limit records the sentence the thread showed.

``TurnDriver`` posts ``UNFINISHED_TURN_NOTICE`` as the last text of a turn the
session handle ended unfinished (a stop reason in ``UNFINISHED_STOP_REASONS``)
but leaves it out of the text ``run`` returns. The Slack transport path
(``slack/transport_dispatch.py``) writes the reply to the conversation log
itself, so that reply has to add the sentence, or the dashboard and the saved
history show a cut-off answer as the whole reply, and a textless cut-off turn
as a question nobody answered.

Each case drives the real ``handle_message_transport`` with the real
``TurnDriver`` against the recording Slack client and a real ``ConversationLog``
in a temp folder, and reads the rows the transcript holds.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from slack_transport_dispatch_helpers import (
    _MSG_TS,
    RecordingSlackClient,
    ScriptedProvider,
    _CapturingSessions,
    make_event,
)

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN
from kiro_crew.history import ConversationLog
from kiro_crew.messaging.driver import UNFINISHED_STOP_REASONS
from kiro_crew.messaging.empty_turn_copy import UNFINISHED_TURN_NOTICE
from kiro_crew.slack import transport_dispatch

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_UNFINISHED = sorted(UNFINISHED_STOP_REASONS)
assert _UNFINISHED, "the driver names no unfinished stop reason"


class _ReceiptFails(ConversationLog):
    """Refuses the first append, the user row's receipt write, so the turn's end
    takes the combined fallback write instead of the reply-only append."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.refused = False

    def append(self, *args: Any, **kwargs: Any) -> Any:
        if not self.refused:
            self.refused = True
            raise OSError("receipt write refused")
        return super().append(*args, **kwargs)


def _rows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    partial: str,
    stop_reason: str,
    *,
    receipt_fails: bool = False,
) -> tuple[list[dict], RecordingSlackClient]:
    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "kirocrew")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    slack = RecordingSlackClient()
    script = [make_event(EVENT_TEXT_CHUNK, text=partial)] if partial else []
    script.append(make_event(EVENT_COMPLETE, stop_reason=stop_reason))
    log = (_ReceiptFails if receipt_fails else ConversationLog)(base_dir=tmp_path)

    asyncio.run(
        transport_dispatch.handle_message_transport(
            slack=slack,
            sessions=_CapturingSessions(ScriptedProvider(script)),
            channel="C1",
            text="hello",
            thread_ts=None,
            msg_ts=_MSG_TS,
            user_id="U_OWNER",
            context_builder=None,
            conversation_log=log,
            agent_override=None,
        )
    )

    (listed,) = log.list_sessions()
    return log.read_messages(listed["key"]), slack


def _shown(slack: RecordingSlackClient) -> str:
    return "\n".join(str(v) for (_m, kw) in slack.transcript for v in kw.values())


@pytest.mark.parametrize(
    ("partial", "recorded"),
    [
        pytest.param(
            "half an answer", "half an answer\n\n" + UNFINISHED_TURN_NOTICE, id="after-text"
        ),
        pytest.param("", UNFINISHED_TURN_NOTICE, id="textless"),
    ],
)
@pytest.mark.parametrize("receipt_fails", [False, True], ids=["receipt", "fallback"])
@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_a_cut_off_turn_is_recorded_with_its_time_limit_sentence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stop_reason: str,
    receipt_fails: bool,
    partial: str,
    recorded: str,
) -> None:
    rows, slack = _rows(monkeypatch, tmp_path, partial, stop_reason, receipt_fails=receipt_fails)

    assert "did not finish its answer" in _shown(slack)
    assert [r["role"] for r in rows] == ["user", "assistant"], rows
    assert rows[-1]["content"] == recorded


def test_a_finished_turn_records_its_reply_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows, _slack = _rows(monkeypatch, tmp_path, "the answer", STOP_REASON_END_TURN)

    assert [r["role"] for r in rows] == ["user", "assistant"], rows
    assert rows[-1]["content"] == "the answer"
