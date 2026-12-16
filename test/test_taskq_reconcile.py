"""Reconcile-first boot and the legacy import: nothing lost, nothing revived."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from overload_fakes import Clock
from overload_fakes import task_record as _rec

from kiro_crew import taskq
from kiro_crew.taskq import migrate, model, waits
from kiro_crew.taskq.reconcile import reconcile_on_boot
from kiro_crew.taskq.store import TaskStore, TaskStoreUnavailable


def _crash_and_reopen(path: Path, clock: Clock) -> TaskStore:
    """A new incarnation over the same file, as a restarted gateway sees it."""
    return TaskStore(path, clock=clock, network_fs=False).open()


@pytest.fixture
def clock() -> Clock:
    return Clock(9000.0)


def _seed_crash_scenario(path: Path, clock: Clock) -> dict[str, int]:
    """Rows at every point a crash can hit; returns generations by id."""
    s = TaskStore(path, clock=clock, network_fs=False).open()
    gens: dict[str, int] = {}
    s.accept(
        [
            _rec("queued_only"),
            _rec("admitted_lost", side_effect_class=model.SIDE_EFFECT_NONE),
            _rec("running_unknown"),  # default class unknown
            _rec("running_idem", side_effect_class=model.SIDE_EFFECT_IDEMPOTENT_KEY),
            _rec("done_before_ack"),
            _rec("cancelled_before_crash"),
            _rec("was_cancelled_while_running"),
            _rec("tr", kind=model.KIND_TASKRUNNER_STEP, side_effect_class=model.SIDE_EFFECT_NONE),
        ]
    )
    for tid in (
        "admitted_lost",
        "running_unknown",
        "running_idem",
        "done_before_ack",
        "was_cancelled_while_running",
        "tr",
    ):
        gens[tid] = s.claim(tid).generation
    for tid in ("running_unknown", "running_idem", "done_before_ack", "tr"):
        s.transition(tid, model.STARTING, generation=gens[tid])
        s.transition(tid, model.RUNNING, generation=gens[tid])
    s.transition(
        "was_cancelled_while_running",
        model.STARTING,
        generation=gens["was_cancelled_while_running"],
    )
    s.cancel("was_cancelled_while_running", reason="user_stop")
    s.cancel("cancelled_before_crash", reason="user_stop")
    # "done_before_ack": the result artifact exists but the done write never landed
    s.close()  # crash
    return gens


def test_reconcile_settles_every_lost_owner_row_by_class(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "t.db"
    _seed_crash_scenario(path, clock)
    clock.t += 100

    def probe(rec: model.TaskRecord) -> str | None:
        return model.DONE if rec.id == "done_before_ack" else None

    s = _crash_and_reopen(path, clock)
    try:
        report = reconcile_on_boot(s, artifact_probe=probe)
        assert report.examined == 5  # 4 subagent active + taskrunner; queued/cancelled untouched
        assert report.settled_done == 1
        assert report.unknown_side_effect == 1
        assert report.requeued == 1  # admitted_lost: claimed, never started
        assert report.recovering == 1  # running_idem (idempotent_key)
        assert report.awaiting_adapter == 1
        assert report.errors == []

        assert s.state_of("queued_only") == model.QUEUED
        assert s.state_of("done_before_ack") == model.DONE
        assert s.state_of("running_unknown") == model.UNKNOWN_SIDE_EFFECT
        assert s.state_of("admitted_lost") == model.QUEUED
        assert s.state_of("running_idem") == model.RECOVERING
        assert s.state_of("tr") == model.RUNNING  # no adapter: state kept, lease dropped
        assert s.get("tr").lease_owner is None
        assert [e.kind for e in s.events("tr")][-1] == "awaiting_adapter"
        # recovering rows are re-dispatchable after their backoff
        rec = s.get("running_idem")
        assert rec.lease_owner is None
        assert rec.next_run_at == clock.t + model.recovery_backoff_secs(rec.attempts)
        clock.t += 200
        assert s.claim("running_idem") is not None
        assert s.claim("admitted_lost") is not None
    finally:
        s.close()


@pytest.mark.parametrize(
    ("side_effect_class", "settled"),
    [
        (model.SIDE_EFFECT_UNKNOWN, model.UNKNOWN_SIDE_EFFECT),
        (model.SIDE_EFFECT_NONE, model.RECOVERING),
        (model.SIDE_EFFECT_IDEMPOTENT_KEY, model.RECOVERING),
    ],
)
def test_a_row_killed_in_starting_with_no_run_settles_by_its_class(
    tmp_path: Path, clock: Clock, side_effect_class: str, settled: str
) -> None:
    """A process killed after a claimer's ``admitted -> starting`` write and
    before any run registered leaves the row ``starting`` with nothing on disk.
    Boot reconcile settles it by side-effect class, exactly as a run cut off
    before its first stream event: ``unknown`` is parked and never re-run, a
    replay-safe class is recovered and spends one lost-owner recovery."""
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("killed_in_starting", side_effect_class=side_effect_class)])
    claim = s.claim("killed_in_starting")
    assert claim is not None
    assert s.transition("killed_in_starting", model.STARTING, generation=claim.generation)
    s.close()  # killed before registration
    clock.t += 100

    s = _crash_and_reopen(path, clock)
    try:
        report = reconcile_on_boot(s, artifact_probe=lambda _rec: None)
        assert report.examined == 1 and report.errors == []
        assert s.state_of("killed_in_starting") == settled
        assert s.get("killed_in_starting").lease_owner is None
        if settled == model.RECOVERING:
            assert s.lost_owner_recoveries("killed_in_starting") == 1
            clock.t += 1000  # past the recovery backoff
            assert s.claim("killed_in_starting") is not None
        else:
            clock.t += 1000
            assert s.claim("killed_in_starting") is None, "a parked row is never re-run"
    finally:
        s.close()


def test_a_row_that_takes_its_owner_down_every_run_fails_once_its_recoveries_are_spent(
    tmp_path: Path, clock: Clock
) -> None:
    """Each boot that finds the row's owner dead grants one recovery, up to the
    recovery schedule's ``max_attempts``; the next lost owner ends the row
    ``failed`` with the reason, so a run that kills its gateway cannot restart
    it forever."""
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("crashes_owner", side_effect_class=model.SIDE_EFFECT_NONE)])
    s.close()
    limit = model._RECOVERY_SCHEDULE.max_attempts
    runs = 0
    for _ in range(limit + 6):
        s = _crash_and_reopen(path, clock)
        reconcile_on_boot(s)
        clock.t += 1000  # past the longest recovery backoff
        claim = s.claim("crashes_owner")
        if claim is None:
            s.close()
            break
        runs += 1
        s.transition("crashes_owner", model.STARTING, generation=claim.generation)
        s.transition("crashes_owner", model.RUNNING, generation=claim.generation)
        s.close()  # the run takes its gateway down with it
    s = _crash_and_reopen(path, clock)
    try:
        rec = s.get("crashes_owner")
        assert rec is not None
        assert (runs, rec.state) == (limit + 1, model.FAILED)
        last = s.events("crashes_owner")[-1]
        assert last.kind == "transition"
        assert last.data["to"] == model.FAILED
        assert last.data["reconciled"] == "lost_owner_limit"
        assert last.data["lost_owner_recoveries"] == limit
        assert "gateway" in last.data["error"]
        # A settled row stays settled on the next boot.
        assert reconcile_on_boot(s).examined == 0
    finally:
        s.close()


def test_the_recovery_limit_counts_lost_owners_not_dispatches(tmp_path: Path, clock: Clock) -> None:
    """A row re-claimed many times for other reasons (a retry_wait re-dispatch)
    still gets its lost-owner recovery: ``attempts`` counts dispatches, the
    limit counts recoveries."""
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("busy", side_effect_class=model.SIDE_EFFECT_IDEMPOTENT_KEY)])
    for _ in range(model._RECOVERY_SCHEDULE.max_attempts + 3):
        claim = s.claim("busy")
        assert claim is not None
        s.transition("busy", model.STARTING, generation=claim.generation)
        s.transition("busy", model.RUNNING, generation=claim.generation)
        s.transition("busy", model.RETRY_WAIT, generation=claim.generation)
        s.transition("busy", model.QUEUED, generation=claim.generation)
    claim = s.claim("busy")
    assert claim is not None
    s.transition("busy", model.STARTING, generation=claim.generation)
    s.transition("busy", model.RUNNING, generation=claim.generation)
    s.close()  # crash
    s = _crash_and_reopen(path, clock)
    try:
        report = reconcile_on_boot(s)
        assert report.recovering == 1
        assert s.state_of("busy") == model.RECOVERING
    finally:
        s.close()


def test_cancelled_never_revives_after_reconcile(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "t.db"
    _seed_crash_scenario(path, clock)

    def probe(rec: model.TaskRecord) -> str | None:
        return model.DONE  # even a probe that says "done" cannot revive a cancel

    s = _crash_and_reopen(path, clock)
    try:
        reconcile_on_boot(s, artifact_probe=probe)
        assert s.state_of("cancelled_before_crash") == model.CANCELLED
        assert s.state_of("was_cancelled_while_running") == model.CANCELLED
        assert s.claim("cancelled_before_crash") is None
        assert s.claim("was_cancelled_while_running") is None
        assert s.fetch_dispatchable(model.KIND_SUBAGENT, limit=100) == [s.get("queued_only")]
    finally:
        s.close()


def test_terminal_states_never_regress_across_restart(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("ok"), _rec("bad")])
    for tid, terminal in (("ok", model.DONE), ("bad", model.FAILED)):
        g = s.claim(tid).generation
        s.transition(tid, model.STARTING, generation=g)
        s.transition(tid, model.RUNNING, generation=g)
        s.finish(tid, terminal, generation=g)
    s.close()
    s = _crash_and_reopen(path, clock)
    try:
        report = reconcile_on_boot(s, artifact_probe=lambda r: model.FAILED)
        assert report.examined == 0
        assert s.state_of("ok") == model.DONE and s.state_of("bad") == model.FAILED
    finally:
        s.close()


def test_reconcile_is_idempotent_and_ignores_live_rows(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "t.db"
    _seed_crash_scenario(path, clock)
    s = _crash_and_reopen(path, clock)
    try:
        first = reconcile_on_boot(s)
        assert first.changed > 0
        # this incarnation now dispatches a row: it is live and must be left alone
        clock.t += 1000
        live = s.claim("queued_only")
        assert live is not None
        second = reconcile_on_boot(s)
        assert second.changed == 0
        assert s.state_of("queued_only") == model.ADMITTED
    finally:
        s.close()


def test_probe_tombstone_maps_to_failed_and_cancelled(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("f"), _rec("c")])
    for tid in ("f", "c"):
        g = s.claim(tid).generation
        s.transition(tid, model.STARTING, generation=g)
    s.close()
    verdicts = {"f": model.FAILED, "c": model.CANCELLED}
    s = _crash_and_reopen(path, clock)
    try:
        report = reconcile_on_boot(s, artifact_probe=lambda r: verdicts[r.id])
        assert report.settled_failed == 1 and report.settled_cancelled == 1
        assert s.state_of("f") == model.FAILED and s.state_of("c") == model.CANCELLED
    finally:
        s.close()


def test_a_parent_end_or_stage_cancel_tombstone_settles_the_row_cancelled(
    tmp_path: Path, clock: Clock
) -> None:
    """The reap writes `parent_end` / `stage_cancel` as deliberate stops.

    Reconciliation reads the tombstone cause through
    ``tombstone_terminal_state`` and must settle such a row CANCELLED like a
    user stop -- an unmapped cause would leave a deliberately ended run to be
    recovered on the next boot.
    """
    from kiro_crew.subagent_manager.admission.types import tombstone_terminal_state

    assert tombstone_terminal_state("parent_end") == model.CANCELLED
    assert tombstone_terminal_state("stage_cancel") == model.CANCELLED

    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("pe"), _rec("sc")])
    for tid in ("pe", "sc"):
        g = s.claim(tid).generation
        s.transition(tid, model.STARTING, generation=g)
    s.close()
    causes = {"pe": "parent_end", "sc": "stage_cancel"}
    s = _crash_and_reopen(path, clock)
    try:
        report = reconcile_on_boot(
            s, artifact_probe=lambda r: tombstone_terminal_state(causes[r.id])
        )
        assert report.settled_cancelled == 2
        assert s.state_of("pe") == model.CANCELLED and s.state_of("sc") == model.CANCELLED
    finally:
        s.close()


# ── an unleased retry_wait row whose current attempt was stopped ──────────────


@pytest.mark.parametrize(
    "redispatch, names_attempt, expected",
    [
        # The reported shape: the stop names the attempt the row's latest claim
        # began, so the row is cancelled and its parent slot is free again.
        (False, True, model.CANCELLED),
        # Claimed and started again after that stop: the tombstone is the
        # earlier attempt's, and the attempt now parked recorded no ending.
        (True, True, model.RETRY_WAIT),
        # A tombstone that names no attempt cannot be placed, so nothing is written.
        (False, False, model.RETRY_WAIT),
    ],
)
def test_an_unleased_retry_wait_row_is_cancelled_only_on_its_current_attempts_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
    redispatch: bool,
    names_attempt: bool,
    expected: str,
) -> None:
    """A start the claimer took and gave back (``starting -> retry_wait``, no
    lease) whose run's tombstone already records a user stop. The run folder is
    the row id's, so a later attempt runs over an earlier attempt's tombstone:
    only a stop naming the attempt the latest ``claimed`` event began settles it."""
    import kiro_crew.subagent_persistence as sp
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    _write_json(tmp_path / "subagents" / "rw1" / "state.json", {"id": "rw1", "task": "t"})
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("rw1", session_key="parent-slot")])
    for attempt in range(2 if redispatch else 1):
        g = s.claim("rw1").generation
        s.transition("rw1", model.STARTING, generation=g)
        if attempt == 0:
            stop = {"cause": "user_stop", "outcome": "stopped"}
            if names_attempt:
                stop["taskq_attempt"] = g
            _write_json(sp._agent_dir("rw1") / "tombstone.json", stop)
        assert s.transition("rw1", model.RETRY_WAIT, generation=g, next_run_at=None)
    parked = s.get("rw1")
    s.close()
    clock.t += 6 * 3600

    s = _crash_and_reopen(path, clock)
    try:
        report = reconcile_on_boot(s, artifact_probe=_TaskqBridgeMixin.taskq_artifact_probe)
        assert report.errors == []
        row = s.get("rw1")
        assert row.state == expected
        pending = s.count_pending(model.KIND_SUBAGENT, session_key="parent-slot")
        if expected == model.CANCELLED:
            assert report.settled_cancelled == 1 and pending == 0
            assert s.claim("rw1") is None
        else:
            assert row.generation == parked.generation and pending == 1
    finally:
        s.close()


# ── legacy import ─────────────────────────────────────────────────────────────


def _write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def test_import_legacy_subagent_folders_and_taskrunner_paused_runs(
    tmp_path: Path, clock: Clock
) -> None:
    home = tmp_path / "home"
    sub = home / "subagents"
    _write_json(
        sub / "aaa11111" / "state.json",
        {
            "id": "aaa11111",
            "task": "old work",
            "agent": "kirocrew",
            "parent_session": "dash:1",
            "started": 8000.0,
            "max_turns": 7,
            "status": "running",
            "memory_store": "crew-x",
        },
    )
    _write_json(sub / "bbb22222" / "state.json", {"id": "bbb22222", "task": "done work"})
    _write_json(sub / "bbb22222" / "tombstone.json", {"cause": "delivered"})
    _write_json(sub / "ccc33333" / "state.json", {"id": "other-id", "task": "mismatch"})
    (sub / "ddd44444").mkdir()
    (sub / "ddd44444" / "state.json").write_text("{not json", encoding="utf-8")
    runs = home / "work" / "runs.json"
    _write_json(
        runs,
        [
            {
                "task_id": "run-1",
                "name": "n1",
                "status": "paused",
                "spec_path": "/spec.md",
                "auto_approve": True,
            },
            {"task_id": "run-2", "name": "n2", "status": "completed"},
            {"task_id": "run-3", "name": "n3", "status": "planned"},
        ],
    )
    s = TaskStore(tmp_path / "t.db", clock=clock, network_fs=False).open()
    try:
        report = migrate.import_legacy(
            s.insert_if_absent, subagents_dir=sub, taskrunner_runs_path=runs, now=clock.t
        )
        assert report.subagents_imported == 1
        assert report.taskrunner_imported == 1
        assert report.errors == []
        sub_row = s.get("aaa11111")
        assert sub_row is not None
        assert sub_row.state == model.RECOVERING
        assert sub_row.kind == model.KIND_SUBAGENT
        assert sub_row.session_key == "dash:1"
        assert (
            sub_row.params["task"] == "old work" and sub_row.params["_preassigned_id"] == "aaa11111"
        )
        assert sub_row.scope_ref == {"memory_store": "crew-x"}
        assert sub_row.side_effect_class == model.SIDE_EFFECT_UNKNOWN
        assert sub_row.created_at == 8000.0
        assert sub_row.result_ref == str(sub / "aaa11111")
        assert s.get("bbb22222") is None and s.get("ccc33333") is None and s.get("ddd44444") is None
        tr = s.get(f"{migrate.TASKRUNNER_ID_PREFIX}run-1")
        assert tr is not None and tr.kind == model.KIND_TASKRUNNER_STEP
        assert tr.state == model.RECOVERING
        assert tr.scope_ref == {"auto_approve": False}  # persisted bypass never restored
        assert s.get(f"{migrate.TASKRUNNER_ID_PREFIX}run-2") is None
        assert s.get(f"{migrate.TASKRUNNER_ID_PREFIX}run-3") is None
        # idempotent
        again = migrate.import_legacy(
            s.insert_if_absent, subagents_dir=sub, taskrunner_runs_path=runs, now=clock.t
        )
        assert again.imported == 0 and again.skipped_existing == 2
        assert s.count() == 2
    finally:
        s.close()


def test_one_unreadable_max_turns_does_not_cost_the_other_folders_their_rows(
    tmp_path: Path, clock: Clock
) -> None:
    sub = tmp_path / "home" / "subagents"
    _write_json(sub / "aaa11111" / "state.json", {"id": "aaa11111", "task": "a", "max_turns": 5})
    _write_json(
        sub / "bbb22222" / "state.json", {"id": "bbb22222", "task": "b", "max_turns": "lots"}
    )
    _write_json(sub / "ccc33333" / "state.json", {"id": "ccc33333", "task": "c"})
    s = TaskStore(tmp_path / "t.db", clock=clock, network_fs=False).open()
    try:
        report = migrate.import_legacy(
            s.insert_if_absent,
            subagents_dir=sub,
            taskrunner_runs_path=tmp_path / "nope.json",
            now=clock.t,
        )
        assert report.subagents_imported == 3, report
        bad = s.get("bbb22222")
        assert bad is not None and bad.params["max_turns"] == 0
        assert s.get("aaa11111").params["max_turns"] == 5  # type: ignore[union-attr]
    finally:
        s.close()


def test_an_unlimited_max_turns_imports_as_the_largest_cap_not_the_default(
    tmp_path: Path, clock: Clock
) -> None:
    from types import SimpleNamespace

    from kiro_crew.config.sections_limits import SUBAGENT_MAX_TURNS_CEILING
    from kiro_crew.subagent_manager.run_lifecycle import _effective_turn_limit_impl

    sub = tmp_path / "home" / "subagents"
    ids = ("aaa11111", "bbb22222", "ccc33333")
    for agent_id, raw in zip(ids, ("unlimited", " Infinite ", float("inf"))):
        _write_json(sub / agent_id / "state.json", {"id": agent_id, "task": "t", "max_turns": raw})
    s = TaskStore(tmp_path / "t.db", clock=clock, network_fs=False).open()
    try:
        migrate.import_legacy(
            s.insert_if_absent,
            subagents_dir=sub,
            taskrunner_runs_path=tmp_path / "nope.json",
            now=clock.t,
        )
        # 0 would mean "not set" and fall back to a configured default far lower
        # than what the run asked for; the runner must see the largest cap.
        coordinator = SimpleNamespace(_manager=SimpleNamespace(_default_turn_limit=30))
        for agent_id in ids:
            row = s.get(agent_id)
            assert row is not None
            info = SimpleNamespace(max_turns=row.params["max_turns"])
            limit = _effective_turn_limit_impl(coordinator, info)  # type: ignore[arg-type]
            assert limit == SUBAGENT_MAX_TURNS_CEILING, (agent_id, limit)
    finally:
        s.close()


def test_import_tolerates_missing_sources(tmp_path: Path, clock: Clock) -> None:
    s = TaskStore(tmp_path / "t.db", clock=clock, network_fs=False).open()
    try:
        report = migrate.import_legacy(
            s.insert_if_absent,
            subagents_dir=tmp_path / "nope",
            taskrunner_runs_path=tmp_path / "nope.json",
        )
        assert report.imported == 0 and report.errors == []
    finally:
        s.close()


def test_open_default_store_imports_then_reconciles(tmp_path: Path) -> None:
    """The boot sequence: an orphaned run folder becomes a row and is settled
    (class unknown, no tombstone -> unknown_side_effect) before any dispatch."""
    home = tmp_path / "home"
    _write_json(
        home / "subagents" / "orph0001" / "state.json",
        {"id": "orph0001", "task": "t", "started": 1.0},
    )
    s = taskq.open_default_store(home, window=8)
    try:
        assert s.path == home / "tasks" / "tasks.db"
        assert s.window == 8
        assert s.state_of("orph0001") == model.UNKNOWN_SIDE_EFFECT
        kinds = [e.kind for e in s.events("orph0001")]
        assert kinds[:2] == ["imported", "transition"]
    finally:
        s.close()
    # second boot: nothing to import, nothing to settle, row untouched
    s2 = taskq.open_default_store(home, window=8)
    try:
        assert s2.state_of("orph0001") == model.UNKNOWN_SIDE_EFFECT
        assert s2.count() == 1
    finally:
        s2.close()


def test_open_default_store_probe_marks_delivered_run_done(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _write_json(home / "subagents" / "run00001" / "state.json", {"id": "run00001", "task": "t"})
    s = TaskStore(home / "tasks" / "tasks.db", network_fs=False).open()
    s.accept([_rec("run00001")])
    g = s.claim("run00001").generation
    s.transition("run00001", model.STARTING, generation=g)
    s.close()  # crash before the run's terminal write
    _write_json(home / "subagents" / "run00001" / "tombstone.json", {"cause": "delivered"})

    def probe(rec: model.TaskRecord) -> str | None:
        return model.DONE if (home / "subagents" / rec.id / "tombstone.json").exists() else None

    s = taskq.open_default_store(home, artifact_probe=probe)
    try:
        assert s.state_of("run00001") == model.DONE
    finally:
        s.close()


# ── the boot sweeps settle every row they can reach ───────────────────────────
#
# ``open_default_store`` runs ``reconcile_on_boot`` and ``WaitLedger.rebuild``
# once each and keeps only the store, and the pump's repeated sweep reads wait
# DEADLINES alone -- so a parent these two do not wake, and an orphan they do not
# cancel, waits for the next restart. That makes the per-row isolation below the
# whole guarantee, not a nicety: an all-or-nothing pass loses every row behind
# the first refused write for the life of the process.


class _RefusingStore(TaskStore):
    """A real store whose named write is refused for named ids, as a transient
    write failure (full disk, read-only mount, a lock past ``busy_timeout``)
    raises it: one row's write fails, every other row's still commits."""

    def __init__(self, *a: object, refuse: dict[str, set[str]], **kw: object) -> None:
        super().__init__(*a, **kw)  # type: ignore[arg-type]
        self._refuse = refuse

    def _check(self, write: str, task_id: str) -> None:
        if task_id in self._refuse.get(write, ()):
            raise TaskStoreUnavailable(f"task {write} failed: disk I/O error")

    def transition(self, task_id: str, *a: object, **kw: object) -> bool:
        self._check("transition", task_id)
        return super().transition(task_id, *a, **kw)  # type: ignore[arg-type]

    def wake_wait(self, task_id: str, *a: object, **kw: object) -> "int | None":
        self._check("wake", task_id)
        return super().wake_wait(task_id, *a, **kw)  # type: ignore[arg-type]

    def cancel(self, task_id: str, *a: object, **kw: object) -> "int | None":
        self._check("cancel", task_id)
        return super().cancel(task_id, *a, **kw)  # type: ignore[arg-type]

    def latest_events(self, task_ids: object, *a: object, **kw: object) -> "dict":
        for task_id in task_ids:  # type: ignore[attr-defined]
            self._check("latest_events", task_id)
        return super().latest_events(task_ids, *a, **kw)  # type: ignore[arg-type]


def _seed_wait_scenario(path: Path, clock: Clock) -> None:
    """One deadline-passed dependency wait, one wakeable parent, one orphan."""
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept(
        [
            _rec("dep_overdue"),
            _rec("parent"),
            _rec("kid", parent_id="parent"),
            _rec("dead_parent"),
            _rec("orphan", parent_id="dead_parent"),
        ]
    )

    def _run(task_id: str) -> int:
        gen = s.claim(task_id).generation
        s.transition(task_id, model.STARTING, generation=gen)
        s.transition(task_id, model.RUNNING, generation=gen)
        return gen

    s.enter_wait(
        "dep_overdue",
        waits.WaitRecord.dependency(
            "github", since=clock.t - 100.0, deadline_at=clock.t - 1.0
        ).to_dict(),
        generation=_run("dep_overdue"),
    )
    s.enter_wait(
        "parent",
        waits.WaitRecord.children(["kid"], since=clock.t).to_dict(),
        generation=_run("parent"),
    )
    s.transition("kid", model.DONE, generation=_run("kid"))
    s.transition("dead_parent", model.FAILED, generation=_run("dead_parent"))
    s.close()  # crash: the parent's wake and the orphan's cancel died with it


def _reopen_refusing(path: Path, clock: Clock, **refuse: set[str]) -> "_RefusingStore":
    return _RefusingStore(path, clock=clock, network_fs=False, refuse=refuse).open()


def test_a_stopped_recovering_row_the_store_will_not_cancel_is_held_out_of_claims(
    tmp_path: Path, clock: Clock
) -> None:
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("stopped", side_effect_class=model.SIDE_EFFECT_IDEMPOTENT_KEY)])
    g = s.claim("stopped").generation
    s.transition("stopped", model.STARTING, generation=g)
    s.transition("stopped", model.RUNNING, generation=g)
    s.close()
    s = _crash_and_reopen(path, clock)
    reconcile_on_boot(s)
    assert s.state_of("stopped") == model.RECOVERING
    s.close()
    clock.t += 3600  # past the recovery backoff: claimable on its own
    s = _reopen_refusing(path, clock, cancel={"stopped"})
    try:
        report = reconcile_on_boot(s, artifact_probe=lambda r: "stopped")
        assert report.held == 1 and len(report.errors) == 1, report
        # The hold's own retry lands the stop, so the claim finds nothing to run.
        assert s.claim("stopped") is None
        assert s.state_of("stopped") == model.CANCELLED
        assert s.held_until_settled() == []
    finally:
        s.close()


def _park_stopped_subagent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, *, also: str = ""
) -> Path:
    """A ``retry_wait`` row (``rw1``) whose current attempt's tombstone records a user
    stop, crashed before its cancel landed; *also* seeds a plain queued sub-agent."""
    import kiro_crew.subagent_persistence as sp

    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    _write_json(tmp_path / "subagents" / "rw1" / "state.json", {"id": "rw1", "task": "t"})
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("rw1", session_key="parent-slot"), *([_rec(also)] if also else [])])
    g = s.claim("rw1").generation
    s.transition("rw1", model.STARTING, generation=g)
    stop = {"cause": "user_stop", "outcome": "stopped", "taskq_attempt": g}
    _write_json(sp._agent_dir("rw1") / "tombstone.json", stop)
    assert s.transition("rw1", model.RETRY_WAIT, generation=g, next_run_at=None)
    s.close()
    clock.t += 6 * 3600
    return path


def _subagent_probe(rec: model.TaskRecord, /, attempt: "int | None" = None) -> "str | None":
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    return _TaskqBridgeMixin.taskq_artifact_probe(rec, attempt=attempt)


def test_a_parked_stop_the_store_will_not_cancel_is_held_until_its_guarded_cancel_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    path = _park_stopped_subagent(tmp_path, monkeypatch, clock)
    s = _reopen_refusing(path, clock, cancel={"rw1"})
    try:
        report = reconcile_on_boot(s, artifact_probe=_subagent_probe)
        assert report.held == 1 and len(report.errors) == 1 and "rw1" in report.errors[0]
        assert s.held_until_settled() == ["rw1"]
        # While the store still refuses the cancel, the stopped run is never published.
        assert s.fetch_dispatchable(model.KIND_SUBAGENT, limit=10) == []
        assert s.claim("rw1") is None
        assert s.state_of("rw1") == model.RETRY_WAIT
        s._refuse = {}  # the store answers again
        assert s.fetch_dispatchable(model.KIND_SUBAGENT, limit=10) == []
        assert s.state_of("rw1") == model.CANCELLED
        assert s.held_until_settled() == []
    finally:
        s.close()


@pytest.mark.parametrize("parked_again", [False, True])
def test_a_held_parked_stop_releases_uncancelled_when_the_row_was_claimed_since(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, parked_again: bool
) -> None:
    """Another incarnation on the same file claims and starts the row while this
    one's hold waits: the hold's retry is the guarded cancel, so it lets go of a
    row that moved on -- running, or parked again under a later generation."""
    path = _park_stopped_subagent(tmp_path, monkeypatch, clock)
    s = _reopen_refusing(path, clock, cancel={"rw1"})
    other = _crash_and_reopen(path, clock)
    try:
        assert reconcile_on_boot(s, artifact_probe=_subagent_probe).held == 1
        g = other.claim("rw1").generation
        other.transition("rw1", model.STARTING, generation=g)
        other.transition("rw1", model.RUNNING, generation=g)
        if parked_again:
            assert other.transition("rw1", model.RETRY_WAIT, generation=g, next_run_at=None)
        moved_to = other.state_of("rw1")
        s._refuse = {}
        s.fetch_dispatchable(model.KIND_SUBAGENT, limit=10)
        assert s.held_until_settled() == []
        row = s.get("rw1")
        assert row.state == moved_to and row.generation == g
    finally:
        other.close()
        s.close()


@pytest.mark.parametrize("refused", ["cancel", "latest_events"])
def test_a_parked_stop_its_dependency_wake_requeued_is_still_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, refused: str
) -> None:
    """The dependency coordinator, rebuilt from the row's wait, wakes it
    (``retry_wait -> queued``, no claim) before a dispatch read retries the
    hold (a refused cancel) or re-runs the fenced pass (a refused attempt read)."""
    path = _park_stopped_subagent(tmp_path, monkeypatch, clock)
    s = _reopen_refusing(path, clock, **{refused: {"rw1"}})
    try:
        reconcile_on_boot(s, artifact_probe=_subagent_probe)
        s._refuse = {}
        g = s.get("rw1").generation
        assert s.transition("rw1", model.QUEUED, generation=g, next_run_at=clock.t)
        assert s.fetch_dispatchable(model.KIND_SUBAGENT, limit=10) == []
        assert s.state_of("rw1") == model.CANCELLED
        assert s.held_until_settled() == []
    finally:
        s.close()


def test_a_refused_attempt_read_fences_subagent_dispatch_until_the_pass_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    path = _park_stopped_subagent(tmp_path, monkeypatch, clock, also="plain")
    s = _reopen_refusing(path, clock, latest_events={"rw1"})
    try:
        report = reconcile_on_boot(s, artifact_probe=_subagent_probe)
        assert any("rw1" in e for e in report.errors) and report.held == 0
        assert s.fetch_dispatchable(model.KIND_SUBAGENT, limit=10) == []
        with pytest.raises(TaskStoreUnavailable, match="fenced"):
            s.claim("rw1")
        assert s.state_of("rw1") == model.RETRY_WAIT
        s._refuse = {}
        assert [r.id for r in s.fetch_dispatchable(model.KIND_SUBAGENT, limit=10)] == ["plain"]
        assert s.state_of("rw1") == model.CANCELLED
    finally:
        s.close()


def test_a_claim_whose_fence_rerun_holds_the_parked_stop_does_not_claim_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    path = _park_stopped_subagent(tmp_path, monkeypatch, clock)
    s = _reopen_refusing(path, clock, latest_events={"rw1"})
    try:
        reconcile_on_boot(s, artifact_probe=_subagent_probe)
        s._refuse = {"cancel": {"rw1"}}  # the read lands, the cancel does not
        assert s.claim("rw1") is None
        assert s.state_of("rw1") == model.RETRY_WAIT
        assert s.held_until_settled() == ["rw1"]
        s._refuse = {}
        assert s.fetch_dispatchable(model.KIND_SUBAGENT, limit=10) == []
        assert s.state_of("rw1") == model.CANCELLED
        assert s.held_until_settled() == []
    finally:
        s.close()


def test_expire_returns_the_rows_it_failed_even_when_a_later_row_is_refused(
    tmp_path: Path, clock: Clock
) -> None:
    """The ids ``expire`` returns are the ids whose live runs get cancelled.

    ``taskq_expire_waits_store`` answers ``[]`` for a raise, so raising after a
    row was already failed leaves that row terminal with its runtime still
    resident and still charged to the host budget -- a leak no counter would
    ever decrement.
    """
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("first"), _rec("second")])
    for tid in ("first", "second"):
        gen = s.claim(tid).generation
        s.transition(tid, model.STARTING, generation=gen)
        s.transition(tid, model.RUNNING, generation=gen)
        s.enter_wait(
            tid,
            waits.WaitRecord.dependency(
                "github", since=clock.t - 100.0, deadline_at=clock.t - 1.0
            ).to_dict(),
            generation=gen,
        )
    s.close()
    refusing = _reopen_refusing(path, clock, transition={"second"})
    try:
        assert waits.WaitLedger(refusing).expire() == ["first"]
        assert refusing.state_of("first") == model.FAILED
        assert refusing.state_of("second") == model.WAITING_DEPENDENCY
    finally:
        refusing.close()


def test_rebuild_settles_the_rows_behind_a_refused_deadline_write(
    tmp_path: Path, clock: Clock
) -> None:
    """A refused deadline write costs its own row only.

    The deadline half runs FIRST, so raising out of it is what strands the parent
    and the orphan: neither has a deadline, so no later sweep looks at them again.
    """
    path = tmp_path / "t.db"
    _seed_wait_scenario(path, clock)
    s = _reopen_refusing(path, clock, transition={"dep_overdue"})
    try:
        report = waits.WaitLedger(s).rebuild()
        assert report.expired == []  # its write was refused
        assert s.state_of("dep_overdue") == model.WAITING_DEPENDENCY
        # ...and everything behind it is still settled.
        assert report.woken == ["parent"]
        assert report.cancelled_orphans == ["orphan"]
        assert s.state_of("parent") == model.RETRY_WAIT
        assert s.state_of("orphan") == model.CANCELLED
        # The pump re-reads deadlines on every sweep, so that row is not lost.
        assert report.errors == []
        assert waits.WaitLedger(_crash_and_reopen(path, clock)).expire() == ["dep_overdue"]
    finally:
        s.close()


def test_rebuild_names_the_parent_whose_wake_was_refused_and_still_cancels_the_orphan(
    tmp_path: Path, clock: Clock
) -> None:
    """A refused wake is reported per row; the orphan behind it is still cancelled."""
    path = tmp_path / "t.db"
    _seed_wait_scenario(path, clock)
    s = _reopen_refusing(path, clock, wake={"parent"})
    try:
        report = waits.WaitLedger(s).rebuild()
        assert report.expired == ["dep_overdue"]
        assert report.woken == []
        assert [e.split(":")[0] for e in report.errors] == ["parent"]
        assert s.state_of("parent") == model.WAITING_CHILDREN
        assert report.cancelled_orphans == ["orphan"]
        assert s.state_of("orphan") == model.CANCELLED
    finally:
        s.close()


def test_rebuild_names_the_orphan_whose_cancel_was_refused(
    tmp_path: Path, clock: Clock, caplog
) -> None:
    """An uncancelled orphan is a run nothing will collect: it is named, not swallowed.

    This is the one refusal the sweep already tolerated, and the loss was that
    it left no trace: the row keeps running with a terminal parent and the boot
    reads as clean.
    """
    path = tmp_path / "t.db"
    _seed_wait_scenario(path, clock)
    s = _reopen_refusing(path, clock, cancel={"orphan"})
    try:
        with caplog.at_level("INFO", logger="kiro_crew.taskq.waits"):
            report = waits.WaitLedger(s).rebuild()
        assert report.woken == ["parent"]
        assert report.cancelled_orphans == []
        assert [e.split(":")[0] for e in report.errors] == ["orphan"]
        assert "unsettled=1" in caplog.text
        assert s.state_of("orphan") == model.QUEUED
    finally:
        s.close()


def test_a_wait_past_its_deadline_is_failed_and_never_woken(tmp_path: Path, clock: Clock) -> None:
    """The two halves agree on a deadline-passed row without depending on order.

    The parent's children are all terminal AND its deadline has passed: the
    deadline wins. With the deadline write refused the row must STAY waiting so
    the pump's next sweep still fails it -- waking it to ``retry_wait`` would
    resume a run past its deadline and take the row out of every later sweep's
    reach.
    """
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("parent"), _rec("kid", parent_id="parent"), _rec("other")])
    for tid in ("parent", "kid"):
        gen = s.claim(tid).generation
        s.transition(tid, model.STARTING, generation=gen)
        s.transition(tid, model.RUNNING, generation=gen)
        if tid == "parent":
            s.enter_wait(
                "parent",
                waits.WaitRecord.children(
                    ["kid"], since=clock.t - 50.0, deadline_at=clock.t - 1.0
                ).to_dict(),
                generation=gen,
            )
        else:
            s.transition("kid", model.DONE, generation=gen)
    s.close()

    refusing = _reopen_refusing(path, clock, transition={"parent"})
    try:
        report = waits.WaitLedger(refusing).rebuild()
        assert report.woken == [] and report.expired == []
        assert refusing.state_of("parent") == model.WAITING_CHILDREN
    finally:
        refusing.close()
    reopened = _crash_and_reopen(path, clock)
    try:
        assert waits.WaitLedger(reopened).expire() == ["parent"]
        assert reopened.state_of("parent") == model.FAILED
    finally:
        reopened.close()


def test_a_children_wait_whose_deadline_has_not_passed_is_still_woken(
    tmp_path: Path, clock: Clock
) -> None:
    """The other half of the deadline verdict: NOT PAST is not the same as SET.

    ``rebuild`` is the only pass that wakes a restored parent -- the pump's
    repeated sweep reads deadlines alone -- so a parent skipped here is a parent
    never woken, and when its deadline does arrive the pump FAILS it: children
    that were accepted and ran to completion, discarded. Whether the row carries
    a deadline is one keystroke away from whether it is past one, and that
    keystroke costs exactly that loss, so this side is pinned as hard as the
    passed side above.
    """
    path = tmp_path / "t.db"
    s = TaskStore(path, clock=clock, network_fs=False).open()
    s.accept([_rec("parent"), _rec("kid", parent_id="parent")])
    for tid in ("parent", "kid"):
        gen = s.claim(tid).generation
        s.transition(tid, model.STARTING, generation=gen)
        s.transition(tid, model.RUNNING, generation=gen)
        if tid == "parent":
            s.enter_wait(
                "parent",
                waits.WaitRecord.children(
                    ["kid"], since=clock.t, deadline_at=clock.t + 300.0
                ).to_dict(),
                generation=gen,
            )
        else:
            s.transition("kid", model.DONE, generation=gen)
    s.close()  # crash: the parent's in-process wake died with it

    reopened = _crash_and_reopen(path, clock)
    try:
        ledger = waits.WaitLedger(reopened)
        report = ledger.rebuild()
        assert report.expired == [] and report.errors == []
        assert report.woken == ["parent"]
        assert reopened.state_of("parent") == model.RETRY_WAIT
        assert ledger.rebuild().woken == [], "idempotent"
        # The wake took the row out of the waiting set, so the deadline arriving
        # afterwards has nothing left to fail and the completed child work is
        # collected rather than thrown away.
        clock.t += 301
        assert ledger.expire() == []
        assert reopened.state_of("parent") == model.RETRY_WAIT
        assert reopened.claim("parent") is not None, "re-dispatched, never stranded"
    finally:
        reopened.close()


def test_reconcile_settles_the_row_whose_probe_raised_and_the_rows_behind_it(
    tmp_path: Path, clock: Clock
) -> None:
    """A probe that raises says nothing about ITS row and nothing about the rest.

    ``None`` is already the probe's "the artifacts say nothing" answer, so an
    exception is that answer for one row; unwinding would abandon every row after
    it, which the boot's single pass never revisits.
    """
    path = tmp_path / "t.db"
    _seed_crash_scenario(path, clock)

    def probe(rec: model.TaskRecord) -> str | None:
        if rec.id == "admitted_lost":
            raise OSError("tombstone directory is unreadable")
        return model.DONE if rec.id == "done_before_ack" else None

    s = _crash_and_reopen(path, clock)
    try:
        report = reconcile_on_boot(s, artifact_probe=probe)
        assert report.examined == 5
        assert [e.split(":")[0] for e in report.errors] == ["admitted_lost"]
        assert "artifact probe failed" in report.errors[0]
        # Settled by class, which is what a probe answering ``None`` would give.
        assert s.state_of("admitted_lost") == model.QUEUED
        # ...and every row the sweep had not reached yet is settled too.
        assert s.state_of("running_unknown") == model.UNKNOWN_SIDE_EFFECT
        assert s.state_of("running_idem") == model.RECOVERING
        assert s.state_of("done_before_ack") == model.DONE
    finally:
        s.close()


# ── the subagent probe reads a whole result the way the orphan reconcile does ──


_UNREADABLE = object()


@pytest.mark.parametrize(
    "tombstone, complete, expected",
    [
        (None, True, model.DONE),
        # A run folder without a whole result: the run began and recorded no
        # ending, which is what keeps an ``admitted`` row from reading as never
        # started.
        (None, False, "started"),
        ({"cause": "gateway_restart"}, True, model.DONE),
        ({"cause": "gateway_restart", "outcome": "completed"}, True, model.DONE),
        ({"cause": "gateway_restart"}, False, "started"),
        ({"cause": "cancelled"}, True, model.CANCELLED),
        # The shape the cancel arm writes: its error makes the outcome failed,
        # which is also what the live settle recorded for it.
        ({"cause": "cancelled", "outcome": "failed"}, True, model.FAILED),
        ({"cause": "user_stop", "outcome": "stopped"}, True, model.CANCELLED),
        ({"cause": "error"}, True, model.FAILED),
        # A reap after the answer was whole: the reap's ending stands.
        ({"cause": "reaped", "outcome": "failed"}, True, model.FAILED),
        ({"cause": "reaped"}, True, model.FAILED),
        ({"cause": "startup_timeout"}, True, model.FAILED),
        ({"cause": "start_queue_saturated"}, True, model.FAILED),
        # A tombstone that is there but cannot be read records an ending this
        # probe cannot see, so it says nothing rather than reading the folder.
        (_UNREADABLE, True, None),
    ],
)
def test_subagent_probe_settles_a_whole_result_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tombstone, complete, expected
) -> None:
    """With no tombstone, or one whose cause proves nothing, a whole result is
    done: the rule (``result_is_whole``) the orphan reconcile announces it with.
    Any other tombstone decides by its recorded ending, then its cause."""
    import kiro_crew.subagent_persistence as sp
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    folder = tmp_path / "subagents" / "run00002"
    _write_json(folder / "state.json", {"id": "run00002", "result_complete": complete})
    (folder / "result.txt").write_text("the answer", encoding="utf-8")
    if tombstone is _UNREADABLE:
        (folder / "tombstone.json").write_text("{not json", encoding="utf-8")
    elif tombstone is not None:
        _write_json(folder / "tombstone.json", tombstone)

    assert _TaskqBridgeMixin.taskq_artifact_probe(_rec("run00002")) == expected


def test_an_admitted_row_whose_run_delivered_is_settled_not_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row still ``admitted`` in the store (its start mark lost behind a slow
    writer) whose run already delivered settles from its tombstone: requeueing
    it would run finished work a second time."""
    import kiro_crew.subagent_persistence as sp
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    folder = tmp_path / "subagents" / "adm00001"
    _write_json(folder / "state.json", {"id": "adm00001", "result_complete": True})
    (folder / "result.txt").write_text("the answer", encoding="utf-8")
    _write_json(folder / "tombstone.json", {"cause": "delivered"})
    path = tmp_path / "tasks.db"
    s = TaskStore(path, network_fs=False).open()
    s.accept([_rec("adm00001")])
    s.claim("adm00001")
    s.close()

    s = TaskStore(path, network_fs=False).open()
    try:
        reconcile_on_boot(s, artifact_probe=_TaskqBridgeMixin.taskq_artifact_probe)
        assert s.state_of("adm00001") == model.DONE
    finally:
        s.close()


