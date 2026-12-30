"""Dreaming in ``propose`` mode lists changes for approval and never changes a memory row.

``memory.dream`` is ``off`` (nothing scheduled, nothing read) or ``propose``: a
bounded, idle-only, resumable pass finds candidates by code, sends only the
uncertain band to the model, gates every proposal, and keeps an approval list in
``memory_meta``.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import stat
import struct
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import memory_dream as md
from kiro_crew.config.memory_sections import dream_mode_from
from kiro_crew.config.section_builders import _build_memory_config
from kiro_crew.vector_memory import VectorMemoryStore

_T0 = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
_SIG = "test-space"


def _vec(cos: float) -> list[float]:
    """A 4-d vector whose cosine to the x axis is *cos*."""
    angle = math.acos(cos)
    return [math.cos(angle), math.sin(angle), 0.0, 0.0]


@pytest.fixture
def store(tmp_path):
    opened = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=4)
    opened.init()
    opened.reconcile_embedding_space(_SIG)
    yield opened
    opened.close()


_tick = iter(range(1, 10_000_000))


def _put(
    store: VectorMemoryStore,
    key: str,
    value: object,
    *,
    source: str = "consolidation",
    vec: list[float] | None = None,
    created: str | None = None,
) -> None:
    """Insert one live row, each with a strictly later ``updated_at``, all before a run."""
    stamp = (_T0 - timedelta(days=100) + timedelta(seconds=next(_tick))).isoformat()
    blob = struct.pack("4f", *vec) if vec is not None else None
    with store._db_lock:
        store.db.execute(
            "INSERT INTO semantic_memory (key, value_json, confidence, source, created_at, "
            "updated_at, is_deleted, embedding) VALUES (?, ?, 0.5, ?, ?, ?, 0, ?)",
            (key, json.dumps(value), source, created or stamp, stamp, blob),
        )
        store.db.commit()


def _episode(store: VectorMemoryStore, n: int) -> None:
    stamp = (_T0 + timedelta(seconds=next(_tick))).isoformat()
    with store._db_lock:
        store.db.execute(
            "INSERT INTO episodic_memories (id, conversation_id, text, tags, importance, "
            "created_at, is_deleted) VALUES (?, ?, ?, '[]', 0.5, ?, 0)",
            (f"ep{n}", f"s{n}", f"episode {n}", stamp),
        )
        store.db.commit()


def _lesson(store, key: str, rule: str, *, vec=None, applies="on_topic", **extra) -> None:
    source = extra.pop("source", "consolidation")
    _put(
        store, f"lesson.{key}", {"rule": rule, "applies": applies, **extra}, source=source, vec=vec
    )


def _dump(store: VectorMemoryStore) -> dict[str, list]:
    """Every memory row table, for a before/after comparison."""
    out = {}
    with store._db_lock:
        for table in ("semantic_memory", "episodic_memories", "memory_events"):
            out[table] = [tuple(r) for r in store.db.execute(f"SELECT * FROM {table} ORDER BY 1")]
        names = [
            r[0] for r in store.db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        ]
        for table in ("memory_revisions", "memory_record_meta"):
            if table in names:
                out[table] = [tuple(r) for r in store.db.execute(f"SELECT * FROM {table}")]
    return out


def _listing(store) -> dict:
    with store._db_lock:
        return md.read_list(store.db)


def _run(store, *, should_stop=lambda: False, merge=None, clock=None) -> md.Receipt:
    kwargs: dict[str, Any] = {}
    if clock is not None:
        kwargs["clock"] = clock
    return asyncio.run(
        md.run_store(
            store,
            store_name="default",
            trigger="manual",
            should_stop=should_stop,
            merge=merge,
            now=lambda: _T0,
            **kwargs,
        )
    )


def _kinds(store) -> dict[str, list[list[str]]]:
    out: dict[str, list[list[str]]] = {}
    for p in _listing(store)["proposals"]:
        out.setdefault(p["kind"], []).append(p["keys"])
    return out


# config


@pytest.mark.parametrize(
    ("raw", "want"),
    [(None, "off"), ("propose", "propose"), ("apply", "off"), ("PROPOSE", "off"), (1, "off")],
)
def test_the_flag_defaults_off_and_unknown_reads_off(raw, want) -> None:
    assert dream_mode_from(raw) == want
    assert _build_memory_config({"dream": raw}).dream == want


# off


def test_off_reads_nothing_and_schedules_nothing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(md, "configured_mode", lambda: "off")

    def boom(*_a, **_k):
        raise AssertionError("off must not read anything")

    # The only data-home touch while off is removing the observation stamp.
    monkeypatch.setattr(md, "_data_home", lambda: tmp_path)
    (tmp_path / md.OBSERVING_FILE).write_text("2026-01-01T00:00:00+00:00", encoding="utf-8")
    md.request_manual_run(tmp_path)
    monkeypatch.setattr(md, "open_stores", boom)
    monkeypatch.setattr(md, "person_turn_running", lambda _o: False)
    orchestrator = SimpleNamespace()
    assert asyncio.run(md.gateway_visit(orchestrator)) == 0
    assert not hasattr(orchestrator, "_dream_checked_at")
    assert not (tmp_path / md.OBSERVING_FILE).exists()
    assert (tmp_path / md.REQUEST_FILE).exists()


def test_propose_stamps_the_observation_start_once(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(md, "configured_mode", lambda: "propose")
    monkeypatch.setattr(md, "_data_home", lambda: tmp_path)
    monkeypatch.setattr(md._dedup, "automatic_writes_off", lambda: True)
    monkeypatch.setattr(md._kind_log, "_utcnow", lambda: _T0)
    stamp = tmp_path / md.OBSERVING_FILE
    assert md._visit_wanted(SimpleNamespace()) is None
    assert stamp.read_text(encoding="utf-8") == _T0.isoformat()
    if os.name != "nt":
        assert stat.S_IMODE(stamp.stat().st_mode) == 0o600
    older = (_T0 - timedelta(days=40)).isoformat()
    stamp.write_text(older, encoding="utf-8")
    md._visit_wanted(SimpleNamespace())
    assert stamp.read_text(encoding="utf-8") == older
    stamp.write_text("garbage", encoding="utf-8")
    md._visit_wanted(SimpleNamespace())
    assert stamp.read_text(encoding="utf-8") == _T0.isoformat()


# trigger


def test_due_needs_twenty_new_lessons_or_five_sessions(store) -> None:
    for n in range(19):
        _lesson(store, f"a{n}", f"rule number {n}")
    assert not md.due(store, now=_T0)
    _lesson(store, "a19", "rule number nineteen")
    assert md.due(store, now=_T0)


def test_due_counts_sessions_since_the_last_run(store) -> None:
    for n in range(4):
        _episode(store, n)
    assert not md.due(store, now=_T0 + timedelta(days=400))
    _episode(store, 4)
    assert md.due(store, now=_T0 + timedelta(days=400))


def test_due_waits_a_day_after_a_completed_run_and_runs_once_a_day(store) -> None:
    for n in range(25):
        _lesson(store, f"a{n}", f"rule number {n}")
    _run(store)
    # The whole slice was read, so nothing is new; add twenty more.
    for n in range(25, 45):
        _lesson(store, f"a{n}", f"rule number {n}")
    assert not md.due(store, now=_T0 + timedelta(hours=23))
    assert md.due(store, now=_T0 + timedelta(hours=25))
    with store._db_lock:
        state = md.read_state(store.db)
        state["last_auto_day"] = (_T0 + timedelta(hours=25)).date().isoformat()
        store.db.execute(
            "UPDATE memory_meta SET value = ? WHERE key = ?", (json.dumps(state), md.STATE_KEY)
        )
        store.db.commit()
    assert not md.due(store, now=_T0 + timedelta(hours=25))


def test_an_automatic_run_marks_the_day(store) -> None:
    asyncio.run(
        md.run_store(
            store,
            store_name="default",
            trigger="auto",
            should_stop=lambda: False,
            merge=None,
            now=lambda: _T0,
        )
    )
    with store._db_lock:
        assert md.read_state(store.db)["last_auto_day"] == _T0.date().isoformat()


# lock and idle


def test_the_host_lock_admits_one_holder(tmp_path) -> None:
    first, second = md.HostLock(tmp_path), md.HostLock(tmp_path)
    assert first.acquire()
    try:
        assert not second.acquire()
    finally:
        first.release()
    assert second.acquire()
    second.release()


class _Task:
    def __init__(self, done: bool) -> None:
        self._done = done

    def done(self) -> bool:
        return self._done


class _Orchestrator(SimpleNamespace):
    """Enough of the gateway for its real turn census to run."""

    def _in_flight_work_counts(self) -> tuple[int, int]:
        from kiro_crew.slack.gateway import GatewayOrchestrator

        return GatewayOrchestrator._in_flight_work_counts(self)

    def _wheel_apply_module(self) -> None:
        return None


class _Provider:
    def __init__(self, active: bool) -> None:
        self._active = active

    def has_active_turn(self) -> bool:
        return self._active


def _orchestrator(*, slot_running=False, session_tasks=None, providers=()) -> Any:
    sessions = SimpleNamespace(active_providers=lambda: list(providers))
    state = SimpleNamespace(
        _slots={"chat-1": SimpleNamespace(task=_Task(not slot_running))},
        sessions=sessions,
        workflow_service=None,
    )
    return _Orchestrator(
        dashboard_state=state,
        _session_tasks=session_tasks or {},
        sessions=None,
        _channel_handles={},
        subagent_mgr=None,
        _running_script_ids=set(),
        task_runner=None,
    )


def test_a_running_chat_turn_is_busy_and_an_idle_host_is_not() -> None:
    assert md.person_turn_running(_orchestrator(slot_running=True))
    assert md.person_turn_running(_orchestrator(session_tasks={"slack:c1": _Task(False)}))
    assert not md.person_turn_running(_orchestrator(providers=[_Provider(False)]))
    assert not md.person_turn_running(_orchestrator())


def test_a_turn_running_on_another_channel_stops_dreaming() -> None:
    # A Telegram (or Teams, WhatsApp, WeChat) turn writes no dashboard slot and no
    # session task; only its session's provider reports the running turn.
    assert md.person_turn_running(_orchestrator(providers=[_Provider(True)]))


def test_a_probe_that_fails_reads_as_busy() -> None:
    class Broken:
        @property
        def dashboard_state(self):
            raise RuntimeError("boom")

    assert md.person_turn_running(Broken())


def test_a_visit_takes_no_run_while_a_chat_turn_runs(tmp_path, monkeypatch, store) -> None:
    monkeypatch.setattr(md, "configured_mode", lambda: "propose")
    monkeypatch.setattr(md, "_data_home", lambda: tmp_path)
    monkeypatch.setattr(md._dedup, "automatic_writes_off", lambda: False)
    monkeypatch.setattr(md, "open_stores", lambda _o: [("default", store)])
    md.request_manual_run(tmp_path)
    busy = _orchestrator(slot_running=True)
    assert asyncio.run(md.gateway_visit(busy)) == 0
    # The request waits for an idle visit, and is used up by it.
    assert (tmp_path / md.REQUEST_FILE).exists()
    assert asyncio.run(md.gateway_visit(_orchestrator())) == 1
    assert not (tmp_path / md.REQUEST_FILE).exists()


def test_a_visit_skips_while_another_process_holds_the_lock(tmp_path, monkeypatch, store) -> None:
    monkeypatch.setattr(md, "configured_mode", lambda: "propose")
    monkeypatch.setattr(md, "_data_home", lambda: tmp_path)
    monkeypatch.setattr(md._dedup, "automatic_writes_off", lambda: False)
    monkeypatch.setattr(md, "open_stores", lambda _o: [("default", store)])
    md.request_manual_run(tmp_path)
    holder = md.HostLock(tmp_path)
    assert holder.acquire()
    try:
        assert asyncio.run(md.gateway_visit(_orchestrator())) == 0
    finally:
        holder.release()


def test_writes_off_starts_no_run(tmp_path, monkeypatch, store) -> None:
    monkeypatch.setattr(md, "configured_mode", lambda: "propose")
    monkeypatch.setattr(md, "_data_home", lambda: tmp_path)
    monkeypatch.setattr(md._dedup, "automatic_writes_off", lambda: True)
    monkeypatch.setattr(md, "open_stores", lambda _o: [("default", store)])
    md.request_manual_run(tmp_path)
    assert asyncio.run(md.gateway_visit(_orchestrator())) == 0


# scope, caps and resume


def test_a_chat_turn_stops_the_run_at_the_next_batch_and_the_next_run_resumes(store) -> None:
    for n in range(120):
        _lesson(store, f"r{n:03d}", f"distinct rule {n}")
    calls = iter([False, True])
    first = _run(store, should_stop=lambda: next(calls, True))
    assert (first.rows, first.stopped) == (md.BATCH_ROWS, "chat")
    with store._db_lock:
        state = md.read_state(store.db)
    assert state["cursor"][1] == f"lesson.r{md.BATCH_ROWS - 1:03d}"
    assert "last_completed_at" not in state
    second = _run(store)
    assert (second.rows, second.stopped) == (120 - md.BATCH_ROWS, "done")


def test_a_run_reads_at_most_its_row_cap_and_the_backlog_resumes(store) -> None:
    assert md.ROWS_PER_RUN == 2_500
    for n in range(md.ROWS_PER_RUN + 60):
        _put(store, f"project.topic_{chr(97 + n % 26)}{n // 26}x.note", f"value {n}")
    assert _run(store).rows == md.ROWS_PER_RUN
    assert _run(store).rows == 60
    assert _run(store).rows == 0


def _cursor(store) -> list[str]:
    with store._db_lock:
        return md.read_state(store.db)["cursor"]


def _counts(store) -> dict:
    with store._db_lock:
        raw = store.db.execute(
            "SELECT value FROM memory_meta WHERE key = ?",
            (md.COUNTS_PREFIX + _T0.date().isoformat(),),
        ).fetchone()
    return json.loads(raw[0]) if raw else {}


def _set_list(store, entries: list[dict]) -> None:
    with store._db_lock:
        md._kind_log._upsert(store.db, md.PROPOSALS_KEY, json.dumps(entries), _T0.isoformat())
        store.db.commit()


def _stamp(store, key: str) -> str:
    with store._db_lock:
        return store.db.execute(
            "SELECT updated_at FROM semantic_memory WHERE key = ?", (key,)
        ).fetchone()[0]


def test_a_full_list_rolls_off_the_oldest_and_the_scan_moves_on(store, monkeypatch) -> None:
    monkeypatch.setattr(md, "PROPOSALS_CAP", 3)
    for name in ("alpha", "beta", "gamma"):
        _put(store, f"project.{name}.status", "open")
    first = _run(store)
    # Exactly at the cap: everything fits and the run completes.
    assert (first.rows, first.stopped, first.list_full) == (3, "done", 0)
    for name in ("delta", "omega"):
        _put(store, f"project.{name}.status", "open")
    before = _dump(store)
    second = _run(store)
    # A full list does not stop the scan: it reads the new rows and moves on.
    assert (second.rows, second.stopped, second.list_full) == (2, "done", 0)
    assert second.rolled_off == {md.KIND_STATE: 2} and second.dropped == {}
    assert _cursor(store)[1] == "project.omega.status"
    assert _kinds(store)[md.KIND_STATE] == [
        ["project.gamma.status"],
        ["project.delta.status"],
        ["project.omega.status"],
    ]
    assert _counts(store)["rolled_off_work_state"] == 2
    assert _listing(store)["last_run"]["rolled_off"] == {md.KIND_STATE: 2}
    # Rolling a proposal off is a list change only.
    assert _dump(store) == before


def test_this_runs_own_proposals_filling_the_list_keep_the_watermark(store, monkeypatch) -> None:
    monkeypatch.setattr(md, "PROPOSALS_CAP", 2)
    monkeypatch.setattr(md, "BATCH_ROWS", 2)
    names = ["alpha", "beta", "gamma", "delta", "omega"]
    for name in names:
        _put(store, f"project.{name}.status", "open")
    before = _dump(store)
    first = _run(store)
    # Nothing older to roll off: the watermark goes back to the batch that did not fit.
    assert (first.rows, first.stopped, first.list_full) == (5, "list_full", 3)
    assert first.rolled_off == {}
    assert _cursor(store)[1] == "project.beta.status"
    with store._db_lock:
        assert "last_completed_at" not in md.read_state(store.db)
    # The next run rolls the first run's proposals off and reads on.
    second = _run(store)
    assert (second.rows, second.list_full) == (3, 1)
    assert second.rolled_off == {md.KIND_STATE: 2}
    assert _cursor(store)[1] == "project.delta.status"
    third = _run(store)
    assert third.stopped == "done" and third.rolled_off == {md.KIND_STATE: 1}
    assert _kinds(store)[md.KIND_STATE] == [["project.delta.status"], ["project.omega.status"]]
    assert _cursor(store)[1] == "project.omega.status"
    assert _dump(store) == before


def test_a_list_full_by_bytes_rolls_off_too(store, monkeypatch) -> None:
    for name in ("aa", "bb", "cc", "dd"):
        _put(store, f"project.{name}.status", "open")
    stamp = _stamp(store, "project.aa.status")
    sample = md.Proposal(md.KIND_STATE, ["project.aa.status"], ["project.aa.status"])
    one = len(json.dumps(sample.entry("r" * 12, seen=stamp)))
    # Room for two entries by bytes, far under the entry cap.
    monkeypatch.setattr(md._kind_log, "SAMPLE_BYTES_CAP", 2 * one + 4)
    first = _run(store)
    assert (first.stopped, first.list_full) == ("list_full", 2)
    second = _run(store)
    assert second.rolled_off == {md.KIND_STATE: 2}
    assert _kinds(store)[md.KIND_STATE] == [["project.cc.status"], ["project.dd.status"]]
    assert _cursor(store)[1] == "project.dd.status"


def test_the_recheck_drops_a_stale_proposal_by_reason(store) -> None:
    for name in ("gone", "edited", "taught", "kept"):
        _put(store, f"project.{name}.status", "open")
    _put(store, "project.plain.note", "a")
    _run(store)
    seen = _stamp(store, "project.plain.note")
    entries = _listing(store)["proposals"]
    # An entry today's rules do not give (here: a key that is not work state).
    entries.append(
        {
            "run": "old",
            "kind": md.KIND_STATE,
            "keys": ["project.plain.note"],
            "changes": ["project.plain.note"],
            "gate": "pass",
            "seen": seen,
        }
    )
    _set_list(store, entries)
    later = (_T0 + timedelta(days=300)).isoformat()
    with store._db_lock:
        db = store.db
        db.execute("UPDATE semantic_memory SET is_deleted = 1 WHERE key = 'project.gone.status'")
        db.execute(
            "UPDATE semantic_memory SET updated_at = ? WHERE key = 'project.edited.status'",
            (later,),
        )
        db.execute(
            "UPDATE semantic_memory SET source = 'user_explicit' "
            "WHERE key = 'project.taught.status'"
        )
        db.commit()
    before = _dump(store)
    receipt = _run(store)
    assert receipt.dropped == {
        md.DROP_GONE: 1,
        md.DROP_CHANGED: 1,
        md.DROP_PROTECTED: 1,
        md.DROP_RULES: 1,
    }
    # The edited row is past the watermark again and is proposed afresh; the
    # user-taught row is never proposed.
    assert sorted(k for (k,) in _kinds(store)[md.KIND_STATE]) == [
        "project.edited.status",
        "project.kept.status",
    ]
    assert _counts(store)["dropped_gone"] == 1
    assert _dump(store) == before


def test_an_entry_listed_before_seen_existed_falls_back_to_its_run_start(store) -> None:
    _put(store, "project.alpha.status", "open")
    _run(store)
    entry = _listing(store)["proposals"][0]
    del entry["seen"]
    _set_list(store, [entry])
    with store._db_lock:
        store.db.execute(
            "UPDATE semantic_memory SET updated_at = ? WHERE key = 'project.alpha.status'",
            ((_T0 + timedelta(days=1)).isoformat(),),
        )
        store.db.commit()
    assert _run(store).dropped == {md.DROP_CHANGED: 1}


def test_an_entry_with_no_stamp_and_no_receipt_is_dropped_as_changed(store) -> None:
    _put(store, "project.alpha.status", "open")
    _run(store)
    entry = _listing(store)["proposals"][0]
    del entry["seen"]
    entry["run"] = "receipt-long-gone"
    _set_list(store, [entry])
    assert _run(store).dropped == {md.DROP_CHANGED: 1}


def test_a_row_edited_while_the_run_judged_it_is_changed_next_run(store, monkeypatch) -> None:
    _put(store, "project.alpha.status", "open")
    real = md.find_candidates

    def then_edit(*args):
        found = real(*args)
        with store._db_lock:
            store.db.execute(
                "UPDATE semantic_memory SET updated_at = ? WHERE key = 'project.alpha.status'",
                ((_T0 + timedelta(minutes=1)).isoformat(),),
            )
            store.db.commit()
        return found

    monkeypatch.setattr(md, "find_candidates", then_edit)
    assert _run(store).proposed == {md.KIND_STATE: 1}
    monkeypatch.setattr(md, "find_candidates", real)
    second = _run(store)
    # The edit came after the run started, so the entry is changed and found afresh.
    assert second.dropped == {md.DROP_CHANGED: 1} and second.proposed == {md.KIND_STATE: 1}


def test_an_edit_racing_the_start_of_a_run_is_proposed_on_a_later_run(store, monkeypatch) -> None:
    import threading

    _put(store, "project.alpha.status", "open")
    _run(store)
    _put(store, "project.beta.status", "open")
    real = md.read_snapshot
    writers: list[threading.Thread] = []

    def edit() -> None:
        with store._db_lock:
            store.db.execute(
                "UPDATE semantic_memory SET updated_at = ? WHERE key = 'project.alpha.status'",
                ((_T0 + timedelta(minutes=1)).isoformat(),),
            )
            store.db.commit()

    def racing(*args):
        # Another thread edits the claimed row between the recheck and the batch read.
        writer = threading.Thread(target=edit)
        writer.start()
        writer.join(0.3)  # flake-ok: the thread should block on the lock; no timing asserted
        writers.append(writer)
        return real(*args)

    monkeypatch.setattr(md, "read_snapshot", racing)
    _run(store)
    writers[0].join(5)
    monkeypatch.setattr(md, "read_snapshot", real)
    _run(store)
    assert ["project.alpha.status"] in _kinds(store)[md.KIND_STATE]


def test_an_edit_before_the_read_is_not_a_change_next_run(store) -> None:
    _put(store, "project.alpha.status", "open")
    with store._db_lock:
        # Edited after the run starts (T0) but before it reads the rows (T0 + 2 min).
        store.db.execute(
            "UPDATE semantic_memory SET updated_at = ? WHERE key = 'project.alpha.status'",
            ((_T0 + timedelta(minutes=1)).isoformat(),),
        )
        store.db.commit()
    clock = iter([_T0, _T0 + timedelta(minutes=2)])
    asyncio.run(
        md.run_store(
            store,
            store_name="default",
            trigger="manual",
            should_stop=lambda: False,
            merge=None,
            now=lambda: next(clock, _T0 + timedelta(minutes=3)),
        )
    )
    assert _kinds(store) == {md.KIND_STATE: [["project.alpha.status"]]}
    second = _run(store)
    assert second.dropped == {} and _kinds(store) == {md.KIND_STATE: [["project.alpha.status"]]}


def test_a_legacy_tier_entry_no_prompt_serves_is_dropped(store, monkeypatch) -> None:
    _lesson(store, "tier", "Always say hello", applies="always", vec=[0.0, 0.0, 1.0, 0.0])
    assert _run(store).proposed == {md.KIND_TIER: 1}
    real = md._dedup._live_lessons
    monkeypatch.setattr(
        md._dedup,
        "_live_lessons",
        lambda s: [r for r in real(s) if r["key"] != "lesson.tier"],
    )
    assert _run(store).dropped == {md.DROP_RULES: 1}
    assert _kinds(store) == {}


def test_an_all_stale_full_list_is_emptied_and_the_scan_moves_on(store, monkeypatch) -> None:
    monkeypatch.setattr(md, "PROPOSALS_CAP", 2)
    for name in ("alpha", "beta"):
        _put(store, f"project.{name}.status", "open")
    _run(store)
    with store._db_lock:
        store.db.execute("UPDATE semantic_memory SET is_deleted = 1 WHERE key LIKE 'project.%'")
        store.db.commit()
    _put(store, "project.gamma.status", "open")
    receipt = _run(store)
    assert receipt.dropped == {md.DROP_GONE: 2} and receipt.rolled_off == {}
    assert _kinds(store) == {md.KIND_STATE: [["project.gamma.status"]]}


def test_a_full_list_never_brings_a_protected_row_in(store, monkeypatch) -> None:
    monkeypatch.setattr(md, "PROPOSALS_CAP", 1)
    _put(store, "project.alpha.status", "open")
    _run(store)
    _put(store, "project.taught.status", "open", source="user_explicit")
    _put(store, "project.quoted.status", {"v": "open", "user_quote": "keep this"})
    _lesson(store, "rule", "Always say hello", applies="always", source="user_explicit")
    receipt = _run(store)
    assert receipt.rows == 3 and receipt.rolled_off == {}
    assert _kinds(store) == {md.KIND_STATE: [["project.alpha.status"]]}


def test_a_proposal_too_large_for_an_empty_list_is_refused_not_waited_on(
    store, monkeypatch
) -> None:
    monkeypatch.setattr(md._kind_log, "SAMPLE_BYTES_CAP", 400)
    for n in range(20):
        _put(store, f"project.kirocrew.r{n}_rule", "a")
    _put(store, "project.later.status", "open")
    receipt = _run(store)
    assert receipt.stopped == "done" and receipt.list_full == 0
    assert receipt.refused == {md.REFUSE_TOO_LARGE: 1}
    assert _kinds(store) == {md.KIND_STATE: [["project.later.status"]]}
    with store._db_lock:
        assert md.read_state(store.db)["cursor"][1] == "project.later.status"


def test_a_spent_token_budget_stops_before_the_batch_and_the_next_run_asks(
    store, monkeypatch
) -> None:
    monkeypatch.setattr(md, "BATCH_ROWS", 2)
    _uncertain_pair(store)
    _lesson(store, "c", "Squash the branch before review", vec=[1.0, 0.0, 0.0, 0.0])
    _lesson(
        store,
        "d",
        "Squash your branch before the review",
        vec=[0.92, 0.0, math.sqrt(1 - 0.92**2), 0.0],
    )
    costs = [
        md.prompt_tokens(md.merge_prompt(a, b))
        for a, b in (
            ("Prefer ripgrep when searching code", "Use ripgrep for searching the code"),
            ("Squash the branch before review", "Squash your branch before the review"),
        )
    ]
    # Room for either pair alone, never both.
    monkeypatch.setattr(md, "MODEL_INPUT_TOKENS", max(costs) + 1)
    prompts: list[str] = []

    async def merge(prompt: str) -> object:
        prompts.append(prompt)
        return {"same": False}

    first = _run(store, merge=merge)
    assert (first.rows, first.stopped, first.model_calls, first.budget_skipped) == (
        2,
        "budget",
        1,
        0,
    )
    assert "ripgrep" in prompts[-1]
    second = _run(store, merge=merge)
    assert (second.rows, second.stopped, second.model_calls) == (2, "done", 1)
    assert "Squash" in prompts[-1]
    assert second.model_tokens <= md.MODEL_INPUT_TOKENS


def test_the_wall_clock_cap_stops_the_run(store) -> None:
    for n in range(120):
        _lesson(store, f"r{n:03d}", f"distinct rule {n}")
    times = iter([0.0, 0.0, md.RUN_SECONDS + 1])
    receipt = _run(store, clock=lambda: next(times, md.RUN_SECONDS + 1))
    assert (receipt.rows, receipt.stopped) == (md.BATCH_ROWS, "time")


def test_a_row_without_a_vector_is_counted(store) -> None:
    _lesson(store, "novec", "a rule with no vector yet")
    _lesson(store, "vec", "a rule with a vector", vec=_vec(1.0))
    assert _run(store).missing_vectors == 1


# candidates


def test_an_exact_copy_and_a_near_duplicate_are_proposed_by_code(store) -> None:
    _lesson(store, "old", "Run the linter before every commit", vec=_vec(1.0))
    _lesson(store, "copy", "run the  LINTER before every commit", vec=[0.0, 0.0, 1.0, 0.0])
    _lesson(store, "far", "Deploy only on weekdays", vec=[0.0, 1.0, 0.0, 0.0])
    _lesson(store, "near", "Deploy just on weekdays", vec=[0.0, 0.97, 0.0, math.sqrt(1 - 0.97**2)])
    _run(store)
    proposals = {p["kind"]: p for p in _listing(store)["proposals"]}
    exact = proposals[md.KIND_EXACT]
    assert set(exact["keys"]) == {"lesson.old", "lesson.copy"}
    assert len(exact["changes"]) == 1 and exact["changes"][0] in exact["keys"]
    near = proposals[md.KIND_NEAR]
    assert set(near["keys"]) == {"lesson.far", "lesson.near"}
    assert all(p["gate"] == "pass" for p in proposals.values())


def _uncertain_pair(store) -> None:
    # Kept apart from the x axis the other fixtures use.
    _lesson(store, "a", "Prefer ripgrep when searching code", vec=[0.0, 1.0, 0.0, 0.0])
    _lesson(
        store,
        "b",
        "Use ripgrep for searching the code",
        vec=[0.0, 0.92, 0.0, math.sqrt(1 - 0.92**2)],
    )


def test_only_the_uncertain_band_reaches_the_model(store) -> None:
    _uncertain_pair(store)
    _lesson(store, "c", "Something else entirely", vec=[0.0, 0.0, 0.0, 1.0])
    prompts: list[str] = []

    async def merge(prompt: str) -> object:
        prompts.append(prompt)
        return {"same": True, "merged": "Prefer ripgrep for searching code"}

    receipt = _run(store, merge=merge)
    assert len(prompts) == 1 and "ripgrep" in prompts[0]
    assert receipt.model_calls == 1 and receipt.model_tokens > 0
    (proposal,) = [p for p in _listing(store)["proposals"] if p["kind"] == md.KIND_UNCERTAIN]
    assert set(proposal["keys"]) == {"lesson.a", "lesson.b"}
    assert proposal["text"] == "Prefer ripgrep for searching code"
    assert len(proposal["changes"]) == 1


def test_a_model_that_declines_proposes_nothing(store) -> None:
    _uncertain_pair(store)

    async def merge(_prompt: str) -> object:
        return {"same": False}

    receipt = _run(store, merge=merge)
    assert receipt.model_declined == 1
    assert md.KIND_UNCERTAIN not in _kinds(store)


def test_no_model_wired_skips_the_band(store) -> None:
    _uncertain_pair(store)
    receipt = _run(store, merge=None)
    assert receipt.budget_skipped == 1 and receipt.model_calls == 0


def test_the_token_cap_bounds_model_input(store, monkeypatch) -> None:
    monkeypatch.setattr(md, "MODEL_INPUT_TOKENS", 10)
    _uncertain_pair(store)

    async def merge(_prompt: str) -> object:
        raise AssertionError("over the cap")

    receipt = _run(store, merge=merge)
    assert receipt.budget_skipped == 1 and receipt.model_tokens == 0


def test_work_state_keys_are_proposed(store) -> None:
    _put(store, "project.kirocrew.pr_35231_status", "green, awaiting review")
    _put(store, "project.kirocrew.memory_rfc_next_action", "rebase onto main")
    _put(store, "project.kirocrew.frontend_path", "~/workspace/KiroCrew/website")
    _run(store)
    keys = sorted(k for ks in _kinds(store).get(md.KIND_STATE, []) for k in ks)
    assert keys == ["project.kirocrew.memory_rfc_next_action", "project.kirocrew.pr_35231_status"]


@pytest.mark.parametrize(
    ("key", "want"),
    [
        # Owner spot-check: durable decisions and contracts wrongly proposed.
        ("project.kirocrew.prepare_pr.rule_files_decision", False),
        ("project.kirocrew.ci.error_code_contract_gate", False),
        ("project.kirocrew.ci.fork_pr_workflow_approval", False),
        # Nearby durable decisions about a PR, CI, issue or branch topic.
        ("project.kirocrew.ci.merge_queue_policy", False),
        ("project.kirocrew.pr_review.override_rule", False),
        ("project.kirocrew.issue_triage_convention", False),
        ("project.kirocrew.branch_naming_pattern", False),
        # A durable word anywhere in the key, not only last, even with a number.
        ("project.kirocrew.mood_music_app_pr_10_design_decision_final", False),
        ("project.kirocrew.ci.coverage_gate_fix", False),
        ("project.kirocrew.review_round3_decision", False),
        # Real status: still proposed.
        ("project.kirocrew.ci.flaky_windows_test", True),
        ("project.kirocrew.ci.preexisting_failures_20260823", True),
        ("project.kirocrew.pr40085.status", True),
        # A status word outranks a durable word.
        ("project.kirocrew.ci_gate_status", True),
        ("project.kirocrew.pr_approval_pending", True),
        ("project.kirocrew.release.next_step_decision", True),
        ("project.kirocrew.f150_fixer_awaiting_decision", True),
        ("project.kirocrew.work_item_fcabe109_waiting_for_user", True),
        # No topic word: never work state, durable last word or not.
        ("project.kirocrew.frontend_build_rule", False),
    ],
)
def test_work_state_key_spares_durable_decisions(key, want) -> None:
    assert md.is_work_state(key, None) is want


@pytest.mark.parametrize(
    ("key", "value", "want"),
    [
        # Owner spot-check: a PR key whose value is a lasting conclusion.
        (
            "project.kirocrew.bot_trust_after_restart_pr_changes",
            "No code change made trust reset; the reminder UI surfaced pre-existing "
            "in-memory-only behavior; governance policy can override trust",
            False,
        ),
        (
            "project.kirocrew.conductor_mode_turoff_pr_39568_docs_updated_patrol",
            "Decision doc and session.md spec both updated: turn-off retires patrol loop.",
            False,
        ),
        (
            "project.kirocrew.mood_music_app_pr_10_design_decision_final",
            "Backend opens hidden chat session via ctx.chat_slots(hidden=True) from core "
            "PR interface; session stays hidden from sidebar",
            False,
        ),
        ("project.kirocrew.issue_19952_root_cause", "Burst uses a fake clock; race", False),
        (
            "project.kirocrew.manual_session_order_branch_rule_stale_review",
            "any_push_invalidates_approval",
            False,
        ),
        (
            "project.kirocrew.vp_crew_pr_19932_animation_decision",
            "Keep animation, but in simpler form.",
            False,
        ),
        # A durable key whose value says it is still open: work state.
        (
            "project.kirocrew.review_round3_decision",
            "pending owner sign-off",
            True,
        ),
        (
            "project.kirocrew.ci_retry_budget_decision",
            "still open question: keep shadow or make off default",
            True,
        ),
        # A durable word that only names the feature, value recording one PR's progress.
        (
            "project.kirocrew.memory_origin_gate_pr_34049_rebase",
            "PR #34049 rebased onto main; new head 5d0b39a862; CI re-running",
            True,
        ),
        (
            "project.kirocrew.apply_patch_gate_worktree",
            "/local/home/u/workspace/kirocrew-wt-applypatch",
            True,
        ),
        (
            "project.kirocrew.security_fix_e2_hooks_gate_pr_url",
            "https://github.com/o/r/pull/22708",
            True,
        ),
        ("project.kirocrew.explore_rfc_pr_26637_final_design_complete", True, True),
        # A standing rule whose text names an approval or a merge is not one item's state.
        (
            "project.kirocrew.ci.fork_pr_workflow_approval",
            "Approval is required for every fork PR",
            False,
        ),
        (
            "project.kirocrew.ci.fork_pr_workflow_approval",
            "By design, fork PRs may be merged only after maintainer approval.",
            False,
        ),
        (
            "project.kirocrew.ci.fork_pr_workflow_approval",
            "Every fork PR needs a maintainer approval before merge.",
            False,
        ),
        ("project.kirocrew.ci.error_code_contract_gate", "Contract: exit 0 means success", False),
        (
            "project.kirocrew.ci.merge_queue_policy",
            "Policy: every PR must pass 2 checks before merge",
            False,
        ),
        (
            "project.kirocrew.ci.fork_pr",
            "By design, fork PRs may be merged only after maintainer approval.",
            False,
        ),
        (
            "project.kirocrew.ci.merge_queue_policy",
            "Policy: never merge a PR with pending checks.",
            False,
        ),
        (
            "project.kirocrew.ci.merge_queue_policy",
            "Policy: every PR must pass 2 checks before merge (adopted in PR #34049)",
            False,
        ),
        ("project.kirocrew.ci.minimum_checks_policy", 2, False),
        ("project.kirocrew.ci.cache_limit_policy", 536870912, False),
        ("project.kirocrew.ci.fork_pr_workflow_approval", True, False),
        (
            "project.kirocrew.ci.merge_queue_policy",
            "Never merge while a review thread is open",
            False,
        ),
        ("project.kirocrew.review_round3_decision", "Pending owner decision on PR #34049", True),
        ("project.kirocrew.review_round3_decision", "Decision pending owner sign-off", True),
        (
            "project.kirocrew.ci.fork_pr_workflow_approval",
            "Every fork PR must be merged only after maintainer approval.",
            False,
        ),
        # One item named outright: an issue number, a path on any OS, a branch.
        ("project.kirocrew.apply_patch_gate_worktree_path", r"D:\data\shared work\wt", True),
        ("project.kirocrew.security_a_owner_gate_branch", "fix/security-a-owner-gate", True),
        ("project.kirocrew.apply_patch_gate_worktree", r"D:\data\shared work\worktree", True),
        ("project.kirocrew.apply_patch_gate_issue_number", "48321", True),
        ("project.kirocrew.apply_patch_gate_worktree", r"D:\data\applypatch", True),
        ("project.kirocrew.apply_patch_gate_worktree", "/mnt/work/applypatch", True),
        (
            "project.kirocrew.memory_source_gate_pr_planned_dispatched",
            "Worker dispatched to measure the agent-origin share",
            True,
        ),
        # A PR key whose value states a decision but also a pending step.
        (
            "project.kirocrew.conductor_mode_turoff_pr_39568_maintainer_action_unchanged",
            "Joe still needs to post the decision comment with head SHA 2d21cf1ba8b0",
            True,
        ),
        (
            "project.kirocrew.memory_injection_r1_pr_35222_monitor_armed_cycle_6",
            "watch armed; stops when green or a person decision is needed",
            True,
        ),
    ],
)
def test_work_state_reads_the_value(key, value, want) -> None:
    assert md.is_work_state(key, value) is want


def test_a_durable_pr_fact_is_not_proposed_and_an_open_decision_is(store) -> None:
    _put(
        store,
        "project.kirocrew.mood_music_app_pr_10_design_decision_final",
        "Backend opens a hidden chat session; it stays hidden from the sidebar",
    )
    _put(store, "project.kirocrew.ci.coverage_gate_fix", None)
    _put(
        store,
        "project.kirocrew.bot_trust_after_restart_pr_changes",
        "No code change made trust reset; governance policy can override trust",
    )
    _put(store, "project.kirocrew.f150_fixer_awaiting_decision", "awaiting human yes/no")
    _put(store, "project.kirocrew.mesh_4198_fix_pr_41071_opened", "PR #41071 opened")
    _run(store)
    keys = sorted(k for ks in _kinds(store).get(md.KIND_STATE, []) for k in ks)
    assert keys == [
        "project.kirocrew.f150_fixer_awaiting_decision",
        "project.kirocrew.mesh_4198_fix_pr_41071_opened",
    ]


def test_numbered_key_families_are_grouped_for_review(store) -> None:
    _put(store, "project.kirocrew.r15_fixer_rule", "a")
    _put(store, "project.kirocrew.r16_fixer_rule", "b")
    _put(store, "project.kirocrew.only_one_7", "c")
    _run(store)
    (family,) = _listing(store)["proposals"]
    assert family["kind"] == md.KIND_FAMILY
    assert family["keys"] == ["project.kirocrew.r15_fixer_rule", "project.kirocrew.r16_fixer_rule"]
    assert family["changes"] == []


def test_a_legacy_rule_tier_lesson_is_proposed_on_topic(store) -> None:
    _lesson(store, "always", "Always say hello", applies="always", vec=_vec(1.0))
    _lesson(store, "untagged", "Never say goodbye", applies=None, vec=[0.0, 1.0, 0.0, 0.0])
    _lesson(store, "finding", "A finding stays", vec=[0.0, 0.0, 1.0, 0.0])
    _run(store)
    tiers = _listing(store)["proposals"]
    assert {p["keys"][0] for p in tiers} == {"lesson.always", "lesson.untagged"}
    assert all(p["kind"] == md.KIND_TIER and p["applies"] == "on_topic" for p in tiers)


# protected rows


def test_user_taught_and_user_quoted_rows_are_never_proposed_for_change(store) -> None:
    rule = "Run the linter before every commit"
    _lesson(store, "taught", rule, applies="always", source="user_explicit", vec=_vec(1.0))
    _lesson(store, "quoted", rule.lower(), applies="always", user_quote="run the linter")
    _lesson(store, "taught2", "Keep PRs small", source="user_explicit", vec=_vec(0.92))
    _put(store, "project.kirocrew.pr_1_status", "open", source="user_explicit")

    async def merge(_prompt: str) -> object:
        raise AssertionError("a protected row reached the model")

    _run(store, merge=merge)
    changed = {k for p in _listing(store)["proposals"] for k in p["changes"]}
    assert changed.isdisjoint(
        {"lesson.taught", "lesson.quoted", "lesson.taught2", "project.kirocrew.pr_1_status"}
    )


# mislabeled L1 (rule G): consolidation notes stored as user-taught before the cutoff

#: Shapes of rows the stale-lesson audit caught, one per marker branch (key or text).
_MISLABELED_CAUGHT = [
    ("pr6955_status", "PR #6955 on fix/kill-and-reap: single commit 6a9ce90d2, rebased."),
    ("autonudge_store_unchanged_33_days", "autonudge.json last written Aug 19 (33 days ago)."),
    ("mcp_stub_target_map_immutability_root_cause_found", "Old gatewayd (PID 2624011) kept env."),
    ("mcp_stub_drift.adopted_daemon_recheck_implemented", "Recheck drift every 300s."),
    ("mcp_orphan_sweeper_deployed", "The sweeper is dry-run by default."),
    ("pr5387_rebase_20260824", "Single commit on the feature branch."),
    ("kas_migration_complete_nov2025", "KAS goes through the kiro-cli relay."),
    ("i18n_locale_compare_fix", "localeCompare reads browser locale, not app language."),
    ("mcp_deferral_threshold_symptom_amplification", "PR #3465 changed the deferral threshold."),
    ("pr5184_monitor_exposure", "Exposing monitors to agents is OPEN, not merged."),
]
#: The audit's one false flag: a lasting how-to whose key ends in ``_fix``.
_MISLABELED_FALSE_FLAG = (
    "windows_bash_resolver_fix",
    "On Windows runners, shutil.which('bash') finds WSL bash; call Git Bash by path.",
)
_AFTER_CUTOFF = "2026-10-01T09:00:00+00:00"


def _mislabeled_row(
    key: str, value: object, created: str = "2026-08-27T10:00:00", updated: str | None = None
) -> md.Row:
    stamp = created if updated is None else updated
    return md.Row(f"lesson.{key}", value, "user_explicit", None, stamp, created)


@pytest.mark.parametrize(("key", "text"), _MISLABELED_CAUGHT + [_MISLABELED_FALSE_FLAG])
def test_rule_g_flags_the_audits_caught_rows_and_its_one_false_flag(key, text) -> None:
    assert md.is_mislabeled_l1(_mislabeled_row(key, text))


@pytest.mark.parametrize(
    ("row", "why"),
    [
        (_mislabeled_row("pr6955_status", "PR #6955 rebased.", _AFTER_CUTOFF), "after the cutoff"),
        (_mislabeled_row("4c4294743901", "PR #6955 MERGED, rebased."), "learn_add key"),
        (_mislabeled_row("pr6955_status", {"rule": "PR #6955 MERGED"}), "mapping value"),
        (_mislabeled_row("prefer_ripgrep", "Search with ripgrep, not grep."), "no marker"),
        (
            _mislabeled_row("pr6955_status", "PR #6955 rebased.", "", "2026-08-27T10:00:00"),
            "no created_at",
        ),
        (
            _mislabeled_row("pr6955_status", "PR #6955 rebased.", updated=_AFTER_CUTOFF),
            "a person edited it after the cutoff",
        ),
        (
            _mislabeled_row("pr6955_status", "PR #6955 rebased.", updated=""),
            "no updated_at",
        ),
        (
            md.Row("lesson.pr6955_status", "PR #6955.", "consolidation", None, "t", "2026-08-27"),
            "not L1",
        ),
    ],
)
def test_rule_g_spares_every_other_shape(row, why) -> None:
    assert not md.is_mislabeled_l1(row), why


def test_rule_g_proposes_a_relabel_and_never_a_real_user_rule(store) -> None:
    for key, text in _MISLABELED_CAUGHT + [_MISLABELED_FALSE_FLAG]:
        _put(store, f"lesson.{key}", text, source="user_explicit", created="2026-08-27T10:00:00")
    # A person taught this after the cutoff; it names a PR and a rebase but stays theirs.
    real = "Before a push, read the lease from git ls-remote: PR #6955 rebased onto stale info."
    _put(store, "lesson.lease_from_ls_remote", real, source="user_explicit", created=_AFTER_CUTOFF)
    before = _dump(store)

    receipt = _run(store)

    entries = [p for p in _listing(store)["proposals"] if p["kind"] == md.KIND_MISLABELED]
    flagged = {p["keys"][0] for p in entries}
    want = {f"lesson.{k}" for k, _t in _MISLABELED_CAUGHT + [_MISLABELED_FALSE_FLAG]}
    assert flagged == want
    assert all(e["source"] == "consolidation" and e["applies"] == "on_topic" for e in entries)
    assert all(e["changes"] == e["keys"] for e in entries)
    assert receipt.proposed[md.KIND_MISLABELED] == len(want)
    # Propose only: no memory row changed, the real rule is in no proposal.
    assert _dump(store) == before
    assert "lesson.lease_from_ls_remote" not in md.proposed_keys(_listing(store)["proposals"])


def test_rule_g_spares_a_stored_row_a_person_edited_after_the_cutoff(store) -> None:
    # A dashboard edit or re-teach keeps created_at and moves updated_at.
    _put(store, "lesson.pr6955_status", "PR #6955 rebased.", source="user_explicit")
    _put(store, "lesson.pr7000_status", "PR #7000 rebased.", source="user_explicit")
    with store._db_lock:
        store.db.execute(
            "UPDATE semantic_memory SET updated_at = ? WHERE key = ?",
            (_AFTER_CUTOFF, "lesson.pr7000_status"),
        )
        store.db.commit()
    _run(store)
    assert _kinds(store)[md.KIND_MISLABELED] == [["lesson.pr6955_status"]]


def test_rule_g_reaches_rows_behind_the_watermark_and_proposes_each_once(store) -> None:
    _put(store, "lesson.pr6955_status", "PR #6955 rebased.", source="user_explicit")
    # The watermark is already past the row, as on a store Dreaming has walked.
    state = {"cursor": [_stamp(store, "lesson.pr6955_status"), "lesson.pr6955_status"]}
    with store._db_lock:
        md._kind_log._upsert(store.db, md.STATE_KEY, json.dumps(state), _T0.isoformat())
        store.db.commit()
    first = _run(store)
    assert first.rows == 0
    _lesson(store, "new", "A new finding")
    _run(store)
    entries = [p for p in _listing(store)["proposals"] if p["kind"] == md.KIND_MISLABELED]
    assert [e["keys"] for e in entries] == [["lesson.pr6955_status"]]


def test_a_batch_that_fills_the_list_still_leaves_room_for_rule_g(store, monkeypatch) -> None:
    monkeypatch.setattr(md, "PROPOSALS_CAP", 3)
    for n in range(4):
        _put(store, f"project.kirocrew.pr_{n}_status", "open")
    _put(store, "lesson.pr6955_status", "PR #6955 rebased.", source="user_explicit")
    receipt = _run(store)
    assert _kinds(store)[md.KIND_MISLABELED] == [["lesson.pr6955_status"]]
    assert receipt.stopped == "list_full"


def test_the_gate_lets_rule_g_relabel_only_a_row_it_still_gives() -> None:
    stale = _mislabeled_row("pr6955_status", "PR #6955 rebased.")
    taught = _mislabeled_row("keep_prs_small", "Keep PRs small.", _AFTER_CUTOFF)
    live = {r.key: r for r in (stale, taught)}

    def check(key: str, kind: str = md.KIND_MISLABELED) -> str | None:
        return md.gate(md.Proposal(kind, [key], [key]), read=set(live), live=live, claimed=set())

    assert check(stale.key) is None
    assert check(taught.key) == md.REFUSE_PROTECTED
    # The exception is rule G's alone: any other kind still may not touch that row.
    assert check(stale.key, md.KIND_TIER) == md.REFUSE_PROTECTED


def test_the_recheck_drops_a_rule_g_entry_the_rule_no_longer_gives(store) -> None:
    _put(store, "lesson.pr6955_status", "PR #6955 rebased.", source="user_explicit")
    _run(store)
    with store._db_lock:
        store.db.execute(
            "UPDATE semantic_memory SET created_at = ? WHERE key = ?",
            (_AFTER_CUTOFF, "lesson.pr6955_status"),
        )
        store.db.commit()
        kept, dropped = md.recheck(store, md.read_proposals(store.db))
    assert kept == [] and dropped == {md.DROP_RULES: 1}


# the gate


def _row(key: str, rule: str, source: str = "consolidation", **extra) -> md.Row:
    return md.Row(key, {"rule": rule, **extra}, source, None, "t")


def test_the_gate_refuses_each_unsafe_proposal() -> None:
    a, b = _row("lesson.a", "use ripgrep to search"), _row("lesson.b", "search with ripgrep")
    taught = _row("lesson.t", "keep it", source="user_explicit")
    live = {r.key: r for r in (a, b, taught)}
    read = set(live) | {"lesson.gone"}

    def check(p: md.Proposal, claimed: set[str] | None = None) -> str | None:
        return md.gate(p, read=read, live=live, claimed=claimed or set())

    keys = ["lesson.a", "lesson.b"]
    ok = md.Proposal(md.KIND_UNCERTAIN, keys, ["lesson.b"], text="use ripgrep", group=keys)
    assert check(ok) is None
    assert check(md.Proposal(md.KIND_EXACT, ["lesson.x"], ["lesson.x"])) == md.REFUSE_UNREAD
    assert check(md.Proposal(md.KIND_EXACT, ["lesson.gone"], [])) == md.REFUSE_NOT_LIVE
    assert check(md.Proposal(md.KIND_TIER, ["lesson.t"], ["lesson.t"])) == md.REFUSE_PROTECTED
    added = md.Proposal(md.KIND_UNCERTAIN, keys, ["lesson.b"], text="use grep daily", group=keys)
    assert check(added) == md.REFUSE_NEW_WORDS
    outside = md.Proposal(md.KIND_UNCERTAIN, keys, ["lesson.b"], text="use", group=["lesson.a"])
    assert check(outside) == md.REFUSE_OUTSIDE_GROUP
    empty = md.Proposal(md.KIND_UNCERTAIN, keys, ["lesson.b"], text="", group=keys)
    assert check(empty) == md.REFUSE_EMPTY
    assert check(ok, {"lesson.a"}) == md.REFUSE_CLAIMED
    cites_taught = md.Proposal(
        md.KIND_UNCERTAIN, ["lesson.a", "lesson.t"], ["lesson.a"], text="keep", group=None
    )
    assert check(cites_taught) == md.REFUSE_PROTECTED


def test_a_merge_that_adds_a_content_word_is_refused_and_counted(store) -> None:
    _uncertain_pair(store)

    async def merge(_prompt: str) -> object:
        return {"same": True, "merged": "Prefer ripgrep or silversearcher for searching code"}

    receipt = _run(store, merge=merge)
    assert receipt.refused == {md.REFUSE_NEW_WORDS: 1}
    assert receipt.refused_ids[0]["reason"] == md.REFUSE_NEW_WORDS
    assert md.KIND_UNCERTAIN not in _kinds(store)
    assert _listing(store)["last_run"]["refused"] == {md.REFUSE_NEW_WORDS: 1}


def test_a_row_deleted_before_the_record_is_refused(store, monkeypatch) -> None:
    _lesson(store, "old", "Run the linter before every commit", vec=_vec(1.0))
    _lesson(store, "copy", "run the linter before every commit", vec=_vec(1.0))
    real = md.find_candidates

    def then_delete(*args):
        found = real(*args)
        with store._db_lock:
            store.db.execute("UPDATE semantic_memory SET is_deleted = 1 WHERE key = 'lesson.old'")
            store.db.commit()
        return found

    monkeypatch.setattr(md, "find_candidates", then_delete)
    receipt = _run(store)
    assert receipt.refused == {md.REFUSE_NOT_LIVE: 1}


# the list


def test_an_open_proposal_is_not_proposed_again(store) -> None:
    _lesson(store, "old", "Run the linter before every commit", vec=_vec(1.0))
    _lesson(store, "copy", "run the linter before every commit", vec=_vec(1.0))
    _run(store)
    with store._db_lock:
        store.db.execute(
            "UPDATE semantic_memory SET updated_at = ? WHERE key = 'lesson.copy'",
            ((_T0 + timedelta(days=9)).isoformat(),),
        )
        store.db.commit()
    _run(store)
    assert len(_listing(store)["proposals"]) == 1


def test_receipts_and_counters_hold_ids_and_counts_only(store) -> None:
    _lesson(store, "old", "Run the linter before every commit", vec=_vec(1.0))
    _lesson(store, "copy", "run the linter before every commit", vec=_vec(1.0))
    _run(store)
    with store._db_lock:
        rows = dict(
            store.db.execute(
                "SELECT key, value FROM memory_meta WHERE key GLOB 'memory_dream:*'"
            ).fetchall()
        )
    assert "linter" not in rows[md.RUNS_KEY].lower()
    day = md.COUNTS_PREFIX + _T0.date().isoformat()
    assert json.loads(rows[day]) == {"proposed_exact_copy": 1, "rows": 2, "runs": 1}


def test_the_run_log_is_capped(store) -> None:
    for _ in range(md.RUNS_KEPT + 3):
        _run(store)
    with store._db_lock:
        assert len(md.read_runs(store.db)) == md.RUNS_KEPT


# propose writes no memory row


def test_propose_never_writes_a_memory_row(store) -> None:
    _lesson(store, "old", "Run the linter before every commit", vec=_vec(1.0))
    _lesson(store, "copy", "run the linter before every commit", vec=_vec(1.0))
    _uncertain_pair(store)
    _lesson(store, "tier", "Always say hello", applies="always", vec=[0.0, 0.0, 1.0, 0.0])
    _put(store, "project.kirocrew.pr_9_status", "open")
    _put(store, "project.kirocrew.r1_rule", "a")
    _put(store, "project.kirocrew.r2_rule", "b")
    _episode(store, 1)

    async def merge(_prompt: str) -> object:
        return {"same": True, "merged": "Prefer ripgrep for searching code"}

    before = _dump(store)
    _run(store, merge=merge)
    assert len(_kinds(store)) == 5
    assert _dump(store) == before


def test_read_list_reads_a_read_only_connection(store) -> None:
    from kiro_crew._sqlite_compat import sqlite3

    _lesson(store, "old", "Run the linter before every commit", vec=_vec(1.0))
    _lesson(store, "copy", "run the linter before every commit", vec=_vec(1.0))
    _run(store)
    path = store._db_path
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        listing = md.read_list(conn)
    finally:
        conn.close()
    assert [p["kind"] for p in listing["proposals"]] == [md.KIND_EXACT]
    assert listing["last_run"]["trigger"] == "manual"


# the model step honours the run's bounds


def test_a_slow_model_call_is_cut_at_the_time_cap_and_the_batch_is_read_again(
    store, monkeypatch
) -> None:
    _uncertain_pair(store)
    bounds: list[float] = []

    async def expired(awaitable, timeout):
        # The call is bounded by what is left of the run, and that bound expires.
        bounds.append(timeout)
        awaitable.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(md.asyncio, "wait_for", expired)

    async def merge(_prompt: str) -> object:
        return {"same": True, "merged": "Prefer ripgrep"}

    ticks = iter([0.0, 0.0, 0.0, 100.0])
    receipt = _run(store, merge=merge, clock=lambda: next(ticks, 100.0))
    assert bounds == [md.RUN_SECONDS]
    assert (receipt.stopped, receipt.rows, receipt.model_failed) == ("time", 0, 1)
    with store._db_lock:
        assert md.read_state(store.db)["cursor"] == ["", ""]


def test_a_chat_that_starts_before_a_model_call_stops_the_run(store) -> None:
    _uncertain_pair(store)
    calls = iter([False])

    async def merge(_prompt: str) -> object:
        raise AssertionError("the chat had started")

    receipt = _run(store, should_stop=lambda: next(calls, True), merge=merge)
    assert (receipt.stopped, receipt.rows, receipt.model_calls) == ("chat", 0, 0)


def test_a_manual_request_waits_when_no_store_is_open(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(md, "configured_mode", lambda: "propose")
    monkeypatch.setattr(md, "_data_home", lambda: tmp_path)
    monkeypatch.setattr(md._dedup, "automatic_writes_off", lambda: False)
    monkeypatch.setattr(md, "open_stores", lambda _o: [])
    md.request_manual_run(tmp_path)
    assert asyncio.run(md.gateway_visit(_orchestrator())) == 0
    assert (tmp_path / md.REQUEST_FILE).exists()


@pytest.mark.parametrize(
    ("member", "want"), [(True, {"memory_store": "member-alice"}), (False, {}), (None, None)]
)
def test_a_private_store_merges_through_its_own_session(member, want) -> None:
    seen: list[dict] = []

    async def call(prompt: str, **kwargs: Any) -> object:
        seen.append(kwargs)
        return {}

    orchestrator = SimpleNamespace(consolidator=SimpleNamespace(_call_llm=call))
    merge = md._consolidation_merge(orchestrator, "member-alice", member)
    if want is None:
        assert merge is None
        return
    assert merge is not None
    asyncio.run(merge("p"))
    assert seen == [want]


def test_dream_merge_defers_cleanly_under_the_usage_pause(store, monkeypatch) -> None:
    from kiro_crew import history_consolidation_pass as consolidation_pass

    _uncertain_pair(store)
    consolidator = SimpleNamespace(_sessions=object())

    async def call(prompt: str, **kwargs: Any) -> object:
        return await consolidation_pass._call_llm(consolidator, prompt, **kwargs)

    orchestrator = SimpleNamespace(consolidator=SimpleNamespace(_call_llm=call))
    merge = md._consolidation_merge(orchestrator, "default", False)
    assert merge is not None
    monkeypatch.setattr(
        "kiro_crew.usage_pause_rule.paused_until", lambda _now=None: time.time() + 3600
    )

    receipt = _run(store, merge=merge)

    assert (receipt.stopped, receipt.rows) == ("usage_pause", 0)
    assert (receipt.model_calls, receipt.model_failed, receipt.model_tokens) == (0, 0, 0)
    with store._db_lock:
        assert md.read_state(store.db)["cursor"] == ["", ""]


@pytest.mark.parametrize("answer", [{"same": False}, None])
def test_an_unmerged_rule_tier_pair_is_still_proposed_on_topic(store, answer) -> None:
    _lesson(store, "a", "Prefer ripgrep when searching code", applies="always", vec=[0, 1, 0, 0])
    _lesson(
        store,
        "b",
        "Use ripgrep for searching the code",
        applies="always",
        vec=[0.0, 0.92, 0.0, math.sqrt(1 - 0.92**2)],
    )

    async def merge(_prompt: str) -> object:
        return answer

    _run(store, merge=merge if answer is not None else None)
    tiers = sorted(k for ks in _kinds(store).get(md.KIND_TIER, []) for k in ks)
    assert tiers == ["lesson.a", "lesson.b"]
    assert md.KIND_UNCERTAIN not in _kinds(store)


def test_a_failing_store_does_not_stop_the_others(tmp_path, monkeypatch, store) -> None:
    monkeypatch.setattr(md, "configured_mode", lambda: "propose")
    monkeypatch.setattr(md, "_data_home", lambda: tmp_path)
    monkeypatch.setattr(md._dedup, "automatic_writes_off", lambda: False)
    monkeypatch.setattr(md, "_is_member_store", lambda _n: False)

    class Broken:
        @property
        def _db_lock(self):
            raise RuntimeError("store unavailable")

    monkeypatch.setattr(md, "open_stores", lambda _o: [("a-broken", Broken()), ("default", store)])
    md.request_manual_run(tmp_path)
    assert asyncio.run(md.gateway_visit(_orchestrator())) == 1
    assert not (tmp_path / md.REQUEST_FILE).exists()


def test_a_copy_with_its_own_not_clause_is_not_proposed(store) -> None:
    _lesson(store, "old", "Run the linter before every commit", vec=_vec(1.0), negative="skip it")
    _lesson(store, "copy", "run the linter before every commit", vec=_vec(1.0))
    _run(store)
    assert md.KIND_EXACT not in _kinds(store)


def test_an_uncertain_pair_with_a_distinct_not_clause_skips_the_model(store) -> None:
    _lesson(store, "a", "Prefer ripgrep when searching code", vec=[0.0, 1.0, 0.0, 0.0])
    _lesson(
        store,
        "b",
        "Use ripgrep for searching the code",
        vec=[0.0, 0.92, 0.0, math.sqrt(1 - 0.92**2)],
        negative="grep -r",
    )

    async def merge(_prompt: str) -> object:
        raise AssertionError("a clause-bearing pair reached the model")

    assert _run(store, merge=merge).model_calls == 0


def test_a_failed_model_call_keeps_the_watermark_and_the_next_run_asks_again(store) -> None:
    _uncertain_pair(store)
    prompts: list[str] = []

    async def failing(prompt: str) -> object:
        prompts.append(prompt)
        raise RuntimeError("not dispatched")

    first = _run(store, merge=failing)
    assert (first.rows, first.model_failed) == (0, 1)
    with store._db_lock:
        assert md.read_state(store.db)["cursor"] == ["", ""]

    async def merge(prompt: str) -> object:
        prompts.append(prompt)
        return {"same": True, "merged": "Prefer ripgrep for searching code"}

    _run(store, merge=merge)
    assert len(prompts) == 2 and prompts[0] == prompts[1]
    assert md.KIND_UNCERTAIN in _kinds(store)


# topic clusters

_WIDE = 8


@pytest.fixture
def wide(tmp_path):
    """A store with 8-d vectors, room for seven rows at one equal pairwise cosine."""
    opened = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=_WIDE)
    opened.init()
    opened.reconcile_embedding_space(_SIG)
    yield opened
    opened.close()


def _spoke(i: int, cos: float) -> list[float]:
    """Spoke *i* of a star: any two spokes have cosine *cos*."""
    vec = [0.0] * _WIDE
    vec[0], vec[i] = math.sqrt(cos), math.sqrt(1 - cos)
    return vec


def _wide_lesson(
    store, key: str, rule: str, vec: list[float], source="consolidation", **extra
) -> None:
    stamp = (_T0 - timedelta(days=100) + timedelta(seconds=next(_tick))).isoformat()
    value = {"rule": rule, "applies": "on_topic", **extra}
    with store._db_lock:
        store.db.execute(
            "INSERT INTO semantic_memory (key, value_json, confidence, source, created_at, "
            "updated_at, is_deleted, embedding) VALUES (?, ?, 0.5, ?, ?, ?, 0, ?)",
            (
                f"lesson.{key}",
                json.dumps(value),
                source,
                stamp,
                stamp,
                struct.pack(f"{_WIDE}f", *vec),
            ),
        )
        store.db.commit()


_TITLES = (
    "Keep pull request titles short",
    "Short titles suit a pull request",
    "Write a short title for each pull request",
    "Pull request titles stay short and plain",
)


def _clusters(store) -> list[dict]:
    return [p for p in _listing(store)["proposals"] if p["kind"] in md.CLUSTER_KINDS]


def test_average_linkage_does_not_chain_a_row_to_the_next() -> None:
    # Single linkage at 0.8 joins all four through the 0.9 links; the mean does not.
    sims = [
        [1.0, 0.9, 0.5, 0.5],
        [0.9, 1.0, 0.9, 0.5],
        [0.5, 0.9, 1.0, 0.9],
        [0.5, 0.5, 0.9, 1.0],
    ]
    assert md.average_linkage(sims, 0.8) == [[0, 1], [2, 3]]


def test_a_topic_cluster_lists_every_row_and_changes_no_memory_row(wide) -> None:
    for n, rule in enumerate(_TITLES, 1):
        _wide_lesson(wide, f"t{n}", rule, _spoke(n, 0.89))
    _wide_lesson(
        wide, "taught", "Pull request titles must be short", _spoke(5, 0.89), "user_explicit"
    )
    _wide_lesson(wide, "far", "Deploy only on weekdays", _spoke(6, 0.0))
    before = _dump(wide)
    receipt = _run(wide)
    assert _dump(wide) == before
    (cluster,) = _clusters(wide)
    assert cluster["kind"] == md.KIND_CLUSTER and cluster["checked"] == "code"
    assert set(cluster["keys"]) == {f"lesson.t{n}" for n in range(1, 5)} | {"lesson.taught"}
    assert cluster["owner_approval"] == ["lesson.taught"]
    assert "lesson.taught" not in cluster["changes"] and len(cluster["changes"]) == 4
    assert cluster["size"] == 5 and cluster["cohesion"] == pytest.approx(0.89, abs=1e-3)
    assert cluster["text"] in (*_TITLES, "Pull request titles must be short")
    assert receipt.model_calls == 0 and receipt.proposed == {md.KIND_CLUSTER: 1}
    # Its rows are claimed: no pair kind takes them and a second run lists nothing new.
    assert set(_kinds(wide)) == {md.KIND_CLUSTER}
    assert _run(wide).proposed == {}
    assert _dump(wide) == before


def test_a_cluster_of_procedure_rules_is_proposed_as_skillify(wide) -> None:
    steps = (
        "Run `gh pr create` alone, then read the PR number from its output",
        "Send gh pr create alone and read the number before any write",
        "After `gh pr create`, wait for its output before gh pr merge",
        "Run gh pr create in one step, then gh pr view in the next",
        "First run `gh pr create` alone; only then read its number",
    )
    for n, rule in enumerate(steps, 1):
        _wide_lesson(wide, f"s{n}", rule, _spoke(n, 0.9))
    before = _dump(wide)
    _run(wide)
    (cluster,) = _clusters(wide)
    assert cluster["kind"] == md.KIND_SKILLIFY and len(cluster["changes"]) == 5
    assert _dump(wide) == before


def _uncertain_cluster(store) -> None:
    for n, rule in enumerate(_TITLES[:3], 1):
        _wide_lesson(store, f"t{n}", rule, _spoke(n, 0.84))


def test_an_uncertain_cluster_goes_to_the_model_within_the_cap(wide) -> None:
    _uncertain_cluster(wide)
    prompts: list[str] = []

    async def merge(prompt: str) -> object:
        prompts.append(prompt)
        return {"same": True, "merged": "Keep pull request titles short"}

    before = _dump(wide)
    receipt = _run(wide, merge=merge)
    assert len(prompts) == 1 and "Rule 3:" in prompts[0] and "Rule 4:" not in prompts[0]
    assert 0 < receipt.model_tokens <= md.MODEL_INPUT_TOKENS
    (cluster,) = _clusters(wide)
    assert cluster["checked"] == "model" and cluster["text"] == "Keep pull request titles short"
    assert _dump(wide) == before


def test_an_uncertain_cluster_waits_without_a_model_or_tokens(wide, monkeypatch) -> None:
    _uncertain_cluster(wide)
    receipt = _run(wide, merge=None)
    assert receipt.clusters_deferred == 1 and _clusters(wide) == []
    monkeypatch.setattr(md, "MODEL_INPUT_TOKENS", 10)

    async def merge(_prompt: str) -> object:
        raise AssertionError("over the cap")

    receipt = _run(wide, merge=merge)
    assert receipt.clusters_deferred == 1 and receipt.model_tokens == 0
    assert _clusters(wide) == []


def test_a_cluster_the_model_declines_is_not_asked_again(wide) -> None:
    _uncertain_cluster(wide)
    prompts: list[str] = []

    async def merge(prompt: str) -> object:
        prompts.append(prompt)
        return {"same": False}

    assert _run(wide, merge=merge).model_declined == 1
    _run(wide, merge=merge)
    assert len(prompts) == 1 and _clusters(wide) == []
    with wide._db_lock:
        assert len(md.read_state(wide.db)["declined_clusters"]) == 1


@pytest.mark.parametrize("answer", [None, [], {"same": True}, {"same": True, "merged": " \n "}])
def test_a_cluster_with_a_failed_model_answer_is_asked_again(wide, answer) -> None:
    _uncertain_cluster(wide)
    prompts: list[str] = []

    async def merge(prompt: str) -> object:
        prompts.append(prompt)
        return answer

    receipts = [_run(wide, merge=merge), _run(wide, merge=merge)]
    assert len(prompts) == 2 and _clusters(wide) == []
    for receipt in receipts:
        assert receipt.model_failed == 1
        assert receipt.clusters_deferred == 1
        assert receipt.model_declined == 0
    with wide._db_lock:
        assert md.read_state(wide.db).get("declined_clusters", []) == []


def test_the_gate_flags_every_owner_row_of_a_cluster() -> None:
    a, b = _row("lesson.a", "keep titles short"), _row("lesson.b", "short titles")
    taught = _row("lesson.t", "titles short", source="user_explicit")
    live = {r.key: r for r in (a, b, taught)}
    keys = list(live)

    def check(
        changes: list[str], flagged: list[str], text: str = "keep titles short"
    ) -> str | None:
        proposal = md.Proposal(
            md.KIND_CLUSTER, keys, changes, text=text, owner_approval=flagged, checked="code"
        )
        return md.gate(proposal, read=set(keys), live=live, claimed=set())

    assert check(["lesson.a", "lesson.b"], ["lesson.t"]) is None
    assert check(keys, ["lesson.t"]) == md.REFUSE_PROTECTED
    assert check(["lesson.a", "lesson.b"], []) == md.REFUSE_PROTECTED
    assert check(["lesson.a", "lesson.b"], ["lesson.t"], "keep titles long") == md.REFUSE_NEW_WORDS
    live["lesson.b"] = _row("lesson.b", "short titles", negative="long ones")
    assert check(["lesson.a", "lesson.b"], ["lesson.t"]) == md.REFUSE_PROTECTED


def test_the_recheck_drops_a_cluster_that_no_longer_holds(wide) -> None:
    for n, rule in enumerate(_TITLES[:3], 1):
        _wide_lesson(wide, f"t{n}", rule, _spoke(n, 0.89))
    _run(wide)
    listed = _clusters(wide)
    assert len(listed) == 1
    with wide._db_lock:
        # A re-embed moves one row away without touching its text or stamp.
        wide.db.execute(
            "UPDATE semantic_memory SET embedding = ? WHERE key = 'lesson.t3'",
            (struct.pack(f"{_WIDE}f", *_spoke(3, 0.0)),),
        )
        wide.db.commit()
        kept, dropped = md.recheck(wide, listed)
    assert kept == [] and dropped == {md.DROP_RULES: 1}


def test_a_cluster_keeps_a_not_clause_row_and_leaves_out_another_tier(wide) -> None:
    for n, rule in enumerate(_TITLES[:3], 1):
        _wide_lesson(wide, f"t{n}", rule, _spoke(n, 0.89))
    _wide_lesson(wide, "clause", _TITLES[3], _spoke(4, 0.89), negative="a long title")
    _wide_lesson(
        wide, "always", "Pull request titles must be short", _spoke(5, 0.89), applies="always"
    )
    _run(wide)
    (cluster,) = _clusters(wide)
    assert set(cluster["keys"]) == {"lesson.t1", "lesson.t2", "lesson.t3", "lesson.clause"}
    assert cluster["keeps_clause"] == ["lesson.clause"]
    assert set(cluster["changes"]) == {"lesson.t1", "lesson.t2", "lesson.t3"}


def test_a_cluster_prompt_never_quotes_an_owner_row_and_is_capped(wide, monkeypatch) -> None:
    _uncertain_cluster(wide)
    _wide_lesson(
        wide, "taught", "Titles of pull requests are short", _spoke(4, 0.84), "user_explicit"
    )
    monkeypatch.setattr(md, "CLUSTER_PROMPT_ROWS", 2)
    prompts: list[str] = []

    async def merge(prompt: str) -> object:
        prompts.append(prompt)
        return {"same": True, "merged": "Keep pull request titles short"}

    _run(wide, merge=merge)
    (prompt,) = prompts
    assert "Titles of pull requests" not in prompt
    assert "Rule 2:" in prompt and "Rule 3:" not in prompt
    (cluster,) = _clusters(wide)
    assert cluster["owner_approval"] == ["lesson.taught"] and len(cluster["keys"]) == 4
    # Only the rows the model was shown may change.
    assert len(cluster["changes"]) == 2


def test_a_model_sentence_the_gate_refuses_is_not_asked_again(wide) -> None:
    _uncertain_cluster(wide)
    prompts: list[str] = []

    async def merge(prompt: str) -> object:
        prompts.append(prompt)
        return {"same": True, "merged": "Keep pull request titles tiny"}

    assert _run(wide, merge=merge).refused == {md.REFUSE_NEW_WORDS: 1}
    _run(wide, merge=merge)
    assert len(prompts) == 1 and _clusters(wide) == []
