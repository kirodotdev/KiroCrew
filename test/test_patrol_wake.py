"""A conductor patrol wake handed over in process (``channel_host.patrol_wake``).

The hand-over delivers through the patrol's own turn starter, so these cases pin what
it adds around it: the row must still be the default patrol of the wake's dashboard
board and ledger, no hold may apply, the row must not have moved since the charge, and
the turn must not have run already; the checks run again at the turn's last gate; and a
wake counts as delivered only once the chat is saved and the model took it. The last
cases compare the turn a handed wake starts with the one today's fire starts, byte for
byte, and pin that the switch's keeper is the one module that hands a wake over.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from kiro_crew import conductor_patrol, ledger_wake
from kiro_crew.autonudge import NudgeLoop
from kiro_crew.channel_host import patrol_wake as pw
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.owed_tabs import ChatStillLoading
from kiro_crew.monitoring.models import (
    MONITOR_STATE_VERSION,
    MonitorDispatchResult,
    MonitorState,
)
from kiro_crew.slack import gateway as gw

BOARD = "chat-conductor"
BRIEFS = "[work-ledger wake] item=it_1 status=done"
CHARGED = 2_000_000_000.0
E = pw.Evidence


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


def _patrol(**fields) -> NudgeLoop:
    loop = NudgeLoop(
        id="loop-patrol",
        slot_key=BOARD,
        message=conductor_patrol.PATROL_MESSAGE,
        idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
        monitor=MonitorState(
            kind=conductor_patrol.PATROL_WATCH,
            target=BOARD,
            objective="review_ready",
            created_ts=1_000.0,
            version=MONITOR_STATE_VERSION,
        ),
        gate=True,
        default_patrol=True,
    )
    loop.cycle_count = 2
    loop.last_fire_ts = 1_999_999_000.0
    for name, value in fields.items():
        setattr(loop, name, value)
    return loop


def _wake(loop: NudgeLoop, **fields) -> pw.PatrolWake:
    values = {
        "board": BOARD,
        "loop_id": loop.id,
        "briefs": BRIEFS,
        "charged_at": CHARGED,
        "fingerprint": pw.Fingerprint.of(loop),
    }
    values.update(fields)
    return pw.PatrolWake(**values)


def _iso(epoch: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _row(cycle: int, ts: float, *, loop_id: str = "loop-patrol", state: str | None = None):
    meta: dict = {"nudge": {"cycle": cycle, "loop_id": loop_id}}
    if state is not None:
        meta["steerState"] = state
    return {"role": "nudge", "content": "x", "ts": _iso(ts), "meta": meta}


def _entry(cycle: int = 3, *, content: str = "WAKE", loop_id: str = "loop-patrol"):
    return {
        "id": "q1",
        "content": content,
        "meta": {"automation_steer": {"cycle": cycle, "loop_id": loop_id}},
    }


class _Mark:
    """An in-memory sent mark: *ok* False fails every write; *on_write* runs during it."""

    def __init__(self, *, ok: bool = True, on_write=None, marked=()):
        self.marked = set(marked)
        self.ok = ok
        self.on_write = on_write
        self.writes = 0

    async def write(self, wake):
        self.writes += 1
        if self.on_write is not None:
            self.on_write()
        if not self.ok:
            return False
        self.marked.add(wake.loop_id)
        return True

    async def clear(self, wake):
        self.marked.discard(wake.loop_id)

    async def is_set(self, wake):
        return wake.loop_id in self.marked


# ── what the chat shows of the turn ───────────────────────────────────────


class TestEvidence:
    def test_a_row_written_after_the_charge_is_the_wakes_turn(self):
        wake = _wake(_patrol())
        assert pw.evidence([_row(3, CHARGED + 5)], [], wake) is E.RAN

    def test_a_reset_count_does_not_make_a_new_wake_a_duplicate(self):
        """Cycle 3 delivered, the count reset to 0 (``mutations.py``), and a later wake
        at cycle 3 again: the old row is older than this wake's charge."""
        wake = _wake(_patrol())
        assert pw.evidence([_row(3, CHARGED - 3_600)], [], wake) is E.NONE

    def test_another_loops_row_or_an_unreadable_stamp_is_not_this_wakes(self):
        wake = _wake(_patrol())
        bad = _row(3, CHARGED + 5)
        bad["ts"] = "not a time"
        assert pw.evidence([_row(3, CHARGED + 5, loop_id="other"), bad], [], wake) is E.NONE

    def test_a_steer_the_model_took_counts(self):
        wake = _wake(_patrol())
        assert pw.evidence([_row(3, CHARGED + 5, state="consumed")], [], wake) is E.RAN

    def test_a_steer_the_running_turn_still_holds_is_pending(self):
        wake = _wake(_patrol())
        rows = [_row(3, CHARGED + 5, state="written")]
        live = [{"cycle": 3, "loop_id": "loop-patrol", "generation": 0}]
        assert pw.evidence(rows, [], wake, live_steers=live) is E.PENDING

    def test_a_written_steer_a_restart_left_with_no_turn_is_sent_again(self):
        wake = _wake(_patrol())
        assert pw.evidence([_row(3, CHARGED + 5, state="written")], [], wake) is E.NONE

    def test_a_requeued_steer_counts_by_its_runnable_queue_entry_alone(self):
        """Teardown can queue a steer before any row exists for it."""
        wake = _wake(_patrol())
        assert pw.evidence([], [_entry()], wake) is E.RAN

    def test_a_queue_entry_that_cannot_drain_does_not_count(self):
        wake = _wake(_patrol())
        assert pw.evidence([], [_entry(content="")], wake) is E.NONE
        assert pw.evidence([], [{"content": "x", "meta": "not a dict"}], wake) is E.NONE

    def test_a_requeued_steer_whose_queue_was_lost_is_sent_again(self):
        wake = _wake(_patrol())
        assert pw.evidence([_row(3, CHARGED + 5, state="requeued")], [], wake) is E.NONE

    def test_the_drained_turn_of_a_requeued_steer_counts_by_itself(self):
        wake = _wake(_patrol())
        rows = [_row(3, CHARGED + 5, state="superseded"), _row(3, CHARGED + 9)]
        assert pw.evidence(rows, [], wake) is E.RAN