def _crash_with_an_admitted_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, folder: bool, side_effect: str
) -> Path:
    """A gateway that claimed ``adm00002`` and died before its start mark landed.

    The claim leaves the row ``admitted``. With *folder*, the run had begun: the
    spawn gate writes the run folder before it posts the ``starting`` mark, and
    the run streamed part of its answer before the crash.
    """
    import kiro_crew.subagent_persistence as sp

    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    if folder:
        run = tmp_path / "subagents" / "adm00002"
        _write_json(
            run / "state.json",
            {
                "id": "adm00002",
                "task": "push the release branch and open the pull request",
                "parent_session": "chat-7-1234567890",
                "pid": 999999,
                "turns": 4,
            },
        )
        (run / "result.txt").write_text(
            "Pushed the release branch; opening the PR", encoding="utf-8"
        )
    path = tmp_path / "tasks.db"
    s = TaskStore(path, network_fs=False).open()
    s.accept([_rec("adm00002", side_effect_class=side_effect)])
    s.claim("adm00002")
    s.close()
    return path


def test_subagent_probe_says_nothing_without_a_run_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No run folder, no proof the run began: the probe stays silent."""
    import kiro_crew.subagent_persistence as sp
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    assert _TaskqBridgeMixin.taskq_artifact_probe(_rec("never00")) is None


def test_an_admitted_row_whose_run_started_is_parked_not_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row still ``admitted`` whose run folder shows the run began (its start
    mark posted and lost in the crash) is a started run of class ``unknown``, so
    it is parked: requeueing it would run the task again from scratch."""
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    path = _crash_with_an_admitted_row(
        tmp_path, monkeypatch, folder=True, side_effect=model.SIDE_EFFECT_UNKNOWN
    )
    s = TaskStore(path, network_fs=False).open()
    try:
        report = reconcile_on_boot(s, artifact_probe=_TaskqBridgeMixin.taskq_artifact_probe)
        assert s.state_of("adm00002") == model.UNKNOWN_SIDE_EFFECT
        assert (report.unknown_side_effect, report.requeued) == (1, 0)
        assert s.claim("adm00002") is None
    finally:
        s.close()


