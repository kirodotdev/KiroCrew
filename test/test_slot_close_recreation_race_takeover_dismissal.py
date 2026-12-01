"""The dismissal a hand-over close leaves owed, and the incarnation it belongs to.

A close whose archive lost to a takeover leaves its ``closed`` marker owed, and the
marker belongs to the CONVERSATION closed, not the key: the session can be deleted and
the key created again meanwhile. Stage helpers live in
``test_slot_close_recreation_race_takeover_retraction.py``, shared fakes in
``slot_close_recreation_race_helpers.py``.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_test_helpers import _make_state
from slot_close_recreation_race_helpers import (
    NAME,
    _close_handed_over_to_a_parked_taker,
    _event_fired,
)

from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard.chat_utils import slot_transcript_key
from kiro_crew.dashboard.slot_registry import SlotRegistry


async def _recreate_the_key_under_a_new_incarnation(state, key: str, monkeypatch) -> str:
    """Delete the transcript permanently and create a fresh conversation under the same key.

    Returns the new ``created_at``, SET one second past the old one rather than read
    from the clock: a coarse clock (Windows, ~15.6 ms) could mint the same value.
    """
    from datetime import datetime, timedelta

    from kiro_crew import history

    log = state.conversation_log
    old = str(log.get_metadata(key).get("created_at") or "")
    assert old, "the staged close must have observed an identified transcript"
    assert log.delete_session(key)
    later = (datetime.fromisoformat(old) + timedelta(seconds=1)).isoformat()
    # Patched on the ``kiro_crew.history`` facade, whose mirror carries the
    # rebind to every owner binding the name (``history_append`` reads it).
    with monkeypatch.context() as patched:
        patched.setattr(history, "metadata_now_iso", lambda: later)
        await asyncio.to_thread(
            log.append, key, "user", "a brand-new conversation under the same name"
        )
    new = str(log.get_metadata(key).get("created_at") or "")
    assert new == later and new != old, (old, new)
    return new


@pytest.mark.asyncio
async def test_an_owed_marker_is_not_written_onto_a_new_incarnation_of_the_key(
    tmp_path, monkeypatch
):
    """The dismissal belongs to the conversation the user closed, not to its key.

    Written by key alone, the old dismissal would mark a brand-new conversation closed.
    The marker carries the closed transcript's ``created_at`` and is dropped, settled as
    satisfied, when the line is another incarnation.
    """
    state = _make_state(tmp_path)
    key, rehydrate, read_release, _unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    owed = state._takeover_watches[NAME].dismissal
    assert owed is not None and owed.created_at, "the dismissal must carry its incarnation"
    new_created_at = await _recreate_the_key_under_a_new_incarnation(state, key, monkeypatch)
    assert new_created_at != owed.created_at
    # The pending reopen is refused (the identity it read is gone) and retracts.
    rehydrate.cancel()
    read_release.set()
    with pytest.raises(asyncio.CancelledError):
        await rehydrate
    meta = state.conversation_log.get_metadata(key)
    assert "closed" not in meta, "the old dismissal was stamped onto a brand-new conversation"
    assert meta.get("created_at") == new_created_at
    assert state._takeover_watches == {}, "a dismissal with nothing left to dismiss is settled"
    rows = [m["content"] for m in state.conversation_log.read_messages_chained(key)]
    assert rows == ["a brand-new conversation under the same name"]


@pytest.mark.asyncio
async def test_an_owed_marker_lands_on_the_same_incarnation(tmp_path, monkeypatch):
    """The happy path keeps writing: same conversation, same ``created_at``, marker lands."""
    state = _make_state(tmp_path)
    key, rehydrate, read_release, _unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    owed = state._takeover_watches[NAME].dismissal
    before = str(state.conversation_log.get_metadata(key).get("created_at") or "")
    assert owed is not None and owed.created_at == before
    rehydrate.cancel()
    read_release.set()
    with pytest.raises(asyncio.CancelledError):
        await rehydrate
    meta = state.conversation_log.get_metadata(key)
    assert meta.get("closed") is True
    assert meta.get("created_at") == before
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_an_owed_marker_without_an_identity_is_never_written(tmp_path, monkeypatch):
    """A closed slot that recorded no transcript identity owes a marker nobody can place.

    Nothing can tell the conversation the user closed from one created since
    under the same key, so the marker is not written -- and not retried forever
    against a line it could never match: the dismissal settles as unwritable.
    """
    state = _make_state(tmp_path)
    key, rehydrate, read_release, _unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    owed = state._takeover_watches[NAME].dismissal
    assert owed is not None
    # A legacy observation: the slot saw its file but recorded no created_at.
    object.__setattr__(owed, "created_at", "")
    rehydrate.cancel()
    read_release.set()
    with pytest.raises(asyncio.CancelledError):
        await rehydrate
    assert "closed" not in state.conversation_log.get_metadata(key)
    assert state._takeover_watches == {}, "an unidentifiable dismissal settles rather than retries"


@pytest.mark.asyncio
async def test_a_retried_owed_marker_also_checks_the_incarnation(tmp_path, monkeypatch):
    """The retry path (an earlier write failed) drops a marker whose incarnation is gone."""
    state = _make_state(tmp_path)
    key, rehydrate, read_release, unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    log = state.conversation_log
    real_update = type(log).update_metadata_if
    attempts = {"n": 0}

    def _refusing_once(self, k, fields, *args, **kwargs):
        if "closed" in fields:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise OSError("disk full")
        return real_update(self, k, fields, *args, **kwargs)

    monkeypatch.setattr(type(log), "update_metadata_if", _refusing_once)
    rehydrate.cancel()
    read_release.set()
    with pytest.raises(asyncio.CancelledError):
        await rehydrate
    assert attempts["n"] == 1 and NAME in state._takeover_watches
    # Between the failed write and its retry the key is recreated.
    new_created_at = await _recreate_the_key_under_a_new_incarnation(state, key, monkeypatch)
    unpark()

    def _failing_load(*args, **kwargs):
        raise OSError("the window could not be loaded")

    monkeypatch.setattr(chat_persistence, "_load_rehydrated_window", _failing_load)
    with pytest.raises(OSError):
        await chat_persistence.rehydrate_slot_from_history_async(state, NAME, adopt_closed=True)
    assert attempts["n"] == 2
    meta = log.get_metadata(slot_transcript_key(NAME))
    assert "closed" not in meta and meta.get("created_at") == new_created_at
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_a_resume_answered_by_another_keys_live_slot_does_not_settle_this_keys_dismissal(
    tmp_path, monkeypatch
):
    """A dedup to a slot under another key publishes nothing here; this key's dismissal stays owed.

    ``_live_slot_for_resume`` dedups across slots, so resuming ``dashboard:B`` under A
    is answered by B and publishes nothing under A. The publication test is occupancy:
    the slot answered with must now hold THIS key, or A would come back at restart.
    """
    state = _make_state(tmp_path)
    key_a, rehydrate, read_release, _unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    other = "chat-1-9999"
    b = state.get_or_create_slot(other)
    b.append("user", "B is live")
    b.drain()
    assert await chat_persistence.save_slot_off_loop(state, b, force=True)
    owed = state._takeover_watches[NAME].dismissal
    assert owed is not None
    # Resume A by B's session key: answered by B, live, no refusal.
    outcome = await handlers.resume_slot_from_history(
        state, name=NAME, history_key=slot_transcript_key(other)
    )
    assert outcome.refusal is None and outcome.slot is b and outcome.already_live
    assert NAME not in state._slots, "nothing was published under A"
    assert (
        state._takeover_watches[NAME].dismissal is owed
    ), "a dedup to another key's slot settled A's owed dismissal"
    # A's taker gives up: A's marker lands; B is untouched and open.
    rehydrate.cancel()
    read_release.set()
    with pytest.raises(asyncio.CancelledError):
        await rehydrate
    assert state.conversation_log.get_metadata(key_a).get("closed") is True
    assert "closed" not in state.conversation_log.get_metadata(slot_transcript_key(other))
    assert state._slots.get(other) is b
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_a_resume_that_dedups_to_this_keys_own_live_slot_counts_as_published(
    tmp_path, monkeypatch
):
    """Same key, already live: the occupant IS the slot answered with, so the dismissal settles."""
    state = _make_state(tmp_path)
    key, rehydrate, read_release, _unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    # A plain create takes the key while the dismissal is owed (a non-noting
    # publication while a resume note stands defers the settlement to a noter's
    # exit); the user then resumes A, which dedups to that live slot.
    live = state.get_or_create_slot(NAME)
    assert state._takeover_watches[NAME].dismissal is not None
    outcome = await handlers.resume_slot_from_history(
        state, name=NAME, history_key=slot_transcript_key(NAME)
    )
    assert outcome.refusal is None and outcome.slot is live and outcome.already_live
    watch = state._takeover_watches.get(NAME)
    assert watch is None or watch.dismissal is None, "A's own live slot is a publication"
    rehydrate.cancel()
    read_release.set()
    with pytest.raises(asyncio.CancelledError):
        await rehydrate
    assert "closed" not in state.conversation_log.get_metadata(key)
    assert state._slots.get(NAME) is live
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_a_plain_create_between_the_markers_guard_and_its_rename_is_unstamped(
    tmp_path, monkeypatch
):
    """A publication winning the key after the guard passed does not leave its line stamped closed.

    A same-name create takes no lock, so ``put_slot`` can land between the guard and the
    rename. After the rename, still under the lock, the writer re-reads ownership and
    un-stamps the marker; the outcome is ``superseded``. The resume side's ordering is
    ``begin_resume_read``.
    """
    import threading

    from kiro_crew.dashboard.slot_persistence import takeover_ordering

    state = _make_state(tmp_path)
    key, rehydrate, read_release, _unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    log = state.conversation_log
    guard_passed = threading.Event()
    rename_release = threading.Event()
    real_update_locked = type(log)._update_metadata_locked

    def _parked_update(self, k, fields):
        if "closed" in fields and fields.get("closed") is True:
            guard_passed.set()
            assert rename_release.wait(10.0), "the parked marker write was never released"
        return real_update_locked(self, k, fields)

    monkeypatch.setattr(type(log), "_update_metadata_locked", _parked_update)
    outcomes: list = []
    real_record = takeover_ordering.record_deferred_dismissal

    def _recording(st, dismissal):
        outcome = real_record(st, dismissal)
        outcomes.append(outcome)
        return outcome

    monkeypatch.setattr(takeover_ordering, "record_deferred_dismissal", _recording)
    rehydrate.cancel()
    read_release.set()
    exit_task = asyncio.ensure_future(rehydrate)
    assert await _event_fired(guard_passed, 10.0), "the owed write never passed its guard"
    # A plain same-name create lands in the guard-to-rename window: no note, no
    # read registration, ``put_slot`` settles the dismissal.
    newcomer = state.get_or_create_slot(NAME)
    rename_release.set()
    with pytest.raises(asyncio.CancelledError):
        await exit_task
    assert outcomes == ["superseded"], outcomes
    assert state._slots.get(NAME) is newcomer
    assert "closed" not in log.get_metadata(
        key
    ), "the owed marker was stamped onto the line of a tab a create had just published"
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_an_owed_marker_with_no_publication_in_the_window_is_written(tmp_path, monkeypatch):
    """The post-commit re-check leaves an unopposed write alone: ``written``, marker on disk."""
    from kiro_crew.dashboard.slot_persistence import takeover_ordering

    state = _make_state(tmp_path)
    key, rehydrate, read_release, _unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    outcomes: list = []
    real_record = takeover_ordering.record_deferred_dismissal

    def _recording(st, dismissal):
        outcome = real_record(st, dismissal)
        outcomes.append(outcome)
        return outcome

    monkeypatch.setattr(takeover_ordering, "record_deferred_dismissal", _recording)
    rehydrate.cancel()
    read_release.set()
    with pytest.raises(asyncio.CancelledError):
        await rehydrate
    assert outcomes == ["written"], outcomes
    assert state.conversation_log.get_metadata(key).get("closed") is True
    assert state._takeover_watches == {}


async def _close_superseded_in_the_rename_window(state, monkeypatch):
    """Stage: the owed marker's write is superseded by a same-name create in its guard→rename window.

    Returns ``(key, finish, newcomer)``: ``finish`` releases the parked rename
    and awaits the taker's exit (which runs the write and then the un-stamp).
    """
    import threading

    key, rehydrate, read_release, _unpark = await _close_handed_over_to_a_parked_taker(
        state, monkeypatch, close="single"
    )
    log = state.conversation_log
    guard_passed = threading.Event()
    rename_release = threading.Event()
    real_update_locked = type(log)._update_metadata_locked

    def _parked_update(self, k, fields):
        if fields.get("closed") is True:
            guard_passed.set()
            assert rename_release.wait(10.0), "the parked marker write was never released"
        return real_update_locked(self, k, fields)

    monkeypatch.setattr(type(log), "_update_metadata_locked", _parked_update)
    rehydrate.cancel()
    read_release.set()
    exit_task = asyncio.ensure_future(rehydrate)
    assert await _event_fired(guard_passed, 10.0), "the owed write never passed its guard"
    newcomer = state.get_or_create_slot(NAME)

    async def finish() -> None:
        rename_release.set()
        with pytest.raises(asyncio.CancelledError):
            await exit_task

    return key, finish, newcomer


@pytest.mark.asyncio
async def test_an_unstamp_that_fails_once_stays_owed_and_the_next_exit_clears_it(
    tmp_path, monkeypatch
):
    """A superseded marker whose clear fails is retried by the next exit on the key, never left on.

    The dismissal is already settled, so the failed clear is parked as an owed un-stamp
    on the key's watch; otherwise the live tab would be hidden at the next restart.
    """
    from kiro_crew.dashboard.slot_persistence import takeover_ordering

    state = _make_state(tmp_path)
    outcomes: list = []
    real_record = takeover_ordering.record_deferred_dismissal

    def _recording(st, dismissal):
        outcome = real_record(st, dismissal)
        outcomes.append(outcome)
        return outcome

    monkeypatch.setattr(takeover_ordering, "record_deferred_dismissal", _recording)
    log = state.conversation_log
    real_clear = type(log).clear_closed
    attempts = {"n": 0}

    # Every clear of OUR stamp fails while ``broken`` holds: the first attempt
    # (right after the superseded write) and the same exit's own immediate
    # retry both fail, so the clear must survive the exit as owed.
    broken = {"on": True}

    def _raises_while_broken(self, k, **kwargs):
        if "only_if_closed_id" in kwargs:
            attempts["n"] += 1
            if broken["on"]:
                raise OSError("disk full")
        return real_clear(self, k, **kwargs)

    monkeypatch.setattr(type(log), "clear_closed", _raises_while_broken)
    key, finish, newcomer = await _close_superseded_in_the_rename_window(state, monkeypatch)
    await finish()
    assert outcomes == ["superseded"], "a settled dismissal is never a failed close"
    assert attempts["n"] >= 1
    assert log.get_metadata(key).get("closed") is True, "the clear failed; stamp still on"
    assert SlotRegistry.owed_unstamp(state, NAME) is not None, "the clear must stay owed"
    assert state._slots.get(NAME) is newcomer
    failed_attempts = attempts["n"]
    # The disk recovers; the next exit on the key retries the owed clear.
    broken["on"] = False
    state._slots.pop(NAME)

    def _failing_load(*args, **kwargs):
        raise OSError("the window could not be loaded")

    monkeypatch.setattr(chat_persistence, "_load_rehydrated_window", _failing_load)
    with pytest.raises(OSError):
        await chat_persistence.rehydrate_slot_from_history_async(state, NAME, adopt_closed=True)
    assert attempts["n"] == failed_attempts + 1
    assert "closed" not in log.get_metadata(key), "the retried clear must take the stamp off"
    assert SlotRegistry.owed_unstamp(state, NAME) is None
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_an_unstamp_never_removes_a_newer_close_of_the_created_tab(tmp_path, monkeypatch):
    """The un-stamp is a compare-and-clear on OUR ``closed_id``; any other close's stamp stays."""
    from kiro_crew.dashboard.slot_persistence import takeover_ordering
    from kiro_crew.dashboard.slot_registry import OwedUnstamp

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME)
    slot.append("user", "hello")
    slot.drain()
    assert await handlers.save_slot_off_loop(state, slot, force=True)
    key = slot_transcript_key(NAME)
    log = state.conversation_log
    ours = 1_700_000_000.0
    later = ours + 5.0
    record = OwedUnstamp(NAME, key, ours, "our-close")
    # The created tab was legitimately closed AFTER our stamp would have landed.
    await asyncio.to_thread(
        log.update_metadata, key, {"closed": True, "closed_at": later, "closed_id": "their-close"}
    )
    assert takeover_ordering.unstamp_superseded_marker(state, record) is True
    meta = log.get_metadata(key)
    assert meta.get("closed") is True and meta.get("closed_at") == later, "a newer close must stay"
    assert state._takeover_watches == {}
    # A stamp carrying no identity was not written by this path: kept, fail closed.
    await asyncio.to_thread(log.update_metadata, key, {"closed": True, "closed_at": ours})
    assert takeover_ordering.unstamp_superseded_marker(state, record) is True
    assert log.get_metadata(key).get("closed") is True, "an unidentified stamp is never ours"
    await asyncio.to_thread(log.clear_closed, key)
    # Our own stamp, by contrast, comes off -- and a second un-stamp is a no-op.
    await asyncio.to_thread(
        log.update_metadata, key, {"closed": True, "closed_at": ours, "closed_id": "our-close"}
    )
    unstamp = takeover_ordering.unstamp_superseded_marker
    assert await asyncio.to_thread(unstamp, state, record) is True
    assert "closed" not in log.get_metadata(key)
    assert "closed_id" not in log.get_metadata(key)
    assert takeover_ordering.unstamp_superseded_marker(state, record) is True
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_an_unstamp_keeps_a_newer_close_stamped_on_the_same_clock_tick(tmp_path, monkeypatch):
    """Two closes with an EQUAL ``closed_at``: the newer one survives the un-stamp.

    ``closed_at`` is ``time.time()``, which steps ~15.6 ms on Windows, so two closes can
    share an instant. The un-stamp clears only the stamp carrying the close id it wrote,
    checked under the transcript lock.
    """
    from types import SimpleNamespace

    from kiro_crew.dashboard import channel_slots
    from kiro_crew.dashboard.slot_persistence import takeover_ordering
    from kiro_crew.dashboard.slot_registry import OwedUnstamp, SlotRegistry

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME)
    slot.append("user", "hello")
    slot.drain()
    assert await handlers.save_slot_off_loop(state, slot, force=True)
    key = slot_transcript_key(NAME)
    log = state.conversation_log
    frozen = 1_700_000_000.0
    monkeypatch.setattr(channel_slots, "time", SimpleNamespace(time=lambda: frozen))

    # The owed marker lands: the closed transcript's identity, OUR stamp.
    basis = SlotRegistry.open_takeover_basis(state, NAME)
    created_at = str(log.get_metadata(key).get("created_at") or "")
    state._slots.pop(NAME)
    owed = SlotRegistry.hand_basis_to_dismissal(
        state, basis, transcript=key, closed_at=frozen, created_at=created_at
    )
    assert owed is not None and owed.closed_id
    recorded = await asyncio.to_thread(takeover_ordering.record_deferred_dismissal, state, owed)
    assert recorded == "written"
    stamped = log.get_metadata(key)
    assert stamped.get("closed") is True and stamped.get("closed_id") == owed.closed_id
    ours = OwedUnstamp(NAME, key, frozen, owed.closed_id)

    # The user reopens and closes the new tab on the SAME tick: a legitimate
    # close whose stamp carries an equal ``closed_at`` and its own identity.
    newer = state.get_or_create_slot(NAME)
    newer.append("user", "the new tab's turn")
    newer.drain()
    closed_at = channel_slots.note_slot_closed(state, NAME)
    assert closed_at == frozen
    state._slots.pop(NAME)
    assert await handlers.save_slot_off_loop(
        state, newer, closed=True, closed_at=closed_at, force=True
    )
    theirs = log.get_metadata(key)
    assert theirs.get("closed_at") == frozen == ours.closed_at, "the instants are equal"
    assert theirs.get("closed_id") and theirs.get("closed_id") != ours.closed_id

    # The un-stamp of OUR superseded marker leaves the newer close in place.
    unstamped = await asyncio.to_thread(takeover_ordering.unstamp_superseded_marker, state, ours)
    assert unstamped is True
    after = log.get_metadata(key)
    assert after.get("closed") is True, "the newer close was erased by the un-stamp"
    assert after.get("closed_id") == theirs.get("closed_id")
    assert SlotRegistry.owed_unstamp(state, NAME) is None, "nothing left to clear: not ours"