def _log(rows, meta=({}, True), *, rows_raise=None, meta_raise=None):
    log = MagicMock()
    if rows_raise is not None:
        log.read_messages_chained_tail.side_effect = rows_raise
    else:
        log.read_messages_chained_tail.return_value = rows
    if meta_raise is not None:
        log.get_metadata_status.side_effect = meta_raise
    else:
        log.get_metadata_status.return_value = meta
    return log


def _reader(log, slot=None):
    return SimpleNamespace(
        dashboard_state=SimpleNamespace(get_slot=lambda _k: slot, conversation_log=log)
    )


class TestTheSavedHistoryIsRead:
    @pytest.mark.asyncio
    async def test_a_turn_only_the_saved_history_shows_is_found(self):
        """A restart empties the slot's memory; the saved rows still name the turn."""
        log = _log([_row(3, CHARGED + 5)])
        assert await pw.seen(_reader(log), _wake(_patrol())) is E.RAN
        assert log.read_messages_chained_tail.call_args.args[0] == f"dashboard:{BOARD}"

    @pytest.mark.asyncio
    async def test_the_saved_queue_is_read_as_a_restart_restores_it(self):
        log = _log([], ({"queued_prompts": [_entry()]}, True))
        assert await pw.seen(_reader(log), _wake(_patrol())) is E.RAN
        emptied = _log([], ({"queued_prompts": [_entry(content="")]}, True))
        assert await pw.seen(_reader(emptied), _wake(_patrol())) is E.NONE

    @pytest.mark.asyncio
    async def test_rows_still_count_when_only_the_queue_cannot_be_read(self):
        log = _log([_row(3, CHARGED + 5)], meta_raise=OSError("torn"))
        assert await pw.seen(_reader(log), _wake(_patrol())) is E.RAN
        unreadable = _log([_row(3, CHARGED + 5)], (None, False))
        assert await pw.seen(_reader(unreadable), _wake(_patrol())) is E.RAN

    @pytest.mark.asyncio
    async def test_a_history_that_cannot_be_read_sends_again(self):
        log = _log([], rows_raise=OSError("gone"))
        assert await pw.seen(_reader(log), _wake(_patrol())) is E.NONE

    @pytest.mark.asyncio
    async def test_the_memory_check_never_loads_a_window_and_never_settles(self):
        """``messages`` on a sidebar slot loads its window on the event loop. What only
        memory shows holds the wake pending: disk alone settles it."""

        class _Slot:
            _queue: list = []
            _steer_automation: dict = {}

            @property
            def messages(self):
                raise AssertionError("the window was loaded on the event loop")

            def loaded_messages(self):
                return [_row(3, CHARGED + 5)]

        assert await pw.seen(_reader(_log([]), _Slot()), _wake(_patrol())) is E.PENDING


# ── the hand-over around the fire ─────────────────────────────────────────


def _handing(loop: NudgeLoop, result=MonitorDispatchResult.DISPATCHED, *, after=None):
    """An orchestrator double whose fire answers *result*; *after* is the row read back
    after the fire (default: the same loop)."""
    reads = [loop]
    service = SimpleNamespace(get_by_id=lambda _id: reads[-1])

    async def _fire(_loop, **_kwargs):
        if after is not None:
            reads.append(after)
        return result

    return SimpleNamespace(
        autonudge_svc=service,
        dashboard_state=SimpleNamespace(get_slot=lambda _k: None),
        _fire_dashboard_nudge=AsyncMock(side_effect=_fire),
    )


