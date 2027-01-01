"""A pull request watch's wake on the Event service runs in the chat's mode only through
one narrow check (``wake_rights.runs_as_watch_wake``), and only for a row armed under
``channel_servers.watches_on_events`` by a turn that followed the chat's mode.

Every other event keeps today's answer: another MCP event, a watch notice and an opt-in
``deliver: "events"`` row stay untrusted, as a changed id, payload, server, data key or
signature does. ``wake_rights.runs_in_chat_mode`` is not loosened.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.channel_host import wake_batch, wake_rights
from kiro_crew.dashboard import mcp_event_sink as sink
from kiro_crew.events import mcp_watch_rows

INBOX = "chat-1-abc"
ROW = "evs_abc123"
OCC = "g1_1_2"


@pytest.fixture(autouse=True)
def _key(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32 + label)


class _Source:
    """The bound source: the one wake in flight, and whether its row may follow."""

    def __init__(self, *, in_flight: str = OCC, chat_mode: bool = True) -> None:
        self.in_flight, self.chat_mode = in_flight, chat_mode

    def wake_in_chat_mode(self, row_id: str, occurrence: str, inbox: str) -> bool:
        return self.chat_mode and (row_id, occurrence, inbox) == (ROW, self.in_flight, INBOX)


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> _Source:
    from kiro_crew.dashboard import mcp_watch_turns

    source = _Source()
    monkeypatch.setattr(mcp_watch_turns, "_SOURCE", [source])
    return source


def _row(*, under_switch: bool = True, chat_mode: bool = True, server: str = "kirocrew-watch"):
    state: dict[str, Any] = {"slot": INBOX}
    if under_switch:
        state.update(under_switch=True, chat_mode=chat_mode)
    return {
        "id": ROW,
        "to": INBOX,
        "source": {"kind": "watch", "server": server, "event": "pull_request.changed"},
        "state": state,
    }


def _wake(row: dict[str, Any], **payload: Any) -> dict[str, Any]:
    body = {"server": row["source"]["server"], "event": "pull_request.changed", "watch": ROW}
    return sink.signed_event(row, OCC, "[Monitor wake] checks red", {**body, **payload}, 1.0)


def test_a_switch_watch_wake_runs_in_the_chats_mode(bound: _Source) -> None:
    event = _wake(_row())
    assert wake_rights.event_follows(INBOX, event) is True
    assert wake_rights.runs_in_chat_mode(INBOX, event) is False, "not loosened"
    assert wake_rights.runs_as_watch_wake(INBOX, event) is True
    assert wake_batch.chat_mode(INBOX, event) is True


def test_an_opt_in_events_row_and_a_turn_that_did_not_follow_stay_untrusted(
    bound: _Source,
) -> None:
    for row in (_row(under_switch=False), _row(chat_mode=False)):
        event = _wake(row)
        assert wake_rights.event_follows(INBOX, event) is False, "signed no"
        assert wake_batch.chat_mode(INBOX, event) is False


def test_another_server_is_signed_no(bound: _Source) -> None:
    event = _wake(_row(server="someone-elses"))
    assert wake_rights.event_follows(INBOX, event) is False
    assert wake_batch.chat_mode(INBOX, event) is False


def test_a_watch_notice_and_another_mcp_event_stay_untrusted(bound: _Source) -> None:
    row = _row()
    notice = sink.signed_event(
        row,
        "gone_1",
        "The watch stopped.",
        {"server": "kirocrew-watch", "event": "x", "notice": "gone"},
        1.0,
    )
    other = sink.signed_event(
        row, "e1", "an event", {"server": "kirocrew-watch", "event": "x", "eventId": "e1"}, 1.0
    )
    for event in (notice, other):
        assert wake_rights.event_follows(INBOX, event) is False
        assert wake_batch.chat_mode(INBOX, event) is False


@pytest.mark.parametrize(
    "change",
    ["payload-row", "extra-payload-key", "extra-data-key", "source", "signature", "id"],
)
def test_a_changed_wake_is_untrusted(bound: _Source, change: str) -> None:
    event = _wake(_row())
    data = event["data"]
    if change == "payload-row":
        data["payload"] = {**data["payload"], "watch": "evs_other"}
    elif change == "extra-payload-key":
        data["payload"] = {**data["payload"], "eventId": "x"}
    elif change == "extra-data-key":
        data["held"] = "ref-1"  # A held-text reference: the turn would read more.
    elif change == "source":
        data["source"] = "mcp:someone-elses"
    elif change == "signature":
        data["mac"] = "0" * 64
    else:
        event["id"] = f"evt_{ROW}_other"
    assert wake_rights.runs_as_watch_wake(INBOX, event) is False


def test_a_wake_not_in_flight_or_for_another_chat_is_untrusted(bound: _Source) -> None:
    event = _wake(_row())
    bound.in_flight = "a newer one"
    assert wake_rights.runs_as_watch_wake(INBOX, event) is False
    bound.in_flight = OCC
    assert wake_rights.runs_as_watch_wake("chat-2-xyz", event) is False


def test_no_bound_source_is_untrusted(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard import mcp_watch_turns

    monkeypatch.setattr(mcp_watch_turns, "_SOURCE", [])
    assert wake_rights.runs_as_watch_wake(INBOX, _wake(_row())) is False


def test_the_turn_reads_only_the_signed_text(bound: _Source) -> None:
    """The line the model reads is the signed text alone: no payload part reaches it."""
    from kiro_crew.channel_host.wake_receiver import wake_line
    from kiro_crew.portable_events.worker import Message

    event = _wake(_row())
    message = Message(delivery_id="d1", sender="kiro", event=event)
    line = wake_line(message, crew=True, now=2.0)
    assert "[Monitor wake] checks red" in line
    assert ROW not in line and "kirocrew-watch" not in line


def test_the_source_keeps_only_switch_rows_armed_by_a_following_turn() -> None:
    """``WatchRows._note_flight`` keeps a row as a chat-mode one only while it is one."""
    assert mcp_watch_rows.chat_mode_row(_row(), _row()["state"]) is True
    assert mcp_watch_rows.chat_mode_row(_row(), {"under_switch": True}) is False
    assert mcp_watch_rows.chat_mode_row(_row(server="x"), _row()["state"]) is False
    from kiro_crew.dashboard import watches_on_events

    assert (watches_on_events.UNDER_SWITCH, watches_on_events.CHAT_MODE) == (
        "under_switch",
        "chat_mode",
    ), "the events layer spells the same keys"


def test_with_no_readable_key_a_watch_wake_is_never_in_the_chats_mode(
    bound: _Source, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No signing key: the wake is signed no (or not at all), so it runs untrusted, by this
    check alone, whatever a later fix for sending it does."""
    from kiro_crew.portable_events.api import Fault

    monkeypatch.setattr(wake_rights, "_key", lambda label: None)
    try:
        event = _wake(_row())
    except Fault as held:
        # Or the signer holds it until the key reads: nothing is built to run.
        assert held.code == "unavailable"
        return
    assert event["data"]["follows"] is False and "mac" not in event["data"]
    assert wake_rights.event_follows(INBOX, event) is None
    assert wake_rights.runs_as_watch_wake(INBOX, event) is False
    assert wake_batch.chat_mode(INBOX, event) is False
