"""A step's note from a channel-started run that wakes no turn marks the chat.

Kiro Agent delivers a step's note to its run's parent, and the router writes it as
a row in the chat. A note that wakes the chat gets an observe turn, which carries
the run's origin and marks the chat as one other work reached (``_others_wrote``).
A note that does not wake it reaches the chat as that row alone, so the note path
marks the chat itself when channel content started the run, as the run's end does
(``handlers/kas_workflows._mark_running_turn``): ``_others_wrote`` for its deny
rules and ``_wake_foreign_wrote`` for its background job wakes. Both marks count
under the Shared Crew preview alone. A run a dashboard turn started leaves the chat
as it was.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session

from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire

PARENT = "acp-parent"
SLOT = "chat-1"


def _chat(*, starter: bool):
    """A router whose dashboard hooks write into one open chat, *starter* an observe starter."""
    slot = SimpleNamespace(key=SLOT, _others_wrote=False, _wake_foreign_wrote=False, messages=[])
    state = SimpleNamespace(
        get_slot=lambda key: slot if key == SLOT else None,
        notify=lambda *_a, **_kw: None,
        _notification_log=[],
    )
    router = make_router(audit=lambda **_kw: None)
    router.set_dashboard_hooks(router_mod.dashboard_hooks(state))
    name_chat_session(router, SLOT, PARENT)
    if starter:
        router.set_turn_starter(lambda _key, _message: True)
    return router, slot


def _run_started(router, *, from_channel: bool) -> FakeRuntime:
    """Run ``w1`` starts while the chat's turn runs, channel content in it or not."""
    rt = FakeRuntime()
    router.note_chat_session(
        SLOT,
        None,
        lambda _: ("normal", "normal"),
        identity=lambda: ("", "", f"dashboard:{SLOT}"),
        turn_channel=lambda: from_channel,
    )
    router.sink_for(rt).on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w1", "workflowName": "deploy", "parentSessionId": PARENT},
    )
    return rt


def _note(router, rt: FakeRuntime, severity: str) -> None:
    router.sink_for(rt).on_watched_notification(
        wire.NOTIFY_SESSION_NOTIFY,
        {"workflowId": "w1", "sessionId": PARENT, "severity": severity, "message": "step done"},
    )


@pytest.fixture(autouse=True)
def _rows():
    with patch("kiro_crew.dashboard.state.append_and_surface") as append:
        yield append


@pytest.mark.parametrize(("severity", "starter"), [("success", True), ("warning", False)])
def test_a_quiet_note_of_a_channel_run_marks_the_chat(severity, starter, _rows):
    # Given: a run channel content started, and a note that wakes no turn
    router, slot = _chat(starter=starter)
    rt = _run_started(router, from_channel=True)

    # When: the step's note reaches the chat
    _note(router, rt, severity)

    # Then: its row is written and the chat is marked as reached by other work
    assert _rows.call_count == 1
    assert slot._others_wrote is True
    assert slot._wake_foreign_wrote is True


def test_a_quiet_note_of_a_dashboard_run_leaves_the_chat_as_it_was(_rows):
    # Given: a run the dashboard's own turn started
    router, slot = _chat(starter=True)
    rt = _run_started(router, from_channel=False)

    # When: its step's quiet note reaches the chat
    _note(router, rt, "success")

    # Then: the row is written and the chat is not marked
    assert _rows.call_count == 1
    assert slot._others_wrote is False
    assert slot._wake_foreign_wrote is False


@pytest.mark.asyncio
async def test_a_waking_note_leaves_the_mark_to_its_observe_turn(_rows):
    # Given: a run channel content started, and an observe starter that takes the note
    router, slot = _chat(starter=True)
    rt = _run_started(router, from_channel=True)

    # When: a waking note reaches the chat
    _note(router, rt, "warning")

    # Then: the observe turn it queued carries the origin; the note path marks nothing
    assert slot._others_wrote is False
    assert slot._wake_foreign_wrote is False


@pytest.mark.parametrize("shared_crew", [True, False])
def test_a_quiet_channel_run_note_keeps_the_modes_from_a_job_wake_under_shared_crew(
    monkeypatch, shared_crew
):
    # Given: a channel-started run in a chat whose background job wakes take its mode
    from kiro_crew.dashboard import background_tasks

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: shared_crew)
    router, slot = _chat(starter=False)
    rt = _run_started(router, from_channel=True)
    assert background_tasks.wake_withholds_grants(slot) is False

    # When: a step's note that wakes no turn reaches the chat
    _note(router, rt, "success")

    # Then: its next job wake takes no Trust or YOLO where a teammate can write in the
    # chat (the Shared Crew preview), and takes the chat's as before where none can
    assert background_tasks.wake_withholds_grants(slot) is shared_crew