class TestRights:
    @pytest.mark.asyncio
    async def test_a_row_edited_on_disk_is_refused_and_audited(self):
        loop = _patrol(message="do something else")
        orch = _handing(loop)
        audit = MagicMock()
        with patch("kiro_crew.sel.sel", return_value=audit):
            assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.REFUSED
        orch._fire_dashboard_nudge.assert_not_awaited()
        assert audit.log_tool_invocation.call_args.kwargs["outcome"] == "denied"

    @pytest.mark.asyncio
    async def test_a_loop_that_is_not_the_default_patrol_is_refused(self):
        loop = _patrol(default_patrol=False)
        orch = _handing(loop)
        assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.REFUSED
        orch._fire_dashboard_nudge.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_board_of_another_chat_is_refused(self):
        loop = _patrol()
        orch = _handing(loop)
        assert await pw.hand(orch, _wake(loop, board="chat-other"), _Mark()) is pw.Outcome.REFUSED
        orch._fire_dashboard_nudge.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_patrol_watching_another_boards_ledger_is_refused(self):
        """The fixed text and watch kind, but another board's ledger as its target: its
        ``[needs you]`` list would name that board's items."""
        loop = _patrol()
        loop.monitor.target = "chat-other"
        orch = _handing(loop)
        assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.REFUSED
        orch._fire_dashboard_nudge.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_channel_bound_patrol_is_not_handed_to_the_dashboard_fire(self):
        """The dashboard fire removes a loop it cannot restore a tab for."""
        loop = _patrol(slot_key="slack:C1:1700000000.000100")
        loop.monitor.target = loop.slot_key
        orch = _handing(loop)
        wake = _wake(loop, board=loop.slot_key)
        assert await pw.hand(orch, wake, _Mark()) is pw.Outcome.REFUSED
        orch._fire_dashboard_nudge.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_stopped_or_gone_loop_ends(self):
        loop = _patrol(active=False)
        assert await pw.hand(_handing(loop), _wake(loop), _Mark()) is pw.Outcome.ENDED
        gone = SimpleNamespace(
            autonudge_svc=SimpleNamespace(get_by_id=lambda _id: None),
            _fire_dashboard_nudge=AsyncMock(),
        )
        assert await pw.hand(gone, _wake(loop), _Mark()) is pw.Outcome.ENDED


class TestHolds:
    @pytest.mark.asyncio
    async def test_an_approval_hold_keeps_the_wake_and_fires_nothing(self):
        loop = _patrol(approval_stalled=True)
        orch = _handing(loop)
        assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.KEEP
        orch._fire_dashboard_nudge.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_service_closing_for_shutdown_keeps_the_wake(self):
        loop = _patrol()
        orch = _handing(loop)
        orch.autonudge_svc.accepting_mutations = False
        assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.KEEP
        orch._fire_dashboard_nudge.assert_not_awaited()


class TestTheRowMovedSinceTheCharge:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("moved", [{"cycle_count": 3}, {"last_fire_ts": 1_999_999_900.0}])
    async def test_a_delivered_turn_on_either_engine_makes_it_stale(self, moved):
        loop = _patrol()
        wake = _wake(loop)
        for name, value in moved.items():
            setattr(loop, name, value)
        orch = _handing(loop)
        assert await pw.hand(orch, wake, _Mark()) is pw.Outcome.STALE
        orch._fire_dashboard_nudge.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_consumed_marker_alone_makes_it_stale(self):
        """The old gate consumes the in-flight marker and counts a fallback in one write,
        even when the fallback turn it fires is refused and moves nothing else."""
        loop = _patrol()
        wake = _wake(loop)
        loop.monitor.gate_fallbacks += 1
        assert await pw.hand(_handing(loop), wake, _Mark()) is pw.Outcome.STALE

    @pytest.mark.asyncio
    async def test_the_downgrade_and_back_sequence_drops_the_old_entry(self):
        """Switch on, a kill with an entry waiting, a downgrade whose engine consumes the
        marker and fires, sets the marker again and is killed, then an upgrade with the
        switch on: the waiting entry does not match its row, so it is not re-sent."""
        loop = _patrol()
        waiting = _wake(loop)
        loop.monitor.gate_fallbacks += 1
        loop.cycle_count += 1
        loop.last_fire_ts += 300.0
        loop.monitor.poll_in_flight = True
        orch = _handing(loop)
        assert await pw.hand(orch, waiting, _Mark()) is pw.Outcome.STALE
        orch._fire_dashboard_nudge.assert_not_awaited()


