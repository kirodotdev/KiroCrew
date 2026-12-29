"""The bell notes about settings over a log that is not always written, and a restart.

One table for every kind of note (missing Bots, a refused save, the sandbox, a held edit, no
earlier versions kept): which of its log writes land, what a restart then reads, and whether
the owner is told once.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from unittest.mock import MagicMock, patch

import pytest
from real_dashboard_state import (  # noqa: F401 -- the fixture settles the log writes
    _settle_real_dashboard_states,
    real_dashboard_state,
)
from test_bots_missing import _begin, _from_outside, _sandbox, _settings, _State, _watch

from kiro_crew.config import config_history
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config import owner_marks
from kiro_crew.dashboard.handlers import config_pending
from kiro_crew.dashboard.state_parts.notification_log import _load_notifications
from kiro_crew.notifications import config_history_note, config_loss_notes
from kiro_crew.notifications.bus import NotificationBus

Sync = Callable[[object], Awaitable[None]]
_EDIT = {"leaf": "config.json", "signature": "s1", "changes": []}


@pytest.fixture(autouse=True)
def quiet_sel():
    with patch("kiro_crew.dashboard.handlers.security._sel") as sel:
        sel.return_value = MagicMock()
        yield sel


class _Disk(_State):
    """A log on a disk with room for *room* more writes; *saved* is what a restart reads.

    As the coordinator: a new note's row is appended as it is when it is sent, and every
    other change writes the whole log.
    """

    def __init__(self, room: int | None = None, saved: list[dict] | None = None) -> None:
        super().__init__([dict(row) for row in saved or ()])
        self.notification_bus = NotificationBus(sink=self._deliver)
        self.room = room
        self.saved = list(saved or ())
        #: Every log that was ever on the disk.
        self.stored: list[list[dict]] = []
        self.last_notification_persist: asyncio.Future[bool] | None = None

    def _write(self, rows: list[dict]) -> bool:
        if self.room is not None:
            if self.room == 0:
                return False
            self.room -= 1
        self.saved = json.loads(json.dumps(rows))
        self.stored.append(self.saved)
        return True

    def _deliver(self, note: dict) -> None:
        self._notification_log.append(note)
        self.last_notification_persist = asyncio.get_running_loop().create_future()
        self.last_notification_persist.set_result(self._write([*self.saved, note]))

    async def _rewrite_notifications_async(self) -> bool:  # type: ignore[override]
        return self._write(self._notification_log)

    async def ack_notification(self, ts: str, *, fields: dict | None = None) -> bool:
        changed = {**(fields or {}), "acked": True}
        log = self._notification_log
        if not self._write([{**n, **changed} if n["ts"] == ts else n for n in log]):
            return False
        for note in log:
            if note["ts"] == ts:
                note.update(changed)
        return True

    def restarted(self) -> _Disk:
        """A new process over what the log held, with room to write."""
        # Older than any note to come, also where the clock stands still (Windows).
        return _Disk(
            saved=[
                {**row, "ts": f"2026-01-01T00:00:{second:02}+00:00"}
                for second, row in enumerate(self.saved)
            ]
        )


async def _held(state: object) -> None:
    await config_pending._publish(state, [_EDIT])


async def _not_held(state: object) -> None:
    await config_pending._publish(state, [])


def _lost_bots(monkeypatch) -> Sync:
    _begin("a", "b")
    _from_outside(_settings())
    _watch()
    return config_loss_notes.publish


def _refused_save(monkeypatch) -> Sync:
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    return config_loss_notes.publish


def _sandbox_off(monkeypatch) -> Sync:
    _sandbox(monkeypatch, "off")
    return config_loss_notes.publish


def _held_edit(monkeypatch) -> Sync:
    return _held


def _no_copies(monkeypatch) -> Sync:
    monkeypatch.setattr(config_history_note, "_raised", False)
    monkeypatch.setattr(config_history, "failure", lambda: "No space left on device")

    async def publish(state: object) -> None:
        await config_history_note.publish(state)

    return publish


def _forget(monkeypatch) -> None:
    """What a new process does not know: the history note keeps it in its module."""
    monkeypatch.setattr(config_history_note, "_raised", False)


_KINDS = [
    pytest.param(_lost_bots, id="missing Bots"),
    pytest.param(_refused_save, id="a refused save"),
    pytest.param(_sandbox_off, id="the sandbox"),
    pytest.param(_held_edit, id="a held edit"),
    pytest.param(_no_copies, id="no copies kept"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize(
    "room, room_again, stored_before_restart",
    [
        pytest.param(None, False, 1, id="every write lands"),
        pytest.param(1, False, 1, id="only the first write lands"),
        pytest.param(0, False, 0, id="no write lands"),
        pytest.param(0, True, 1, id="no write lands, the next sync's does"),
    ],
)
async def test_a_note_rings_once_over_a_restart(
    monkeypatch, kind, room, room_again, stored_before_restart
) -> None:
    sync = kind(monkeypatch)
    state = _Disk(room)
    await sync(state)
    assert len(state._notification_log) == 1
    if room_again:
        state.room = None
        await sync(state)
    assert len(state._notification_log) == 1
    assert len(state.saved) == stored_before_restart
    _forget(monkeypatch)
    again = state.restarted()
    await sync(again)
    await sync(again)
    assert [bool(note.get("acked")) for note in again.saved] == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _KINDS)
async def test_a_new_note_is_one_appended_row(monkeypatch, kind) -> None:
    """The whole log is written only when that row did not land."""
    sync = kind(monkeypatch)
    state = _Disk()
    rewrites: list[int] = []
    whole = state._rewrite_notifications_async

    async def counted() -> bool:
        rewrites.append(1)
        return await whole()

    monkeypatch.setattr(state, "_rewrite_notifications_async", counted)
    await sync(state)
    await sync(state)
    assert len(state.saved) == 1 and rewrites == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _KINDS)
async def test_a_sync_on_a_full_disk_tries_the_whole_log_once(monkeypatch, kind) -> None:
    """The whole log can be large, and three modules raise such notes."""
    await kind(monkeypatch)(state := _Disk(0))
    tries: list[bool] = []

    async def full() -> bool:
        tries.append(False)
        return False

    monkeypatch.setattr(state, "_rewrite_notifications_async", full)
    monkeypatch.setattr(lp, "pending_changes", lambda: [_EDIT] if kind is _held_edit else [])
    await config_pending._sync(state)
    assert tries == [False]


@pytest.mark.asyncio
async def test_new_held_edits_and_an_unsaved_one_share_one_write_of_the_log() -> None:
    state = _Disk(0)
    leaves = ["config.json", "agents.json", "hooks.json"]
    await config_pending._publish(state, [_EDIT])
    tries: list[int] = []

    async def full() -> bool:
        tries.append(len(state._notification_log))
        return False

    state._rewrite_notifications_async = full  # type: ignore[method-assign]
    await config_pending._publish(state, [{**_EDIT, "leaf": leaf} for leaf in leaves])
    assert tries == [3]
    state.room = 1  # the next row lands, and the ones from before are still tried
    await config_pending._publish(
        state, [{**_EDIT, "leaf": leaf} for leaf in [*leaves, "computer_use.json"]]
    )
    assert tries == [3, 4]


@pytest.mark.asyncio
async def test_the_first_stored_row_holds_the_record(tmp_path) -> None:
    """The real log: what the append wrote is what a new process knows the edit by."""
    # As a real signature: a digest that the log's redaction must leave alone.
    edit = {
        **_EDIT,
        "signature": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    }
    state = real_dashboard_state(tmp_path)
    before = len(state._notification_log)
    with patch.object(state, "_rewrite_notifications_async", side_effect=AssertionError):
        await config_pending._publish(state, [edit])
    assert len(state._notification_log) == before + 1
    record = _load_notifications()[-1][config_pending.NOTE_KEY]
    assert record == {"leaf": "config.json", "signature": edit["signature"]}


# ── a note added while another log write is under way ──


@pytest.mark.asyncio
@pytest.mark.parametrize("own_write_lands", [False, True])
async def test_another_notes_write_does_not_save_this_one(monkeypatch, own_write_lands) -> None:
    """The undo of a put back writes the log while the sync adds a refused save."""
    _lost_bots(monkeypatch)
    state = _Disk(0)
    await config_loss_notes.publish(state)  # the loss note is not in the log yet
    writes: list[asyncio.Future[bool]] = []

    async def slow() -> bool:
        rows = [dict(note) for note in state._notification_log]
        writes.append(asyncio.get_running_loop().create_future())
        if not await writes[-1]:
            return False
        state.room = None
        landed = state._write(rows)
        state.room = 0
        return landed

    monkeypatch.setattr(state, "_rewrite_notifications_async", slow)

    async def under_way(count: int) -> None:
        async with asyncio.timeout(30):
            while len(writes) < count:
                await asyncio.sleep(0)

    first = asyncio.create_task(config_loss_notes.publish(state))
    await under_way(1)
    owner_marks.put(owner_marks.REFUSED_SAVE, "bots")
    second = asyncio.create_task(config_loss_notes._publish_refusal(state))
    await under_way(2)
    writes[0].set_result(True)  # it began before the refused save's note was there
    await asyncio.sleep(0)
    # The first sync now reaches the refused save too, and finds it told.
    writes[1].set_result(own_write_lands)
    await second
    async with asyncio.timeout(30):
        while not first.done():
            for write in writes:
                if not write.done():
                    write.set_result(own_write_lands)
            await asyncio.sleep(0)
    await first
    assert (owner_marks.read(owner_marks.REFUSED_SAVE) is None) is own_write_lands

    again = state.restarted()
    await config_loss_notes.publish(again)
    assert len(config_loss_notes._notes(again, "refused")) == 1


# ── a held edit that is over ──


def _edits(rows: list[dict]) -> list[tuple[bool, bool]]:
    """``(resolved, read)`` of each held-edit note."""
    key = config_pending.NOTE_KEY
    return [(bool(n[key].get("resolved")), bool(n.get("acked"))) for n in rows]


_OPEN, _OVER = (False, False), (True, True)


@pytest.mark.asyncio
async def test_no_stored_log_holds_a_held_edit_resolved_but_unread(monkeypatch) -> None:
    state = _Disk()
    await _held(state)
    acknowledge = state.ack_notification

    async def beside_another_write(ts: str, **kwargs) -> bool:
        await state._rewrite_notifications_async()
        return await acknowledge(ts, **kwargs)

    monkeypatch.setattr(state, "ack_notification", beside_another_write)
    await _not_held(state)
    seen = [_edits(rows)[0] for rows in state.stored]
    assert (True, False) not in seen and seen[-1] == _OVER


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after, stored",
    [
        pytest.param([_not_held], [_OVER], id="still over: closed at the next sync"),
        pytest.param([_held], [_OVER, _OPEN], id="pending again: a new note, the old one closed"),
        pytest.param([_held, _held], [_OVER, _OPEN], id="and it rings once"),
        pytest.param([_held, _not_held], [_OVER, _OVER], id="and that one ends too"),
    ],
)
@pytest.mark.parametrize("full_for", [1, 2])
async def test_a_held_edit_that_ended_on_a_full_disk(after, stored, full_for) -> None:
    state = _Disk()
    await _held(state)
    state.room = 0
    await _not_held(state)
    assert _edits(state.saved) == [_OPEN]
    if full_for == 2:
        await after[0](state)
        assert len(state._notification_log) == len(stored)
    state.room = None
    for sync in after:
        await sync(state)
    assert _edits(state.saved) == stored
    writes = len(state.stored)
    await after[-1](state)
    assert len(state.stored) == writes


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [None, "agents.json"], ids=["none", "one discarded"])
async def test_an_answer_during_a_slow_sync_rings_no_edit_twice(answered) -> None:
    """The owner answers a card while the heartbeat's sync still waits for the log."""
    state = _Disk()
    both = [{**_EDIT, "leaf": leaf} for leaf in ("config.json", "agents.json", "hooks.json")]
    left = [edit for edit in both if edit["leaf"] != answered]
    waiting: list[asyncio.Future[bool]] = []

    def slow(note: dict) -> None:
        state._deliver(note)
        waiting.append(asyncio.get_running_loop().create_future())
        state.last_notification_persist = waiting[-1]

    state.notification_bus = NotificationBus(sink=slow)
    sync = asyncio.create_task(config_pending._publish(state, both))
    await asyncio.sleep(0)  # each task runs up to its first wait for the log
    assert waiting
    answer = asyncio.create_task(config_pending._publish(state, left))
    await asyncio.sleep(0)
    async with asyncio.timeout(30):
        while not (sync.done() and answer.done()):
            for landed in waiting:
                if not landed.done():
                    landed.set_result(True)
            await asyncio.sleep(0)
    await asyncio.gather(sync, answer)

    rang = [record["leaf"] for _, record in config_pending._notes(state)]
    assert sorted(rang) == sorted(edit["leaf"] for edit in both)
    open_ = [
        record["leaf"] for _, record in config_pending._notes(state) if not record.get("resolved")
    ]
    assert open_ == [edit["leaf"] for edit in left]
    assert getattr(state, config_pending._PUBLISHED_ATTR) == {e["leaf"]: "s1" for e in left}