def test_the_after_commit_hook_does_no_io() -> None:
    """``update_metadata_if`` documents its hook as I/O-free; the recheck only records state."""
    import ast
    import inspect

    from kiro_crew.dashboard.slot_persistence import takeover_ordering

    source = inspect.getsource(takeover_ordering.record_deferred_dismissal)
    tree = ast.parse(source)
    hooks = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_recheck_after_commit"
    ]
    assert len(hooks) == 1
    calls = {ast.unparse(node.func) for node in ast.walk(hooks[0]) if isinstance(node, ast.Call)}
    assert calls == {
        "SlotRegistry.dismissal_still_owed",
        "dismissal.slot.note_close_recorded",
    }, calls


def test_the_dismissal_record_carries_the_closed_incarnation(tmp_path) -> None:
    """``hand_basis_to_dismissal`` stores the witness its callers pass; the default is empty."""
    state = _make_state(tmp_path)
    basis = SlotRegistry.open_takeover_basis(state, NAME)
    owed = SlotRegistry.hand_basis_to_dismissal(
        state, basis, transcript="t", closed_at=1.0, created_at="2026-10-19T00:00:00+00:00"
    )
    assert owed is not None and owed.created_at == "2026-10-19T00:00:00+00:00"
    SlotRegistry.settle_written(state, owed)
    basis = SlotRegistry.open_takeover_basis(state, NAME)
    owed = SlotRegistry.hand_basis_to_dismissal(state, basis, transcript="t", closed_at=2.0)
    assert owed is not None and owed.created_at == ""
    SlotRegistry.settle_written(state, owed)
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_a_rehydrate_whose_slot_is_deleted_during_its_exit_work_returns_none(
    tmp_path, monkeypatch
):
    """The wrapper hands back the slot its key holds NOW, not the one it published.

    ``rehydrate_slot_from_history_async`` awaits worker-thread writes after publishing,
    and a permanent delete in that window pops the slot. The outbox appends to what it
    gets back, so the wrapper re-reads the key and answers ``None``.
    """
    import threading

    from kiro_crew.dashboard.slot_persistence import takeover_ordering

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME)
    slot.append("user", "first question")
    slot.append("assistant", "first answer")
    slot.drain()
    assert await handlers.save_slot_off_loop(state, slot, force=True)
    key = slot_transcript_key(NAME)
    state._slots.pop(NAME)

    # Park the exit work's last worker hop, with the slot already published.
    parked = threading.Event()
    release = threading.Event()
    real_retry = takeover_ordering.retry_owed_unstamp

    def _parked_retry(st, name):
        parked.set()
        assert release.wait(10.0), "the exit work was never released by the test"
        return real_retry(st, name)

    monkeypatch.setattr(takeover_ordering, "retry_owed_unstamp", _parked_retry)
    rehydrate = asyncio.create_task(chat_persistence.rehydrate_slot_from_history_async(state, NAME))
    assert await _event_fired(parked, 10.0), "the rehydrate never reached its exit work"
    published = state._slots.get(NAME)
    assert published is not None and published is not slot, "the body published a fresh slot"
    # The permanent deletion: the tab leaves the registry and its transcript goes.
    state._slots.pop(NAME)
    assert state.conversation_log.delete_session(key)
    release.set()

    assert await rehydrate is None, "a slot retired during the exit work must not be handed back"
    assert state._slots.get(NAME) is None
    assert state._takeover_watches == {}