class TestWhatTheFireAnswerMeans:
    @staticmethod
    def _after(*evidence):
        return patch.object(pw, "seen", AsyncMock(side_effect=list(evidence)))

    @pytest.mark.asyncio
    async def test_a_started_turn_saved_to_disk_is_delivered(self):
        loop = _patrol()
        orch = _handing(loop)
        audit = MagicMock()
        with (
            patch("kiro_crew.sel.sel", return_value=audit),
            self._after(E.NONE, E.RAN),
            patch.object(pw, "_saved_now", AsyncMock(return_value=True)),
        ):
            assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.DELIVERED
        orch._fire_dashboard_nudge.assert_awaited_once_with(
            loop, briefs=BRIEFS, last_gate=ANY, still_may=ANY
        )
        row = audit.log_tool_invocation.call_args.kwargs
        assert row["outcome"] == "allowed" and row["metadata"]["loop_id"] == loop.id
        assert BRIEFS not in repr(row), "the audit row holds ids only"

    @pytest.mark.asyncio
    async def test_a_started_turn_the_save_did_not_reach_is_pending(self):
        """Persist before publish: the sender settles only what is on disk, and its
        memory and mark keep it from being sent again."""
        loop = _patrol()
        with (
            self._after(E.NONE),
            patch.object(pw, "_saved_now", AsyncMock(return_value=False)),
        ):
            assert await pw.hand(_handing(loop), _wake(loop), _Mark()) is pw.Outcome.PENDING

    @pytest.mark.asyncio
    async def test_a_steer_the_model_has_not_taken_is_pending(self):
        loop = _patrol()
        with (
            self._after(E.NONE, E.PENDING),
            patch.object(pw, "_saved_now", AsyncMock(return_value=True)),
        ):
            assert await pw.hand(_handing(loop), _wake(loop), _Mark()) is pw.Outcome.PENDING

    @pytest.mark.asyncio
    async def test_a_pending_steer_is_neither_sent_again_nor_settled(self):
        loop = _patrol()
        orch = _handing(loop)
        with self._after(E.PENDING):
            assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.PENDING
        orch._fire_dashboard_nudge.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_busy_keeps_the_wake(self):
        loop = _patrol()
        with self._after(E.NONE):
            orch = _handing(loop, MonitorDispatchResult.BUSY)
            assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.KEEP

    @pytest.mark.asyncio
    async def test_a_chat_still_loading_keeps_the_wake(self):
        loop = _patrol()
        orch = _handing(loop)
        orch._fire_dashboard_nudge = AsyncMock(side_effect=ChatStillLoading())
        with self._after(E.NONE):
            assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.KEEP

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("after", "outcome"),
        [
            ({"active": False}, pw.Outcome.ENDED),
            ({"approval_stalled": True}, pw.Outcome.KEEP),
            ({"cycle_count": 3}, pw.Outcome.STALE),
        ],
    )
    async def test_unavailable_reads_the_row_again(self, after, outcome):
        loop = _patrol()
        orch = _handing(loop, MonitorDispatchResult.UNAVAILABLE, after=_patrol(**after))
        with self._after(E.NONE):
            assert await pw.hand(orch, _wake(loop), _Mark()) is outcome

    @pytest.mark.asyncio
    async def test_unavailable_with_the_loop_live_is_refused_not_retried(self):
        loop = _patrol()
        with self._after(E.NONE):
            orch = _handing(loop, MonitorDispatchResult.UNAVAILABLE)
            assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.REFUSED

    @pytest.mark.asyncio
    async def test_a_turn_that_already_ran_is_a_duplicate_and_fires_nothing(self):
        loop = _patrol()
        orch = _handing(loop)
        with self._after(E.RAN):
            assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.DUPLICATE
        orch._fire_dashboard_nudge.assert_not_awaited()


# ── the real fire, handed a wake ──────────────────────────────────────────


def _orchestrator(loop: NudgeLoop, service_briefs: str) -> gw.GatewayOrchestrator:
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    orch.dashboard_state = SimpleNamespace(
        get_slot=MagicMock(return_value=None),
        push_slots_update=MagicMock(),
        _background_tasks=set(),
        run_background_turn=MagicMock(side_effect=lambda _slot, coro: coro),
        _slots={},
        _restricted_keys=set(),
        sessions=None,
    )
    orch.autonudge_svc = MagicMock()
    orch.autonudge_svc.remove = AsyncMock()
    orch.autonudge_svc.accepting_mutations = True
    orch.autonudge_svc.get_by_id = MagicMock(return_value=loop)
    orch.autonudge_svc.pending_wake_briefs = MagicMock(return_value=service_briefs)
    orch._session_tasks = {}
    return orch


def _slot(*, running: bool = False) -> MagicMock:
    slot = MagicMock()
    slot.key = BOARD
    slot.running = running
    slot._queue = []
    slot.messages = []
    slot.loaded_messages = MagicMock(return_value=[])
    slot._steer_automation = {}
    slot._turn_row = None
    slot.is_closing = False
    slot.mode = ""
    slot.memory_mode = "persistent"
    slot._last_turn_structural_terminal = False
    slot._last_turn_structural_terminal_loop_id = ""
    slot._last_turn_structural_terminal_loop_gen = 0
    slot._last_turn_model_refused_loop_id = ""
    slot.window_pending = False
    return slot


def _running_spawn():
    tasks: list[asyncio.Task] = []

    def _spawn(state, slot, coro, **kwargs):
        task = asyncio.ensure_future(coro)
        tasks.append(task)
        return task

    _spawn.tasks = tasks  # type: ignore[attr-defined]
    return _spawn


def _turn_recorder(*, accept: bool = True):
    """A ``_run_chat`` stand-in that records its prompt, asks the completion hook's last
    gate, and accepts the turn the way the runner does right before provider entry."""
    prompts: list[str] = []

    async def _run_chat(state, slot, text, **kwargs):
        prompts.append(text)
        hook = kwargs.get("monitor_completion")
        if hook is not None and not await hook.authorize():
            return
        if accept and hook is not None and hook.acceptance_callback is not None:
            hook.acceptance_callback()

    _run_chat.prompts = prompts  # type: ignore[attr-defined]
    return _run_chat


async def _fire(orch, loop, slot, **kwargs):
    spawn = _running_spawn()
    run_chat = _turn_recorder(accept=kwargs.pop("accept", True))
    with (
        patch.object(gw, "spawn_guarded_turn", spawn),
        patch("kiro_crew.dashboard.chat._run_chat", new=run_chat),
        patch.object(gw, "compose_nudge_body", AsyncMock(return_value=loop.message)),
        patch.object(orch, "_work_ledger_needs_you", AsyncMock(return_value="")),
    ):
        result = await orch._fire_dashboard_nudge(loop, **kwargs)
        for task in spawn.tasks:
            await task
    rows = [call for call in slot.append.call_args_list if call.args[0] == "nudge"]
    return result, rows, run_chat.prompts


def _handed(orch, slot):
    slot.append = MagicMock(side_effect=lambda *a, **k: {"role": a[0], "content": a[1], **k})
    orch.dashboard_state.get_slot = MagicMock(return_value=slot)