@pytest.mark.parametrize(
    "folder, side_effect",
    [
        (False, model.SIDE_EFFECT_UNKNOWN),
        (True, model.SIDE_EFFECT_NONE),
        (True, model.SIDE_EFFECT_IDEMPOTENT_KEY),
    ],
)
def test_an_admitted_row_is_requeued_when_nothing_ran_or_its_class_allows_a_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: bool, side_effect: str
) -> None:
    """With no run folder nothing ran, so the row goes back to the queue whatever
    its class. A started run whose class makes a fresh run safe goes back too:
    ``admitted`` has no edge to ``recovering``, and a requeue is the re-run that
    class permits."""
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    path = _crash_with_an_admitted_row(
        tmp_path, monkeypatch, folder=folder, side_effect=side_effect
    )
    s = TaskStore(path, network_fs=False).open()
    try:
        report = reconcile_on_boot(s, artifact_probe=_TaskqBridgeMixin.taskq_artifact_probe)
        assert s.state_of("adm00002") == model.QUEUED
        assert report.requeued == 1
    finally:
        s.close()


@pytest.mark.asyncio
async def test_a_run_cut_off_before_its_start_mark_is_reported_cut_off_and_not_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both boot paths read the run folder for one run: the orphan reconcile tells
    the parent it was cut off mid-turn, and the queue does not run it again."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from kiro_crew.subagent import SubagentManager
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    path = _crash_with_an_admitted_row(
        tmp_path, monkeypatch, folder=True, side_effect=model.SIDE_EFFECT_UNKNOWN
    )
    s = TaskStore(path, network_fs=False).open()
    try:
        reconcile_on_boot(s, artifact_probe=_TaskqBridgeMixin.taskq_artifact_probe)
        rerun = s.claim("adm00002") is not None
    finally:
        s.close()

    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())
    notices: list[str] = []
    with (
        patch.object(manager, "_is_pid_alive", return_value=False),
        patch.object(manager, "_send_orphan_slack_dm", AsyncMock(side_effect=notices.append)),
        patch("kiro_crew.subagent.has_dashboard_surface", return_value=False),
        patch("kiro_crew.subagent.sel"),
    ):
        await manager._reconcile_orphans()

    assert len(notices) == 1 and "cut off mid-turn by gateway restart" in notices[0]
    assert not rerun, "the queue claimed the run again after the parent was told it was cut off"


