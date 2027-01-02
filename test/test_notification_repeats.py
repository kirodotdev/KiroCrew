"""The same note said again, and a kind of note the person muted from one of them.

Pinned here: an app's unread repeat counts on the note already listed and rings once an
hour at most, what is never folded, that nothing is told before it is on disk, and that
``POST /api/notifications/mute`` mutes the kind of the note it names and no question.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from test_notification_inbox_route import (  # noqa: F401
    _caller,
    _q,
    _serve,
    _settle_writes,
    smart,
    state,
)

from kiro_crew.dashboard.state import _load_notifications
from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for
from kiro_crew.dashboard.state_parts.notification_log import sweep_expired_notifications
from kiro_crew.notifications.bus import NotificationPayload

MUTE = "/api/notifications/mute"
#: A passive note's lifetime; the clock in these tests is moved by hand.
_TTL_SECS = 600
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _payload(**fields) -> NotificationPayload:
    given = {
        "source": "files",
        "channel": "files.signin",
        "title": "Files cannot sign in",
        "body": "HTTP 429",
        "priority": "critical",
    }
    return NotificationPayload(**{**given, **fields})


@pytest.fixture(autouse=True)
def _channels(state):  # noqa: F811
    for channel in ("files.signin", "files.report", "calendar.signin"):
        state.notification_bus.register_channel(channel)


@pytest.fixture
def clock(monkeypatch):
    """The note stamps, moved by hand."""
    at = [_START]

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at[0] if tz is None else at[0].astimezone(tz)

    monkeypatch.setattr("kiro_crew.notifications.bus.datetime", _Clock)

    def _move(**delta) -> None:
        at[0] += timedelta(**delta)

    return _move


@pytest.fixture
def push(state):  # noqa: F811
    """Publish as the app route does: the note, once its write is done."""
    state._broadcast = MagicMock()

    async def _push(**fields) -> dict:
        note = state.notification_bus.push(_payload(**fields))
        assert await state.last_notification_persist
        return note

    return _push


def _events(state, name):  # noqa: F811
    return [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == name]


@pytest.mark.asyncio
async def test_an_unread_repeat_counts_on_the_listed_note(state, clock, push):  # noqa: F811
    sent = []
    for _ in range(3):
        sent.append(await push())
        # On disk before the app is told so.
        assert [n.get("repeats") for n in _load_notifications()] == [sent[-1].get("repeats")]
        clock(minutes=1)
    [note] = state._notification_log
    assert (note["repeats"], note["ts"]) == (3, sent[0]["ts"])
    assert note["repeated_at"] > note["ts"]
    assert [bool(n.get("quiet")) for n in sent] == [False, True, True]
    assert {n["ts"] for n in sent} == {note["ts"]}
    assert state._broadcast.call_count == 1
    assert [e["repeats"] for e in _events(state, "notification_repeat")] == [2, 3]


@pytest.mark.asyncio
async def test_repeats_that_come_together_are_all_counted(state, clock, push):  # noqa: F811
    for _ in range(4):
        state.notification_bus.push(_payload())
    await state.last_notification_persist
    assert [n.get("repeats") for n in state._notification_log] == [4]


@pytest.mark.asyncio
async def test_an_hour_later_it_is_heard_again_as_one_note(state, clock, push):  # noqa: F811
    first = await push()
    await push(title="Other news")
    clock(minutes=30)
    await push()
    clock(minutes=31)
    last = await push()
    other, note = state._notification_log
    assert other["title"] == "Other news"
    assert (note["repeats"], note["ts"]) == (3, last["ts"])
    assert not last.get("quiet")
    assert state._broadcast.call_count == 3
    assert _events(state, "notification_dismiss") == [{"ts": first["ts"]}]
    assert [n["ts"] for n in _load_notifications()] == [other["ts"], last["ts"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [1, 61], ids=["counted", "heard again"])
async def test_a_write_that_fails_changes_nothing(
    state, clock, push, monkeypatch, minutes  # noqa: F811
):
    await push()
    before = [dict(n) for n in state._notification_log]
    clock(minutes=minutes)
    monkeypatch.setattr(_notifications_for(state), "_rewrite_all", lambda rows: False)
    state.notification_bus.push(_payload())
    assert await state.last_notification_persist is False
    assert state._notification_log == before
    assert state._broadcast.call_count == 1
    assert not _events(state, "notification_repeat") + _events(state, "notification_dismiss")


@pytest.mark.asyncio
async def test_a_repeat_of_a_note_being_removed_is_a_note_of_its_own(
    state, clock, push  # noqa: F811
):
    first = await push()
    removing = _notifications_for(state).rewrite(state, {first["ts"]: None})
    clock(minutes=1)
    task = asyncio.ensure_future(removing)
    await asyncio.sleep(0)
    again = await push()
    assert await task
    assert [n["ts"] for n in state._notification_log] == [again["ts"]]
    assert "repeats" not in again and state._broadcast.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "again",
    [
        {"body": "HTTP 500"},
        {"source": "calendar", "channel": "calendar.signin"},
        {"priority": "default"},
    ],
    ids=["other words", "other app", "other priority"],
)
async def test_other_news_is_a_note_of_its_own(state, clock, push, again):  # noqa: F811
    await push()
    clock(minutes=1)
    await push(**again)
    assert [n.get("repeats") for n in state._notification_log] == [None, None]


@pytest.mark.asyncio
async def test_the_gateways_own_notes_and_read_ones_are_not_folded(
    state, clock, push  # noqa: F811
):
    for _ in range(2):
        await push(source="system", channel="system.agent")
        clock(minutes=1)
    assert len(state._notification_log) == 2
    await push()
    state._notification_log[-1]["acked"] = True
    clock(minutes=1)
    await push()
    assert len(state._notification_log) == 4


@pytest.mark.asyncio
async def test_a_stored_count_that_is_no_count_reads_as_once(state, clock, push):  # noqa: F811
    await push()
    state._notification_log[0]["repeats"] = "many"
    clock(minutes=1)
    assert (await push())["repeats"] == 2


@pytest.mark.asyncio
async def test_a_stored_note_with_no_time_is_not_counted_on(state, clock, push):  # noqa: F811
    await push()
    del state._notification_log[0]["ts"]
    await push()
    assert [n.get("repeats") for n in state._notification_log] == [None, None]


def test_a_time_an_app_stored_itself_does_not_expire_its_note():
    said = {"priority": "passive", "ttl": _TTL_SECS, "ts": _START.isoformat()}
    log = [{**said, "repeated_at": "2025-12-31T23:00:00+00:00"}]
    assert sweep_expired_notifications(log, now=_START.timestamp() + 60) == 0


@pytest.mark.asyncio
async def test_a_counted_note_expires_from_its_last_repeat(state, clock, push):  # noqa: F811
    for _ in range(2):
        await push(priority="passive", ttl=_TTL_SECS)  # flake-ok: note data on a hand-moved clock
        clock(minutes=9)
    log = [dict(n) for n in state._notification_log]
    start = _START.timestamp()
    assert sweep_expired_notifications(log, now=start + 11 * 60) == 0
    assert sweep_expired_notifications(log, now=start + 20 * 60) == 1


async def _mute(client, body):
    return await client.post(MUTE, params=_q(), json=body)


@pytest.mark.asyncio
async def test_muting_a_note_mutes_its_kind(state, smart, clock):  # noqa: F811
    state.notification_bus.push(_payload())
    clock(minutes=1)
    state.notification_bus.push(_payload(channel="files.report", title="Report ready"))
    first, other = list(state._notification_log)
    async with _serve(state) as client:
        resp = await _mute(client, {"ts": first["ts"]})
        assert resp.status == 200, await resp.text()
        assert await resp.json() == {"ok": True, "channel": "files.signin"}
    assert state.notification_channel_settings.get("files.signin")["muted"] is True
    assert not state.notification_channel_settings.get("files.report").get("muted")
    assert (bool(first.get("acked")), bool(other.get("acked"))) == (True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marks",
    [{"channel": "approval"}, {"approval_id": "a1"}, {"kas_ask": "q1"}, {"offers_choices": True}],
    ids=lambda marks: next(iter(marks)),
)
async def test_a_question_is_never_muted(state, smart, marks):  # noqa: F811
    from kiro_crew.notifications.settings import PROTECTED_CHANNELS

    if "channel" in marks:
        marks = {"channel": sorted(PROTECTED_CHANNELS)[0]}
    state.notification_bus.push(_payload())
    [note] = state._notification_log
    note.update(marks)
    state.notification_channel_settings.update = MagicMock()
    async with _serve(state) as client:
        resp = await _mute(client, {"ts": note["ts"]})
        assert (resp.status, (await resp.json())["code"]) == (400, "not_mutable")
    state.notification_channel_settings.update.assert_not_called()
    assert not note.get("acked")


@pytest.mark.asyncio
async def test_notes_that_could_not_be_marked_read_are_not_reported_done(
    state, smart, monkeypatch  # noqa: F811
):
    state.notification_bus.push(_payload())
    [note] = state._notification_log
    saves = _notifications_for(state)._rewrite_all
    monkeypatch.setattr(_notifications_for(state), "_rewrite_all", lambda rows: False)
    async with _serve(state) as client:
        resp = await _mute(client, {"ts": note["ts"]})
        assert (resp.status, (await resp.json())["code"]) == (500, "persist_failed")
        monkeypatch.setattr(_notifications_for(state), "_rewrite_all", saves)
        assert (await _mute(client, {"ts": note["ts"]})).status == 200
    assert note["acked"] is True


@pytest.mark.asyncio
async def test_a_channel_settings_cannot_name_is_not_muted(state, smart):  # noqa: F811
    state.notification_bus.push(_payload())
    [note] = state._notification_log
    note["channel"] = "files." + "x" * 256
    async with _serve(state) as client:
        resp = await _mute(client, {"ts": note["ts"]})
        assert (resp.status, (await resp.json())["code"]) == (400, "not_mutable")


@pytest.mark.asyncio
async def test_what_the_route_refuses(state, smart, monkeypatch):  # noqa: F811
    state.notification_bus.push(_payload())
    [note] = state._notification_log
    async with _serve(state) as client:
        for body, want in (
            ({}, (400, "ts_required")),
            ({"ts": 1}, (400, "ts_required")),
            ({"ts": "gone"}, (404, "note_not_found")),
        ):
            resp = await _mute(client, body)
            assert (resp.status, (await resp.json())["code"]) == want
        _caller(monkeypatch, owner=False, collaborator=False)
        assert (await _mute(client, {"ts": note["ts"]})).status == 403
    assert not state.notification_channel_settings.get("files.signin").get("muted")