class TestTheTurnIsTodays:
    @pytest.mark.asyncio
    async def test_the_handed_turn_and_todays_turn_are_the_same(self):
        """Same row, same text, same cycle header, same meta, from both engines."""
        loop = _patrol()
        old_orch = _orchestrator(loop, BRIEFS)
        old_slot = _slot()
        old_orch.dashboard_state.get_slot = MagicMock(return_value=old_slot)
        old, old_rows, old_prompts = await _fire(old_orch, loop, old_slot)

        new_orch = _orchestrator(loop, "")
        new_slot = _slot()
        new_orch.dashboard_state.get_slot = MagicMock(return_value=new_slot)
        new, new_rows, new_prompts = await _fire(
            new_orch, loop, new_slot, briefs=BRIEFS, last_gate=AsyncMock(return_value=True)
        )

        assert old is True and new is MonitorDispatchResult.DISPATCHED
        assert old_prompts == new_prompts and len(new_prompts) == 1
        assert ledger_wake.wake_turn_text(BRIEFS) in new_prompts[0]
        assert new_prompts[0].count(f"[auto-nudge cycle {loop.cycle_count + 1}]") == 1
        assert [(r.args, r.kwargs) for r in old_rows] == [(r.args, r.kwargs) for r in new_rows]
        assert new_rows[0].kwargs["meta"]["nudge"] == {"cycle": 3, "loop_id": loop.id}

    @pytest.mark.asyncio
    async def test_the_handed_row_opens_its_turn(self):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot()
        _handed(orch, slot)
        result, _rows, _ = await _fire(
            orch, loop, slot, briefs=BRIEFS, last_gate=AsyncMock(return_value=True)
        )
        assert result is MonitorDispatchResult.DISPATCHED
        assert slot._turn_row is not None and slot._turn_row["role"] == "nudge"
        assert slot._wake_starting_task is None

    @pytest.mark.asyncio
    async def test_a_stop_at_the_last_gate_starts_no_turn(self):
        """A stop or hold that lands while the turn waits holds it at the last gate."""
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot()
        _handed(orch, slot)
        result, rows, _ = await _fire(
            orch, loop, slot, briefs=BRIEFS, last_gate=AsyncMock(return_value=False)
        )
        assert result is MonitorDispatchResult.BUSY
        assert rows == [], "a row names a turn that ran"

    @pytest.mark.asyncio
    async def test_a_turn_that_never_starts_keeps_the_wake(self):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        result, rows, _ = await _fire(orch, loop, slot, briefs=BRIEFS, accept=False)
        assert result is MonitorDispatchResult.BUSY
        assert rows == []

    @pytest.mark.asyncio
    async def test_a_turn_held_behind_the_background_cap_keeps_the_wake(self):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)

        async def _timed_out(_slot, coro):
            coro.close()
            raise TimeoutError

        orch.dashboard_state.run_background_turn = _timed_out
        result, rows, _ = await _fire(orch, loop, slot, briefs=BRIEFS)
        assert result is MonitorDispatchResult.BUSY
        assert rows == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", ["steered", "requeued"])
    async def test_a_busy_conductor_is_steered(self, outcome):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        steer = AsyncMock(return_value=outcome)
        with (
            patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer),
            patch("kiro_crew.dashboard.session_control.containment_meta", return_value={}),
        ):
            result = await orch._fire_dashboard_nudge(
                loop, briefs=BRIEFS, last_gate=AsyncMock(return_value=True)
            )
        assert result is MonitorDispatchResult.DISPATCHED
        assert steer.await_args.args[2] == ledger_wake.wake_turn_text(BRIEFS)

    @pytest.mark.asyncio
    async def test_a_wake_no_longer_owed_is_not_steered(self):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        steer = AsyncMock(return_value="steered")
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            result = await orch._fire_dashboard_nudge(
                loop, briefs=BRIEFS, last_gate=AsyncMock(return_value=False)
            )
        assert result is MonitorDispatchResult.UNAVAILABLE
        steer.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_floor_on_a_busy_conductor_is_not_steered(self):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        steer = AsyncMock(return_value="steered")
        with patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steer):
            assert await orch._fire_dashboard_nudge(loop, briefs="") is MonitorDispatchResult.BUSY
        steer.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "guard",
        [
            {
                "_last_turn_structural_terminal": True,
                "_last_turn_structural_terminal_loop_id": "loop-patrol",
            },
            {"_last_turn_model_refused_loop_id": "loop-patrol"},
        ],
    )
    async def test_a_fire_guard_that_stops_the_loop_ends_the_wake(self, guard):
        loop = _patrol()
        stopped = _patrol(active=False)
        orch = _orchestrator(loop, "")
        slot = _slot()
        for name, value in guard.items():
            setattr(slot, name, value)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        orch.autonudge_svc.update = AsyncMock(return_value=stopped)
        reads = [loop]
        orch.autonudge_svc.get_by_id = MagicMock(side_effect=lambda _id: reads[-1])

        async def _stop(*args, **kwargs):
            reads.append(stopped)
            return stopped

        orch.autonudge_svc.update = AsyncMock(side_effect=_stop)
        with (
            patch.object(orch, "_notify_nudge_expired", MagicMock()),
            patch.object(pw, "seen", AsyncMock(return_value=E.NONE)),
        ):
            assert await pw.hand(orch, _wake(loop), _Mark()) is pw.Outcome.ENDED
        assert orch.autonudge_svc.update.await_args.kwargs["active"] is False