def test_every_tombstone_cause_has_a_terminal_state() -> None:
    """Every cause a tombstone writer in src can record maps to a terminal task
    state, except ``gateway_restart``, which proves nothing by itself. A new
    cause missing from the map would otherwise settle by the folder alone."""
    import ast

    from source_corpus import parsed_candidates

    from kiro_crew.subagent_manager.admission.types import tombstone_terminal_state

    causes: set[str] = set()

    def _strings(node: ast.AST) -> set[str]:
        """The string literals *node* can evaluate to, not the keys it reads."""
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else set()
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "get":
            return set()
        return set().union(*(_strings(child) for child in ast.iter_child_nodes(node)))

    # Every name the walk below matches contains one of these, so the narrow
    # prefilter hides no site.
    for _path, _text, tree in parsed_candidates(
        require_any=("write_tombstone", "force_reap", "_reap_reason")
    ):
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if (
                    name == "to_thread"
                    and node.args
                    and getattr(node.args[0], "id", "") == "write_tombstone"
                ):
                    name = "write_tombstone"
                if (
                    name in ("_write_tombstone", "_write_tombstone_off_loop")
                    and len(node.args) >= 2
                ):
                    causes |= _strings(node.args[1])
                elif name in ("write_tombstone", "_force_reap", "force_reap"):
                    for kw in node.keywords:
                        if kw.arg in ("cause", "reason"):
                            causes |= _strings(kw.value)
            elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Attribute) and t.attr == "_reap_reason" for t in node.targets
            ):
                causes |= _strings(node.value)
    assert {"delivered", "reaped", "timeout", "gateway_restart"} <= causes, causes
    unmapped = sorted(
        c for c in causes - {"gateway_restart"} if tombstone_terminal_state(c) is None
    )
    assert unmapped == [], f"tombstone causes with no terminal task state: {unmapped}"