@pytest.mark.asyncio
async def test_a_resume_whose_slot_is_deleted_during_its_exit_work_is_refused(
    tmp_path, monkeypatch
):
    """The resume twin of the rehydrate recheck: a published-then-deleted slot is a refusal.

    ``resume_slot_from_history``'s exit work awaits the same worker hops after
    its body published; a slot retired in that window is answered
    ``resume_session_deleted`` (the body's own answer to a deletion it observes),
    never handed back for the endpoint to describe or session control to drive.
    """
    import threading

    from kiro_crew.dashboard.slot_persistence import takeover_ordering

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME)
    slot.append("user", "first question")
    slot.append("assistant", "first answer")
    slot.drain()
    assert await handlers.save_slot_off_loop(state, slot, force=True)
    key = slot_transcript_key(NAME)
    state._slots.pop(NAME)

    # The resume wrapper reads the name from the ``chat_handlers`` facade it
    # runs on (the rehydrate wrapper reads the owner module's binding).
    parked = threading.Event()
    release = threading.Event()
    real_retry = takeover_ordering.retry_owed_unstamp

    def _parked_retry(st, name):
        parked.set()
        assert release.wait(10.0), "the exit work was never released by the test"
        return real_retry(st, name)

    monkeypatch.setattr(handlers, "retry_owed_unstamp", _parked_retry)
    resume = asyncio.create_task(
        handlers.resume_slot_from_history(state, name=NAME, history_key=key)
    )
    assert await _event_fired(parked, 10.0), "the resume never reached its exit work"
    published = state._slots.get(NAME)
    assert published is not None and published is not slot
    state._slots.pop(NAME)
    assert state.conversation_log.delete_session(key)
    release.set()

    outcome = await resume
    assert (
        outcome.refusal is not None
    ), "a slot retired during the exit work must not be handed back"
    assert outcome.refusal.code == "resume_session_deleted" and outcome.refusal.status == 409
    assert state._slots.get(NAME) is None
    assert state._takeover_watches == {}