class TestTheKillPoints:
    """A kill is a lost slot memory: the saved chat and the sent mark decide."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("saved", "queue", "marked", "outcome"),
        [
            # A kill before the mark keeps the charge: it is sent.
            ([], [], False, pw.Outcome.DELIVERED),
            # A kill after the mark and before the row: never sent again.
            ([], [], True, pw.Outcome.MARKED_UNSEEN),
            # The row saved: the turn ran.
            ([_row(3, CHARGED + 5)], [], True, pw.Outcome.DUPLICATE),
            # Steered: a written steer the model never took, then one it took.
            ([_row(3, CHARGED + 5, state="written")], [], True, pw.Outcome.MARKED_UNSEEN),
            ([_row(3, CHARGED + 5, state="consumed")], [], True, pw.Outcome.DUPLICATE),
            # Requeued: the queue saved with the row, then lost.
            ([_row(3, CHARGED + 5, state="requeued")], [_entry()], True, pw.Outcome.DUPLICATE),
            ([_row(3, CHARGED + 5, state="requeued")], [], True, pw.Outcome.MARKED_UNSEEN),
        ],
    )
    async def test_a_marked_charge_is_never_sent_twice(self, saved, queue, marked, outcome):
        loop = _patrol()
        orch = _handing(loop)
        orch.dashboard_state = _reader(
            _log(saved, ({"queued_prompts": queue}, True))
        ).dashboard_state
        mark = _Mark(marked={loop.id} if marked else ())
        orch._fire_dashboard_nudge = _gated(MonitorDispatchResult.DISPATCHED)
        real_seen = pw.seen
        reads = []

        async def _seen(o, w):
            # After the fire the saved chat holds the new row, as a real save would.
            reads.append(w)
            if len(reads) > 1:
                return E.RAN
            return await real_seen(o, w)

        with (
            patch.object(pw, "_saved_now", AsyncMock(return_value=True)),
            patch.object(pw, "seen", _seen),
        ):
            got = await pw.hand(orch, _wake(loop), mark)
        assert got is outcome
        assert len(reads) == (2 if outcome is pw.Outcome.DELIVERED else 1)


def _gated(result_after_gate, *, accepted: bool = True):
    """A fire double that awaits the hand-over's last gate as the real fire does: a
    refused gate starts nothing (busy); past it, *accepted* False is a refusal after the
    gate (the gateway closing, a Stop, any return before the model)."""

    async def _fire(_loop, *, briefs, last_gate, still_may):
        if not await last_gate():
            return MonitorDispatchResult.BUSY
        if not accepted:
            return MonitorDispatchResult.BUSY
        return result_after_gate

    return AsyncMock(side_effect=_fire)


class TestTheSentMark:
    @pytest.mark.asyncio
    async def test_a_failed_mark_write_sends_nothing_and_keeps_the_charge(self):
        loop = _patrol()
        orch = _handing(loop)
        orch._fire_dashboard_nudge = _gated(MonitorDispatchResult.DISPATCHED)
        mark = _Mark(ok=False)
        with patch.object(pw, "seen", AsyncMock(return_value=E.NONE)):
            assert await pw.hand(orch, _wake(loop), mark) is pw.Outcome.KEEP
        assert mark.writes == 1 and not mark.marked

    @pytest.mark.asyncio
    async def test_a_stop_during_the_mark_write_sends_nothing_and_leaves_no_mark(self):
        loop = _patrol()
        orch = _handing(loop)
        orch._fire_dashboard_nudge = _gated(MonitorDispatchResult.DISPATCHED)
        mark = _Mark(on_write=lambda: setattr(loop, "active", False))
        with patch.object(pw, "seen", AsyncMock(return_value=E.NONE)):
            outcome = await pw.hand(orch, _wake(loop), mark)
        assert outcome is pw.Outcome.KEEP
        assert not mark.marked, "the mark written before the stop was taken back"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("refusal", ["gateway_closing", "stop_while_preparing", "other"])
    async def test_a_refusal_after_the_gate_clears_the_mark(self, refusal):
        loop = _patrol()
        orch = _handing(loop)
        orch._fire_dashboard_nudge = _gated(MonitorDispatchResult.DISPATCHED, accepted=False)
        mark = _Mark()
        with patch.object(pw, "seen", AsyncMock(return_value=E.NONE)):
            assert await pw.hand(orch, _wake(loop), mark) is pw.Outcome.KEEP
        assert mark.writes == 1 and not mark.marked

    @pytest.mark.asyncio
    async def test_a_sent_turn_keeps_its_mark(self):
        loop = _patrol()
        orch = _handing(loop)
        orch._fire_dashboard_nudge = _gated(MonitorDispatchResult.DISPATCHED)
        mark = _Mark()
        with (
            patch.object(pw, "seen", AsyncMock(side_effect=[E.NONE, E.RAN])),
            patch.object(pw, "_saved_now", AsyncMock(return_value=True)),
        ):
            assert await pw.hand(orch, _wake(loop), mark) is pw.Outcome.DELIVERED
        assert mark.marked == {loop.id}

    @pytest.mark.asyncio
    async def test_a_marked_charge_is_not_fired(self):
        loop = _patrol()
        orch = _handing(loop)
        with patch.object(pw, "seen", AsyncMock(return_value=E.NONE)):
            got = await pw.hand(orch, _wake(loop), _Mark(marked={loop.id}))
        assert got is pw.Outcome.MARKED_UNSEEN
        orch._fire_dashboard_nudge.assert_not_awaited()


class TestTheMarkOnTheRealFire:
    """The real fire's idle and steer routes, handed a wake under a mark."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("accepted", [True, False])
    async def test_the_idle_route_writes_the_mark_at_its_last_gate(self, accepted):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot()
        _handed(orch, slot)
        mark = _Mark()
        spawn = _running_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=_turn_recorder(accept=accepted)),
            patch.object(gw, "compose_nudge_body", AsyncMock(return_value=loop.message)),
            patch.object(orch, "_work_ledger_needs_you", AsyncMock(return_value="")),
            patch.object(pw, "_saved_now", AsyncMock(return_value=True)),
            patch.object(pw, "seen", AsyncMock(side_effect=[E.NONE, E.RAN])),
        ):
            outcome = await pw.hand(orch, _wake(loop), mark)
            for task in spawn.tasks:
                await task
        assert mark.writes == 1
        if accepted:
            assert outcome is pw.Outcome.DELIVERED and mark.marked == {loop.id}
        else:
            assert outcome is pw.Outcome.KEEP and not mark.marked

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("steer", "marked"), [("steered", True), ("unavailable", False)])
    async def test_the_steer_route_takes_the_same_mark(self, steer, marked):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        mark = _Mark()
        steered = AsyncMock(return_value=steer)
        with (
            patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steered),
            patch("kiro_crew.dashboard.session_control.containment_meta", return_value={}),
            patch.object(pw, "_saved_now", AsyncMock(return_value=True)),
            patch.object(pw, "seen", AsyncMock(side_effect=[E.NONE, E.PENDING])),
        ):
            outcome = await pw.hand(orch, _wake(loop), mark)
        assert mark.writes == 1
        assert steered.await_args.kwargs["still_may"] is not None
        assert (loop.id in mark.marked) is marked
        assert outcome is (pw.Outcome.PENDING if marked else pw.Outcome.KEEP)

    @pytest.mark.asyncio
    async def test_a_row_owing_its_final_turn_still_takes_the_mark(self):
        """The owed-final-turn path is the handed wake's path too: no way around the gate."""
        loop = _patrol()
        loop.monitor.terminal_pending = "all-closed"
        orch = _orchestrator(loop, "")
        slot = _slot()
        _handed(orch, slot)
        mark = _Mark()
        spawn = _running_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=_turn_recorder(accept=True)),
            patch.object(gw, "compose_nudge_body", AsyncMock(return_value=loop.message)),
            patch.object(orch, "_work_ledger_needs_you", AsyncMock(return_value="")),
            patch.object(pw, "_saved_now", AsyncMock(return_value=True)),
            patch.object(pw, "seen", AsyncMock(side_effect=[E.NONE, E.RAN])),
        ):
            outcome = await pw.hand(orch, _wake(loop), mark)
            for task in spawn.tasks:
                await task
        assert mark.writes == 1 and mark.marked == {loop.id}
        assert outcome is pw.Outcome.DELIVERED

    @pytest.mark.asyncio
    async def test_a_failed_mark_write_on_the_steer_route_keeps_the_charge(self):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        steered = AsyncMock(return_value="steered")
        with (
            patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", steered),
            patch.object(pw, "seen", AsyncMock(return_value=E.NONE)),
        ):
            outcome = await pw.hand(orch, _wake(loop), _Mark(ok=False))
        assert outcome is pw.Outcome.KEEP, "a store that failed once is tried again"
        steered.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_stop_while_the_steer_waits_sends_nothing(self):
        """The steer asks the live check after its own waits, right before it sends."""
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        mark = _Mark()

        async def _steer(*args, still_may=None, **kwargs):
            loop.active = False  # the operator stops the patrol during the wait
            return "steered" if still_may is None or still_may() else "unavailable"

        with (
            patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", _steer),
            patch("kiro_crew.dashboard.session_control.containment_meta", return_value={}),
            patch.object(pw, "seen", AsyncMock(return_value=E.NONE)),
        ):
            outcome = await pw.hand(orch, _wake(loop), mark)
        assert outcome is pw.Outcome.KEEP and not mark.marked, "nothing was sent"