def test_a_gateway_restart_tombstone_proves_no_terminal_state() -> None:
    """``gateway_restart`` alone says only that the gateway went down, not how the run
    ended, so it must stay unmapped and leave the row to the boot reconcile."""
    from kiro_crew.subagent_manager.admission.types import tombstone_terminal_state

    assert tombstone_terminal_state("gateway_restart") is None


def test_every_recorded_outcome_and_neutral_stop_has_its_task_state() -> None:
    """The outcome vocabulary is spelled once (``SubagentInfo.outcome``, the
    panel's ``_PANEL_OUTCOMES``) and the task-state tables read it: an outcome
    added there and not here would settle a stopped or failed run ``done``, and
    a neutral stop the live record calls ``stopped`` must cancel its row."""
    from kiro_crew.subagent import _NEUTRAL_REAP_REASONS, SubagentInfo
    from kiro_crew.subagent_manager.admission.types import (
        outcome_task_state,
        tombstone_terminal_state,
    )
    from kiro_crew.subagent_persistence import _PANEL_OUTCOMES

    live = {
        SubagentInfo(id="o", task="t", user_stopped=stopped, error=error).outcome
        for stopped in (False, True)
        for error in ("", "boom")
    }
    assert live == set(_PANEL_OUTCOMES)
    assert {o: outcome_task_state(o) for o in _PANEL_OUTCOMES} == {
        "completed": model.DONE,
        "failed": model.FAILED,
        "stopped": model.CANCELLED,
    }
    assert {tombstone_terminal_state(r) for r in _NEUTRAL_REAP_REASONS} == {model.CANCELLED}