@pytest.mark.asyncio
async def test_a_held_edit_that_ended_before_a_restart_is_closed_after_it() -> None:
    state = _Disk()
    await _held(state)
    state.room = 0
    await _not_held(state)
    again = state.restarted()
    await _not_held(again)
    assert _edits(again.saved) == [_OVER]


@pytest.mark.asyncio
async def test_an_edit_made_again_leaves_one_open_note_after_a_restart() -> None:
    """The first note could not be closed, and the restart came before the next try."""
    state = _Disk()
    await _held(state)
    state.room = 0
    await _not_held(state)
    state.room = 1  # for the new note's own row
    await _held(state)
    assert _edits(state.saved) == [_OPEN, _OPEN]
    again = state.restarted()
    await _held(again)
    assert _edits(again.saved) == [_OVER, _OPEN]
    writes = len(again.stored)
    await _held(again)
    assert len(again.stored) == writes


@pytest.mark.asyncio
@pytest.mark.parametrize("sync, rest", [(_not_held, []), (_held, [_OPEN])], ids=["over", "again"])
async def test_a_note_an_older_release_left_resolved_but_unread_is_read(sync, rest) -> None:
    state = _Disk()
    await _held(state)
    state._notification_log[0][config_pending.NOTE_KEY]["resolved"] = True
    state._write(state._notification_log)
    state = state.restarted()
    await sync(state)
    await sync(state)
    assert _edits(state.saved) == [_OVER, *rest]