def test_only_the_keeper_hands_a_patrol_wake_over():
    """The one sender is ``channel_host.patrol_keep``, which a gateway gets only with
    ``channel_servers.patrol_wake_outbox`` on (``test_patrol_keep.py``)."""
    import ast

    root = Path(pw.__file__).resolve().parents[1]
    users = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.name == "patrol_wake.py" or "patrol_wake" not in text:
            continue
        tree = ast.parse(text)
        for node in ast.walk(tree):
            names = (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else (
                    [f"{node.module}.{alias.name}" for alias in node.names]
                    if isinstance(node, ast.ImportFrom) and node.module
                    else []
                )
            )
            if any(name.endswith("patrol_wake") or ".patrol_wake." in name for name in names):
                users.append(path.relative_to(root).as_posix())
    assert sorted(set(users)) == ["channel_host/patrol_keep.py"], users


# ── every route to the model, against the mark's four rules ───────────────

ROUTES = ("idle", "idle_final_turn_owed", "steer", "requeued_steer")


class _LoggedMark(_Mark):
    def __init__(self, log, **kwargs):
        super().__init__(**kwargs)
        self.log = log

    async def write(self, wake):
        self.log.append("write-start")
        landed = await super().write(wake)
        self.log.append("write-end")
        return landed


async def _run_route(route: str, mark, log, *, refuse: bool = False):
    """Hand one wake over *route* on the real fire. *refuse* makes the route refuse
    after the gate: the runner returns before the model, or the steer is not taken."""
    loop = _patrol()
    if route == "idle_final_turn_owed":
        loop.monitor.terminal_pending = "all-closed"
    orch = _orchestrator(loop, "")
    running = route in ("steer", "requeued_steer")
    slot = _slot(running=running)
    _handed(orch, slot)
    real_check = pw._check

    def _logged_check(service, wake):
        log.append("check")
        return real_check(service, wake)

    async def _run_chat(state, slot_, text, **kwargs):
        hook = kwargs.get("monitor_completion")
        if hook is not None and not await hook.authorize():
            return
        if not refuse:
            log.append("model")
            hook.acceptance_callback()

    async def _steer(*args, still_may=None, **kwargs):
        if refuse or (still_may is not None and not still_may()):
            return "unavailable"
        log.append("model")
        return "steered" if route == "steer" else "requeued"

    spawn = _running_spawn()
    with (
        patch.object(pw, "_check", _logged_check),
        patch.object(gw, "spawn_guarded_turn", spawn),
        patch("kiro_crew.dashboard.chat._run_chat", new=_run_chat),
        patch("kiro_crew.dashboard.chat_delivery.steer_into_running_turn", _steer),
        patch("kiro_crew.dashboard.session_control.containment_meta", return_value={}),
        patch.object(gw, "compose_nudge_body", AsyncMock(return_value=loop.message)),
        patch.object(orch, "_work_ledger_needs_you", AsyncMock(return_value="")),
        patch.object(pw, "_saved_now", AsyncMock(return_value=True)),
        patch.object(pw, "seen", AsyncMock(side_effect=[E.NONE, E.RAN])),
    ):
        outcome = await pw.hand(orch, _wake(loop), mark)
        for task in spawn.tasks:
            await task
    return loop, outcome


