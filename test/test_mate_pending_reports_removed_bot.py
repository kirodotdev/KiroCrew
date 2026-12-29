"""A removed Bot's held worker reports go with it, and only when no crew still claims its slug.

The gateway's delete drops the reports it holds for the Bot's threads, in memory and in
the kept record. A start drops the kept reports of a thread whose slug no crew on disk
derives (a delete while no gateway held them), and keeps every report when the roster
cannot be read whole. The models of a gateway are ``test_mate_pending_reports_restart``'s.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_mate_pending_reports_restart import (  # noqa: F401  (``woken`` is a fixture)
    THREAD,
    _kept,
    _report,
    _restart,
    _settle,
    _State,
    woken,
)

from kiro_crew import members as members_mod
from kiro_crew.dashboard import mate_pending_reports as store
from kiro_crew.dashboard import mate_pending_writer
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard.handlers import agents as agents_mod
from kiro_crew.dashboard.handlers import members_thread
from kiro_crew.dashboard.session_control_parts.caller_access import UNVERIFIED_CREATOR
from kiro_crew.dashboard.snapshot_commit import close_in_flight

_KEPT = {"key": "chat-w9", "title": "worker 9", "reply": "deploy finished", "cut": False}


def _keep(*threads: str) -> None:
    store.save(
        store.record_path(),
        {key: {"chat-w9": {**_KEPT, "turns": 1, "unusable": {}}} for key in threads},
    )


def _config():
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.agents = {"alpha": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    return cfg


async def _held_for_a_busy_bot() -> _State:
    busy = _State(running=True)
    _report(busy)
    await _settle()
    assert list(_kept()[THREAD]) == ["chat-w1"]
    return busy


@pytest.mark.asyncio
async def test_deleting_a_bot_drops_the_reports_held_for_its_threads(
    woken, monkeypatch  # noqa: F811
):
    busy = await _held_for_a_busy_bot()
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda slug: False)

    rows = await agents_mod._remove_member_leftovers("alpha", _config(), "", None, "t", state=busy)
    await _settle()

    assert ("removed", "worker report", THREAD) in rows
    assert wakes._pending(busy) == {}
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_slug_another_live_crew_claims_keeps_its_reports(woken):  # noqa: F811
    # The roster (``woken``) still holds a crew deriving the slug alpha.
    busy = await _held_for_a_busy_bot()

    rows = await agents_mod._remove_member_leftovers("alpha", _config(), "", None, "t", state=busy)
    await _settle()

    assert not [row for row in rows if row[1] == "worker report"]
    assert list(wakes._pending(busy)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_batch_out_for_delivery_when_its_thread_is_handed_over_is_not_put_back(
    woken,  # noqa: F811
):
    # The deleted Bot's batch left pending for delivery; the adopt hands the thread
    # over; then that delivery is declined, which returns a batch to pending. The
    # thread is busy, so nothing delivers what is pending before the test reads it.
    gateway = _State(running=True)
    _report(gateway)
    batch = wakes._pending(gateway).pop(THREAD)
    wakes._delivering(gateway)[THREAD] = batch

    assert await wakes.hand_over_thread(gateway, THREAD)
    mate_pending_writer.return_from_delivery(gateway, THREAD, batch)
    await _settle()

    assert not wakes._pending(gateway).get(THREAD)
    assert THREAD not in _kept()


async def _adopt(gateway, monkeypatch, close_slot=None) -> bool:
    """The adopt's hand-over of THREAD (``retire_stale_member_slot``), as a create runs it."""
    monkeypatch.setattr("kiro_crew.member_memory_adopt.ownerless_defect", lambda cfg, s: None)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._end_trust_scopes", AsyncMock())
    closed = AsyncMock(side_effect=lambda state, slot, key: state._slots.pop(key))
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", close_slot or closed)
    monkeypatch.setattr(members_mod, "member_slot_key", lambda member, store: THREAD)
    gateway.sessions = SimpleNamespace(set_approval_policy=lambda key, policy: None)
    gateway._slots_under_construction = getattr(gateway, "_slots_under_construction", set())
    cfg = SimpleNamespace(memory_stores={"kept-1": SimpleNamespace(owner_member_id="alpha")})
    return await members_thread.retire_stale_member_slot(gateway, cfg, "kept-1")


