"""Tests for _handle_session_end in slack/interactions_sessions.py."""

from __future__ import annotations

import asyncio
import logging
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_unused_start_is_not_resumed import _manager_with, _stored_sid

from kiro_crew.session import FirstTurnState
from kiro_crew.slack.interactions import _handle_session_end, _handle_session_resume


def _make_orch(*, find_key: str | None = None, remove_side_effect=None):
    orch = MagicMock()
    orch.sessions.find_key_by_sid.return_value = find_key
    orch.sessions.remove = AsyncMock(side_effect=remove_side_effect)
    orch.slack = None  # skip Slack post
    return orch


@pytest.mark.asyncio
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_session_end_remove_exception_swallowed(_mock_owner):
    """If remove() raises, the handler doesn't propagate."""
    orch = _make_orch(find_key="dashboard:chat-1-100", remove_side_effect=RuntimeError("gone"))
    with patch("kiro_crew.slack.interactions._orch", orch):
        await _handle_session_end(
            payload={},
            action={"value": "abc-123-sid"},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    orch.sessions.remove.assert_awaited_once()
    assert _dismissed_key(orch) == "dashboard:chat-1-100", "the dismissal still lands"


# The dismissal record: the half that makes End take the row off the list


def _dismissal(orch) -> dict:
    """The metadata fields the handler stamped, from the recorded call."""
    orch.conv_log.update_metadata_if.assert_called_once()
    return orch.conv_log.update_metadata_if.call_args[0][1]


def _dismissed_key(orch) -> str:
    return orch.conv_log.update_metadata_if.call_args[0][0]


def _dismissal_guard(orch):
    return orch.conv_log.update_metadata_if.call_args[0][2]


@pytest.mark.asyncio
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_end_records_dismissal_for_an_idle_row(_mock_owner):
    """The case the reporter hits: End on a row with no live session.

    Nothing is running for the key, so there is nothing to remove — and before
    this record existed the handler did nothing whatsoever, which is why the row
    came straight back on the next ``sessions`` call.
    """
    orch = _make_orch(find_key=None)
    orch.sessions.has_session.return_value = False
    with patch("kiro_crew.slack.interactions._orch", orch):
        await _handle_session_end(
            payload={},
            action={"value": "slack:C1.170000"},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    orch.sessions.remove.assert_not_awaited()
    assert _dismissed_key(orch) == "slack:C1.170000"
    assert _dismissal(orch)["closed"] is True


@pytest.mark.asyncio
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_end_records_dismissal_for_a_live_row_too(_mock_owner):
    """End calls the soft ``remove()``, never ``destroy()``, then records the dismissal."""
    orch = _make_orch(find_key="dashboard:chat-1-100")
    with patch("kiro_crew.slack.interactions._orch", orch):
        await _handle_session_end(
            payload={},
            action={"value": "abc-123-sid"},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    orch.sessions.remove.assert_awaited_once_with("dashboard:chat-1-100", forget_unused_start=True)
    orch.sessions.destroy.assert_not_called()
    # The resolved session key, never the sid the button carried.
    assert _dismissed_key(orch) == "dashboard:chat-1-100"
    assert _dismissal(orch)["closed"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_turn", "sid_after"),
    [(FirstTurnState.FRESH, None), (FirstTurnState.RESUMED, "sid-of-the-start")],
    ids=["an-unused-start", "a-resumed-conversation"],
)
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_end_forgets_only_an_unused_start(_mock_owner, first_turn, sid_after):
    manager = _manager_with(first_turn, "dashboard:chat-1-100")
    orch = _make_orch(find_key="dashboard:chat-1-100")
    orch.sessions.remove = manager.remove
    with patch("kiro_crew.slack.interactions._orch", orch):
        await _handle_session_end(
            payload={},
            action={"value": "abc-123-sid"},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    assert "dashboard:chat-1-100" not in manager._sessions
    assert _stored_sid(manager, "dashboard:chat-1-100") == sid_after


@pytest.mark.asyncio
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_closed_at_is_stamped_after_the_teardown(_mock_owner):
    """Consolidation and skill extraction write the file on the way out.

    Stamped before the teardown, those writes would land after ``closed_at``
    and any reader comparing the two would read them as the user coming back.
    """
    torn_down_at: list[float] = []

    async def _slow_remove(_key, **_kw):
        await asyncio.sleep(0.05)
        torn_down_at.append(time.time())

    orch = _make_orch(find_key="slack:C1.170000", remove_side_effect=_slow_remove)
    with patch("kiro_crew.slack.interactions._orch", orch):
        await _handle_session_end(
            payload={},
            action={"value": "sid"},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    assert torn_down_at, "remove did not run"
    assert _dismissal(orch)["closed_at"] >= torn_down_at[0]


@pytest.mark.asyncio
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_dismissal_is_guarded_on_the_transcript_existing(_mock_owner):
    """A click must never invent a session.

    The metadata writer creates the file when it is missing, so an unresolvable
    or stale button value would leave a brand-new empty transcript behind — and
    that transcript would then show up in the very list this is meant to trim.
    """
    orch = _make_orch(find_key=None)
    orch.sessions.has_session.return_value = False
    with patch("kiro_crew.slack.interactions._orch", orch):
        await _handle_session_end(
            payload={},
            action={"value": "slack:C1.170000"},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    guard = _dismissal_guard(orch)
    assert guard({}) is False  # no readable metadata line -> no write
    assert guard({"_type": "metadata", "title": "real"}) is True


@pytest.mark.asyncio
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_end_survives_a_failed_dismissal_write(_mock_owner, caplog):
    orch = _make_orch(find_key="slack:C1.170000")
    orch.conv_log.update_metadata_if.side_effect = OSError("disk gone")
    with patch("kiro_crew.slack.interactions._orch", orch), caplog.at_level(logging.WARNING):
        await _handle_session_end(
            payload={},
            action={"value": "sid"},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    orch.sessions.remove.assert_awaited_once()
    assert "session end: dismissal not recorded for slack:C1.170000" in caplog.messages


@pytest.mark.asyncio
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_end_without_a_conversation_log_is_a_no_op(_mock_owner, caplog):
    orch = _make_orch(find_key="slack:C1.170000")
    orch.conv_log = None
    with patch("kiro_crew.slack.interactions._orch", orch), caplog.at_level(logging.WARNING):
        await _handle_session_end(
            payload={},
            action={"value": "sid"},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    orch.sessions.remove.assert_awaited_once()
    own = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.slack.interactions"]
    assert not any("dismiss" in m for m in own)


@pytest.mark.asyncio
@patch("kiro_crew.slack.interactions.is_owner", return_value=True)
async def test_resume_retracts_the_dismissal(_mock_owner, tmp_path):
    """Otherwise the row would drop out again as soon as the process exits."""
    from kiro_crew.history import ConversationLog

    orch = _make_orch()
    orch.conv_log = ConversationLog(base_dir=tmp_path)
    await asyncio.to_thread(
        orch.conv_log.update_metadata,
        "slack:C1.170000",
        {"title": "back", "closed": True, "closed_at": 100.0},
    )
    assert orch.conv_log.get_metadata("slack:C1.170000")["closed"] is True
    orch.sessions.get_slack_link.return_value = ("", "")
    orch.slack = MagicMock()
    orch.slack.post_blocks = AsyncMock()
    orch.slack.post_message = AsyncMock()
    orch.slack.open_dm = AsyncMock(return_value="D1")
    with patch("kiro_crew.slack.interactions._orch", orch):
        await _handle_session_resume(
            payload={},
            action={"value": '{"key": "slack:C1.170000", "title": "back"}'},
            channel="C1",
            msg_ts="1234",
            user_id="U_OWNER",
        )
    meta = orch.conv_log.get_metadata("slack:C1.170000")
    assert "closed" not in meta
    assert "closed_at" not in meta
    assert meta["title"] == "back"