class TestEveryRouteToTheModel:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ROUTES)
    async def test_the_mark_lands_first_and_the_live_check_is_last(self, route):
        log: list[str] = []
        mark = _LoggedMark(log)
        loop, outcome = await _run_route(route, mark, log)
        assert outcome is pw.Outcome.DELIVERED and mark.marked == {loop.id}
        model = log.index("model")
        assert log.index("write-start") < log.index("write-end") < model
        checks = [i for i, event in enumerate(log) if event == "check"]
        assert any(log.index("write-end") < i < model for i in checks), log
        assert "write-start" not in log[log.index("write-end") + 1 : model], log

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ROUTES)
    async def test_a_refusal_after_the_gate_clears_the_mark(self, route):
        log: list[str] = []
        mark = _LoggedMark(log)
        _loop, outcome = await _run_route(route, mark, log, refuse=True)
        assert "model" not in log
        assert mark.writes == 1 and not mark.marked
        assert outcome is pw.Outcome.KEEP

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ROUTES)
    @pytest.mark.parametrize("failure", ["returns_false", "raises"])
    async def test_a_failed_write_sends_nothing_and_keeps_the_charge(self, route, failure):
        log: list[str] = []
        mark = _LoggedMark(log, ok=False)
        if failure == "raises":

            async def _boom(wake):
                raise OSError("disk full")

            mark.write = _boom
        _loop, outcome = await _run_route(route, mark, log)
        assert "model" not in log
        assert outcome is pw.Outcome.KEEP and not mark.marked

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ROUTES)
    async def test_a_failed_write_on_a_row_that_ended_answers_ended(self, route):
        log: list[str] = []
        holder = {}

        def _stop():
            holder["loop"].active = False

        mark = _LoggedMark(log, ok=False, on_write=_stop)
        real_patrol = _patrol

        def _patrol_and_keep(**fields):
            loop = real_patrol(**fields)
            holder.setdefault("loop", loop)
            return loop

        with patch(f"{__name__}._patrol", _patrol_and_keep):
            _loop, outcome = await _run_route(route, mark, log)
        assert outcome is pw.Outcome.ENDED and "model" not in log


class TestRoutesThatNeverReachTheGate:
    @pytest.mark.asyncio
    async def test_a_floor_on_a_busy_conductor_writes_no_mark(self):
        loop = _patrol()
        orch = _orchestrator(loop, "")
        slot = _slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        mark = _Mark()
        with patch.object(pw, "seen", AsyncMock(return_value=E.NONE)):
            outcome = await pw.hand(orch, _wake(loop, briefs=""), mark)
        assert outcome is pw.Outcome.KEEP and mark.writes == 0

    @pytest.mark.asyncio
    async def test_a_chat_still_loading_writes_no_mark(self):
        loop = _patrol()
        orch = _handing(loop)
        orch._fire_dashboard_nudge = AsyncMock(side_effect=ChatStillLoading())
        mark = _Mark()
        with patch.object(pw, "seen", AsyncMock(return_value=E.NONE)):
            assert await pw.hand(orch, _wake(loop), mark) is pw.Outcome.KEEP
        assert mark.writes == 0