@pytest.mark.asyncio
async def test_an_adopt_before_the_record_is_read_takes_none_of_the_kept_reports(
    woken, monkeypatch  # noqa: F811
):
    # The deleted Bot's report is only in the kept record: this gateway has not read
    # it yet when the adopt hands the thread over.
    _keep(THREAD)
    gateway = _State(running=True)

    assert await _adopt(gateway, monkeypatch)
    await _settle()

    assert not wakes._pending(gateway).get(THREAD)
    assert THREAD not in _kept()


@pytest.mark.asyncio
async def test_a_scheduled_run_reports_to_the_adopting_bot_after_the_handover(
    woken, monkeypatch  # noqa: F811
):
    # The schedule outlives the delete under the same member id, so its next run is
    # the adopting Bot's; what it held at the handover is dropped.
    gateway = _State(running=True)
    wakes._record_report(gateway, THREAD, "cron:job1", "run", "old result", worker="cron:job1")
    await _settle()

    assert await _adopt(gateway, monkeypatch)
    assert not wakes._pending(gateway).get(THREAD)
    wakes._record_report(gateway, THREAD, "cron:job1", "run", "next result", worker="cron:job1")
    await _settle()

    assert list(wakes._pending(gateway)[THREAD]) == ["cron:job1"]


@pytest.mark.asyncio
async def test_an_adopt_refused_because_the_old_thread_stays_open_keeps_its_reports(
    woken, monkeypatch  # noqa: F811
):
    gateway = await _held_for_a_busy_bot()

    assert not await _adopt(gateway, monkeypatch, AsyncMock(side_effect=RuntimeError("busy")))
    _report(gateway, worker="chat-w1", reply="still working")
    await _settle()

    assert list(wakes._pending(gateway)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("built", [True, False], ids=["published", "being-built"])
async def test_an_adopt_refused_because_the_old_thread_opened_again_keeps_its_reports(
    woken, monkeypatch, built  # noqa: F811
):
    gateway = await _held_for_a_busy_bot()

    async def close_slot(state, slot, key):
        await asyncio.sleep(0)
        if built:
            state._slots[key] = SimpleNamespace(**vars(slot))
        else:
            state._slots_under_construction = {key}

    assert not await _adopt(gateway, monkeypatch, close_slot)
    await _settle()

    assert list(wakes._pending(gateway)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_an_adopt_during_boot_restore_keeps_the_old_threads_reports(
    woken, monkeypatch  # noqa: F811
):
    gateway = await _held_for_a_busy_bot()
    gateway.slot_list_rebuilding = True

    assert not await _adopt(gateway, monkeypatch)
    await _settle()

    assert list(wakes._pending(gateway)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_an_adopt_while_the_thread_is_being_built_keeps_its_reports(
    woken, monkeypatch  # noqa: F811
):
    gateway = await _held_for_a_busy_bot()
    gateway._slots.pop(THREAD)
    gateway._slots_under_construction = {THREAD}

    assert not await _adopt(gateway, monkeypatch)
    await _settle()

    assert list(wakes._pending(gateway)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_an_adopt_while_the_thread_close_is_in_flight_keeps_its_reports(
    woken, monkeypatch  # noqa: F811
):
    gateway = await _held_for_a_busy_bot()
    closing = gateway._slots.pop(THREAD)

    with close_in_flight(gateway, THREAD, closing):
        assert not await _adopt(gateway, monkeypatch)
    await _settle()

    assert list(wakes._pending(gateway)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_the_thread_key_is_reserved_during_the_hand_over_record_write(
    woken, monkeypatch  # noqa: F811
):
    gateway = _State(running=True)
    written = mate_pending_writer.written

    async def reserved_while_written(state, generation):
        assert THREAD in state._slots_under_construction
        assert members_thread._thread_open(state, THREAD)
        return await written(state, generation)

    monkeypatch.setattr(mate_pending_writer, "written", reserved_while_written)

    assert await _adopt(gateway, monkeypatch)
    assert THREAD not in gateway._slots_under_construction


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["false", "raise"])
async def test_the_hand_over_reservation_is_released_on_failure(
    woken, monkeypatch, outcome  # noqa: F811
):
    gateway = _State(running=True)

    async def fail_hand_over(state, key):
        assert key in state._slots_under_construction
        if outcome == "raise":
            raise RuntimeError("write failed")
        return False

    monkeypatch.setattr(wakes, "hand_over_thread", fail_hand_over)

    if outcome == "raise":
        with pytest.raises(RuntimeError, match="write failed"):
            await _adopt(gateway, monkeypatch)
    else:
        assert not await _adopt(gateway, monkeypatch)
    assert THREAD not in gateway._slots_under_construction


@pytest.mark.asyncio
async def test_a_worker_the_old_thread_starts_before_its_close_ends_is_fenced(
    woken, monkeypatch  # noqa: F811
):
    # The deleted Bot's thread is still open when the adopt starts, so it can start a
    # worker until the close has taken it off the slot table.
    gateway = _State(running=True)

    async def close_slot(state, slot, key):
        await asyncio.sleep(0)
        state._slots["chat-w5"] = SimpleNamespace(key="chat-w5", _created_by=THREAD)
        state._slots.pop(key)

    assert await _adopt(gateway, monkeypatch, close_slot)
    _report(gateway, worker="chat-w5", reply="old work")
    await _settle()

    assert not wakes._pending(gateway).get(THREAD)


@pytest.mark.asyncio
async def test_a_worker_held_by_a_close_in_flight_is_fenced(woken, monkeypatch):  # noqa: F811
    gateway = _State(running=True)
    worker = SimpleNamespace(key="chat-w7", _created_by=THREAD, _unconfirmed_creator="")

    with close_in_flight(gateway, worker.key, worker):
        assert await _adopt(gateway, monkeypatch)
    _report(gateway, worker=worker.key, reply="old work")
    await _settle()

    assert not wakes._pending(gateway).get(THREAD)


@pytest.mark.asyncio
async def test_a_restored_worker_whose_creator_is_confirmed_after_the_adopt_is_fenced(
    woken, monkeypatch  # noqa: F811
):
    # A restart restored the deleted Bot's worker before the session tree confirmed its
    # creator; the confirmation lands after the adopt.
    gateway = _State(running=True)
    worker = SimpleNamespace(
        key="chat-w6", _created_by=UNVERIFIED_CREATOR, _unconfirmed_creator=THREAD
    )
    gateway._slots[worker.key] = worker

    assert await _adopt(gateway, monkeypatch)
    worker._created_by, worker._unconfirmed_creator = THREAD, ""
    _report(gateway, worker="chat-w6", reply="old work")
    await _settle()

    assert not wakes._pending(gateway).get(THREAD)


@pytest.mark.asyncio
async def test_a_fenced_worker_stays_fenced_after_a_restart(woken, monkeypatch):  # noqa: F811
    # The restart restores the deleted Bot's worker still naming the thread as its
    # creator, and a resume of its interrupted turn ends with a report.
    gateway = _State(running=True)
    gateway._slots["chat-w5"] = SimpleNamespace(key="chat-w5", _created_by=THREAD)
    assert await _adopt(gateway, monkeypatch)
    await _settle()

    restarted = await _restart(running=True)
    _report(restarted, worker="chat-w5", reply="old work")
    await _settle()

    assert not wakes._pending(restarted).get(THREAD)


@pytest.mark.asyncio
async def test_a_fenced_workers_report_before_the_read_back_is_dropped(
    woken, monkeypatch  # noqa: F811
):
    # The worker's turn ends after the restart but before the writer has read the record,
    # so the fence is not known yet when the report is recorded.
    gateway = _State(running=True)
    gateway._slots["chat-w5"] = SimpleNamespace(key="chat-w5", _created_by=THREAD)
    assert await _adopt(gateway, monkeypatch)
    await _settle()

    restarted = _State(running=True)
    _report(restarted, worker="chat-w5", reply="old work")
    _report(restarted, worker="chat-w2", reply="new work")
    await wakes.restore_pending_reports(restarted)
    await _settle()

    assert list(wakes._pending(restarted)[THREAD]) == ["chat-w2"]
    assert list(_kept()[THREAD]) == ["chat-w2"]


@pytest.mark.asyncio
async def test_a_fence_lifted_before_the_read_back_stays_lifted(woken, monkeypatch):  # noqa: F811
    # The adopting thread sends to the worker after the restart but before the writer has
    # read the record, so the fence the send lifts is not known yet.
    gateway = _State(running=True)
    gateway._slots["chat-w5"] = SimpleNamespace(key="chat-w5", _created_by=THREAD)
    assert await _adopt(gateway, monkeypatch)
    await _settle()

    restarted = _State(running=True)
    wakes.lift_fence(restarted, "chat-w5")
    await wakes.restore_pending_reports(restarted)
    await _settle()

    again = await _restart(running=True)
    _report(again, worker="chat-w5", reply="new work")
    await _settle()

    assert list(wakes._pending(again)[THREAD]) == ["chat-w5"]
    assert "chat-w5" not in store.load_record(store.record_path())[1]


@pytest.mark.asyncio
async def test_an_accepted_send_keeps_its_fence_lift_before_returning(
    woken, tmp_path, monkeypatch  # noqa: F811
):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_utils import slot_history_key

    store.save(store.record_path(), {}, ["chat-w5"])
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    worker = state.get_or_create_slot("chat-w5")
    worker._created_by = caller.key

    async def _fake_run_chat(_state, slot, prompt):
        return None

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat)

    result = await sc.send_to_target(
        state,
        caller_session_key=slot_history_key(caller),
        target=worker.key,
        message="continue the new work",
    )

    assert result["ok"] is True
    assert "chat-w5" not in store.load_record(store.record_path())[1]


@pytest.mark.asyncio
async def test_a_lift_before_the_read_back_still_drops_another_fenced_workers_report(
    woken, monkeypatch  # noqa: F811
):
    # One fenced worker is lifted and another reports, both before the read-back.
    gateway = _State(running=True)
    gateway._slots["chat-w5"] = SimpleNamespace(key="chat-w5", _created_by=THREAD)
    gateway._slots["chat-w6"] = SimpleNamespace(key="chat-w6", _created_by=THREAD)
    assert await _adopt(gateway, monkeypatch)
    await _settle()

    restarted = _State(running=True)
    wakes.lift_fence(restarted, "chat-w5")
    _report(restarted, worker="chat-w6", reply="old work")
    await wakes.restore_pending_reports(restarted)
    await _settle()

    assert not wakes._pending(restarted).get(THREAD)
    assert not _kept().get(THREAD)


@pytest.mark.asyncio
async def test_an_accepted_send_says_when_its_fence_lift_was_not_kept(
    woken, tmp_path, monkeypatch  # noqa: F811
):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_utils import slot_history_key

    store.save(store.record_path(), {}, ["chat-w5"])
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    worker = state.get_or_create_slot("chat-w5")
    worker._created_by = caller.key

    async def _fake_run_chat(_state, slot, prompt):
        return None

    async def _not_written(_state, _generation):
        return False

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat)
    monkeypatch.setattr(mate_pending_writer, "written", _not_written)

    result = await sc.send_to_target(
        state,
        caller_session_key=slot_history_key(caller),
        target=worker.key,
        message="continue the new work",
    )

    assert result["ok"] is True
    assert result["fence_lift_unconfirmed"] is True


@pytest.mark.asyncio
async def test_a_send_in_flight_across_a_hand_over_keeps_the_new_fence(
    woken, tmp_path, monkeypatch  # noqa: F811
):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard import session_deliver
    from kiro_crew.dashboard.chat_utils import slot_history_key

    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    worker = state.get_or_create_slot("chat-w5")
    worker._created_by = caller.key

    async def _handed_over_while_delivering(_state, *_args, **_kwargs):
        # The old Bot's thread is adopted while its send is still being delivered.
        await wakes.hand_over_thread(_state, caller.key)
        return session_deliver.DELIVERED_TURN

    monkeypatch.setattr(session_deliver, "deliver", _handed_over_while_delivering)

    result = await sc.send_to_target(
        state,
        caller_session_key=slot_history_key(caller),
        target=worker.key,
        message="continue the old work",
    )

    assert result["ok"] is True
    assert "chat-w5" in wakes._fenced_workers(state)
    assert "chat-w5" in store.load_record(store.record_path())[1]


@pytest.mark.asyncio
async def test_a_send_cancelled_while_its_lift_is_written_keeps_its_audit_row(
    woken, tmp_path, monkeypatch  # noqa: F811
):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.testing.wait import async_wait_until

    store.save(store.record_path(), {}, ["chat-w5"])
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    worker = state.get_or_create_slot("chat-w5")
    worker._created_by = caller.key

    async def _fake_run_chat(_state, slot, prompt):
        return None

    async def _never_written(_state, _generation):
        await asyncio.Event().wait()

    rows: list[str] = []
    real_audit = sc._audit

    def _recorded(**kwargs):
        rows.append(kwargs["outcome"])
        return real_audit(**kwargs)

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat)
    monkeypatch.setattr(mate_pending_writer, "written", _never_written)
    monkeypatch.setattr(sc, "_audit", _recorded)

    send = asyncio.create_task(
        sc.send_to_target(
            state,
            caller_session_key=slot_history_key(caller),
            target=worker.key,
            message="continue the new work",
        )
    )
    await async_wait_until(lambda: "allowed" in rows)
    send.cancel()
    with pytest.raises(asyncio.CancelledError):
        await send


@pytest.mark.asyncio
async def test_a_repeat_lift_before_the_read_back_waits_on_the_same_write(
    woken,  # noqa: F811
):
    state = _State(running=True)

    first = wakes.lift_fence(state, "chat-w5")
    again = wakes.lift_fence(state, "chat-w5")

    assert first is not None
    assert again == first


def test_the_fence_has_its_own_space_beside_the_report_cap(tmp_path, monkeypatch):
    path = tmp_path / "pending.json"
    entry = {**_KEPT, "turns": 1, "unusable": {}}
    pending = {THREAD: {"chat-w9": entry}}
    monkeypatch.setattr(store, "_MAX_BYTES", len(store._serialized(pending).encode("utf-8")))

    assert store.fits(pending)
    assert store.save(path, pending, ["chat-w5"])
    assert store.load_record(path) == (pending, {"chat-w5"})


@pytest.mark.asyncio
async def test_a_hand_over_whose_fence_does_not_fit_the_record_is_refused(
    woken, monkeypatch  # noqa: F811
):
    # Keys past the bound still fence in memory, but they would not outlive a restart,
    # so the hand-over is not acknowledged.
    state = _State(running=True)
    state._slots["chat-w1"] = SimpleNamespace(key="chat-w1", _created_by=THREAD)
    state._slots["chat-w2"] = SimpleNamespace(key="chat-w2", _created_by=THREAD)
    state._slots["long-worker-key"] = SimpleNamespace(key="long-worker-key", _created_by=THREAD)
    monkeypatch.setattr(store, "MAX_FENCED_KEYS", 1, raising=False)
    monkeypatch.setattr(store, "MAX_FENCE_KEY_CHARS", 8, raising=False)

    assert not await wakes.hand_over_thread(state, THREAD)
    await _settle()

    assert wakes._fenced_workers(state) == {"chat-w1", "chat-w2", "long-worker-key"}
    assert store.load_record(store.record_path())[1] == {"chat-w1"}


@pytest.mark.asyncio
async def test_a_refused_hand_over_retried_once_the_fence_has_room_goes_through(
    woken, monkeypatch  # noqa: F811
):
    state = _State(running=True)
    state._slots["chat-other"] = SimpleNamespace(key="chat-other", _created_by="chat-old-bot")
    state._slots["chat-w2"] = SimpleNamespace(key="chat-w2", _created_by=THREAD)
    monkeypatch.setattr(store, "MAX_FENCED_KEYS", 1, raising=False)
    assert await wakes.hand_over_thread(state, "chat-old-bot")
    assert not await wakes.hand_over_thread(state, THREAD)

    wakes.lift_fence(state, "chat-other")

    assert await wakes.hand_over_thread(state, THREAD)
    await _settle()
    assert store.load_record(store.record_path())[1] == {"chat-w2"}


@pytest.mark.asyncio
async def test_a_lift_whose_write_landed_keeps_no_record_of_it(woken):  # noqa: F811
    state = _State(running=True)
    state._slots["chat-w5"] = SimpleNamespace(key="chat-w5", _created_by=THREAD)
    assert await wakes.hand_over_thread(state, THREAD)
    await _settle()

    generation = wakes.lift_fence(state, "chat-w5")

    assert generation is not None
    assert await mate_pending_writer.written(state, generation)
    assert "chat-w5" not in wakes._lift_generations(state)


@pytest.mark.asyncio
async def test_a_report_admitted_before_fence_read_back_still_reaches_disk(
    woken, monkeypatch  # noqa: F811
):
    store.save(store.record_path(), {}, ["chat-w5"])
    state = _State(running=True)
    _report(state, worker="chat-w2", reply="new work")
    snapshot = mate_pending_writer._copy(wakes._pending(state))
    monkeypatch.setattr(store, "_MAX_BYTES", len(store._serialized(snapshot).encode("utf-8")))

    await _settle()

    reports, fenced = store.load_record(store.record_path())
    assert list(reports[THREAD]) == ["chat-w2"]
    assert fenced == {"chat-w5"}


@pytest.mark.asyncio
async def test_a_lift_before_the_read_back_is_written_with_no_report(
    woken, monkeypatch  # noqa: F811
):
    # Nothing else changes after the read-back, so only the lift itself can write the
    # record that a later restart reads.
    gateway = _State(running=True)
    gateway._slots["chat-w5"] = SimpleNamespace(key="chat-w5", _created_by=THREAD)
    assert await _adopt(gateway, monkeypatch)
    await _settle()

    restarted = _State(running=True)
    wakes.lift_fence(restarted, "chat-w5")
    await wakes.restore_pending_reports(restarted)
    await _settle()

    assert "chat-w5" not in store.load_record(store.record_path())[1]


@pytest.mark.asyncio
async def test_a_lifted_fence_stays_lifted_after_a_restart(woken, monkeypatch):  # noqa: F811
    gateway = _State(running=True)
    gateway._slots["chat-w5"] = SimpleNamespace(key="chat-w5", _created_by=THREAD)
    assert await _adopt(gateway, monkeypatch)
    await _settle()

    restarted = await _restart(running=True)
    wakes.lift_fence(restarted, "chat-w5")
    _report(restarted, worker="chat-w5", reply="new work")
    await _settle()

    assert list(wakes._pending(restarted)[THREAD]) == ["chat-w5"]
    again = await _restart(running=True)
    assert "chat-w5" not in wakes._fenced_workers(again)


@pytest.mark.asyncio
async def test_a_start_drops_the_kept_reports_of_a_bot_no_crew_claims(woken):  # noqa: F811
    # The roster (``woken``) holds alpha and beta; gamma was deleted with no gateway up.
    _keep(THREAD, "member-gamma")

    await wakes.restore_pending_reports(_State())
    await _settle()

    assert [(key, "deploy finished" in prompt) for key, prompt, _ in woken] == [(THREAD, True)]
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_start_takes_a_removed_bots_kept_reports_off_the_disk(woken):  # noqa: F811
    # Nothing else changes the record, so a Bot made again under the slug before the
    # next start would find them there.
    _keep("member-gamma")

    await wakes.restore_pending_reports(_State())
    await _settle()

    assert woken == []
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_start_keeps_every_kept_report_when_the_roster_is_not_whole(
    woken, monkeypatch  # noqa: F811
):
    monkeypatch.setattr("kiro_crew.member_roster.roster_slugs", lambda: ({}, False))
    _keep("member-gamma")

    await wakes.restore_pending_reports(_State())
    await _settle()

    assert woken == []
    assert list(_kept()) == ["member-gamma"]
