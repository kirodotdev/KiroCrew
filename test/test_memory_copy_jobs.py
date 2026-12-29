"""A copy of any size as one copy job, kept in the target store (``memory_copy_job``).

A page sends Start and Undo through ``/api/memory/copy-jobs/*``; the gateway's
scheduler copies and undoes in small steps, to the end. These tests pin what
the plain shape promises: Start records the selection and the source's cutoff
without reading it, each step takes a bounded window and a few rows, rows added
after Start are not copied, "already there" means the same value, Undo works
while the copy runs, the recall caches drop at most every 30 s, counts live on
the job row, a busy store is never a failure, and a killed gateway's copy or
undo finishes with no page.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_copy_job as jobs
from kiro_crew import memory_copy_source, memory_edit, memory_schema
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard import memory_copy_scheduler as scheduler
from kiro_crew.dashboard.handlers import memory_copy_jobs as routes
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.xdist_group("member_memory_api")

env = _member_env

ALL = {"query": {"q": "", "kind": "all"}, "exclude": []}
REPO = Path(__file__).resolve().parents[1]
#: A step size larger than any test store, so a driven job takes few steps.
BIG_STEP = 64


def _fill(store, count, prefix="project", start=0):
    """*count* facts in one transaction."""
    now = datetime.now(timezone.utc).isoformat()
    with store._db_lock:
        for index in range(start, start + count):
            store.db.execute(
                memory_schema.semantic_insert(store._lineage),
                memory_schema.semantic_insert_params(
                    store._lineage,
                    f"{prefix}.k{index:05d}",
                    json.dumps(f"value {index}"),
                    1.0,
                    "user_explicit",
                    now,
                ),
            )
        store.db.commit()


async def _call(env, handler, body=None, query=None):
    response = await handler(request(env, body=body, query=query, owner=True))
    return response.status, json.loads(response.text)


async def _epoch(env, store="member-alice"):
    return await asyncio.to_thread(jobs.store_epoch, env.tiers[store])


async def _start(env, action="press-0001", epoch=None, source="member-bob", **what):
    what = what or {"selection": ALL}
    epoch = await _epoch(env) if epoch is None else epoch
    body = {
        "source_store": source,
        "store": "member-alice",
        "action_id": action,
        "epoch": epoch,
        **what,
    }
    return await _call(env, routes.api_memory_copy_job_start, body)


async def _view(env, job):
    alice = env.tiers["member-alice"]
    return await asyncio.to_thread(
        jobs.get, alice, job["job_id"], scheduler.live_check("member-alice")
    )


def _source(env, job):
    return env.tiers["" if job["source_store"] == "default" else job["source_store"]]


async def _group(env, job, limit=BIG_STEP):
    """One copy step as the scheduler runs it; returns the job's view after it."""
    alice = env.tiers["member-alice"]
    head = await asyncio.to_thread(jobs.header, alice, job["job_id"])
    await asyncio.to_thread(
        scheduler.copy_group, alice, _source(env, job), job["source_store"], head, limit
    )
    return await _view(env, job)


async def _undo_step(env, job, limit=BIG_STEP):
    alice = env.tiers["member-alice"]
    head = await asyncio.to_thread(jobs.header, alice, job["job_id"])
    await asyncio.to_thread(jobs.undo_group, alice, job["job_id"], head["version"], limit)
    return await _view(env, job)


async def _drive(env, job, limit=BIG_STEP):
    while job["phase"] == "running":
        job = await _group(env, job, limit)
    while job["phase"] == "undoing":
        job = await _undo_step(env, job, limit)
    return job


async def _undo(env, job, epoch=None):
    """Press Undo the way the page does: the run and epoch the row showed."""
    body = {
        "store": "member-alice",
        "job_id": job["job_id"],
        "epoch": job["store_epoch"] if epoch is None else epoch,
        "run": job["run"],
    }
    return await _call(env, routes.api_memory_copy_job_undo, body)


def _rows(store, sql, params=()):
    with store._db_lock:
        return store.db.execute(sql, params).fetchall()


def _counts(store):
    tables = ("memory_copy_jobs", "memory_copy_job_slices", "memory_copy_job_actions")
    return {table: _rows(store, f"SELECT count(*) FROM {table}")[0][0] for table in tables}


def _schema(store):
    """Every table, index and view the store's file holds, by name."""
    return {row[0] for row in _rows(store, "SELECT name FROM sqlite_schema")}


def _keys(store, prefix="project."):
    return {
        row[0]
        for row in _rows(
            store,
            "SELECT key FROM memory_items WHERE key LIKE ? AND is_deleted = 0",
            (prefix + "%",),
        )
    }


async def _resolved(env, name):
    return env.tiers.get(name)


async def _run_scheduler(env, resolve=None, limit=None):
    """A fresh gateway's scheduler, finding work from the headers alone, its turns
    driven one after another with no wait (pauses and backoffs skipped), until idle."""
    fresh = scheduler.CopyScheduler(env.state, resolve=resolve or (lambda n: _resolved(env, n)))
    turns = 0
    try:
        await fresh.discover()
        while fresh._queue:
            turns += 1
            assert limit is None or turns <= limit, "the scheduler never went idle"
            await fresh.turn(*next(iter(fresh._queue)))
    finally:
        await fresh.stop()
    return fresh


async def _restart_gateway(env, monkeypatch, job, *, timeout=60.0):
    """Start the dashboard's memory routes the way the gateway does (their registered
    startup), with no page and no manual turn, and wait until *job* is finished."""
    from aiohttp import web

    from kiro_crew.dashboard.routes import memory as memory_routes

    async def resolve(self, name):
        return env.tiers.get(name)

    monkeypatch.setattr(scheduler.CopyScheduler, "_resolve_store", resolve)
    app = web.Application()
    app["state"] = env.state
    memory_routes.register(app)
    assert scheduler.start_scheduler in app.on_startup
    await scheduler.start_scheduler(app)
    try:

        async def finished():
            view = await _view(env, job)
            return view if view["phase"] in jobs.FINISHED_PHASES else None

        return await async_wait_until(finished, timeout=timeout)
    finally:
        await scheduler.stop_scheduler(app)


# ── Start records the selection, not its rows ─────────────────────────────────


@pytest.mark.asyncio
async def test_start_reads_no_source_row_and_pins_the_cutoff(env, monkeypatch):
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    _fill(bob, 40)

    def no_scan(*_args, **_kwargs):
        raise AssertionError("Start read the selection")

    monkeypatch.setattr(memory_edit, "_rows", no_scan)
    status, data = await _start(env)
    assert status == 200, data
    job = data["job"]
    top = _rows(bob, "SELECT min(rowid), max(rowid) FROM memory_items")[0]
    # The span is the source's rowid range at Start, not a count of what matches.
    assert (job["span"], job["checked"], job["copied"], job["percent"]) == (
        top[1] - top[0] + 1,
        0,
        0,
        0,
    )
    assert job["cutoff"] is True and job["actions"] == ["undo"]
    assert _rows(alice, "SELECT count(*) FROM memory_copy_job_items")[0][0] == 0


@pytest.mark.parametrize("why", ["provider", "epoch", "empty"])
@pytest.mark.asyncio
async def test_a_refused_start_on_a_never_copied_target_writes_no_schema(env, why, monkeypatch):
    """A press the store refuses leaves the target file as it was: no job tables,
    no indexes on its memories, whatever the refusal."""
    alice = env.tiers["member-alice"]
    before = _schema(alice)
    assert not any(
        name.startswith(("memory_copy_", "idx_mi_copy", "idx_mi_episode")) for name in before
    )
    if why != "empty":
        _fill(env.tiers["member-bob"], 6)
    if why == "provider":
        monkeypatch.setattr(
            scheduler, "copy_allowed", lambda target, source, snapshot=None: "provider_active"
        )
    status, data = await _start(env, action="press-none", epoch="0" * 32 if why == "epoch" else "")
    assert status >= 400, data
    assert (
        data["code"]
        == {
            "provider": "copy_not_allowed",
            "epoch": "copy_epoch_changed",
            "empty": "copy_nothing_matched",
        }[why]
    ), data
    assert _schema(alice) == before


@pytest.mark.asyncio
async def test_the_same_press_twice_is_one_copy(env):
    _fill(env.tiers["member-bob"], 30)
    status, first = await _start(env, action="press-same")
    assert status == 200, first
    status, again = await _start(env, action="press-same")
    assert status == 200, again
    assert again["job"]["job_id"] == first["job"]["job_id"]
    assert len(await asyncio.to_thread(jobs.jobs, env.tiers["member-alice"])) == 1


@pytest.mark.asyncio
async def test_a_second_copy_of_a_running_pair_is_refused_and_writes_nothing(env):
    """Two tabs that read the empty epoch before the first copy: the second is shown
    the running copy, not "memory changed", and writes nothing."""
    _fill(env.tiers["member-bob"], 30)
    _status, first = await _start(env, action="press-tab1", epoch="")
    before = _counts(env.tiers["member-alice"])
    status, second = await _start(env, action="press-tab2", epoch="")
    assert (status, second["code"]) == (409, "copy_job_unfinished")
    assert second["job"]["job_id"] == first["job"]["job_id"]
    assert second["job"]["state"] == "copying"
    assert _counts(env.tiers["member-alice"]) == before


@pytest.mark.asyncio
async def test_a_lost_reply_resolves_to_the_original_press_even_when_the_source_is_gone(
    env, monkeypatch
):
    _fill(env.tiers["member-bob"], 10)
    _status, first = await _start(env, action="press-lost")

    async def gone(*_args, **_kwargs):
        raise OSError("source gone")

    monkeypatch.setattr(routes, "vector_memory_for_store", gone)
    status, again = await _start(env, action="press-lost")
    assert status == 200, again
    assert again["job"]["job_id"] == first["job"]["job_id"]


# ── small steps ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_step_takes_at_most_its_rows_and_its_window(env, monkeypatch):
    bob = env.tiers["member-bob"]
    _fill(bob, 20)
    _fill(bob, 30, prefix="other")
    rowids = [row[0] for row in _rows(bob, "SELECT rowid FROM memory_items ORDER BY rowid")]
    _status, data = await _start(env, selection={"query": {"q": "", "kind": "all"}, "exclude": []})
    first = await _group(env, data["job"], limit=3)
    # Three rows, and the cursor stops at the third: the rest of its window waits.
    assert (first["copied"], first["checked"]) == (3, rowids[2] - (rowids[0] - 1))
    # A filter that matches rows far apart: one step reads one window, never the store.
    monkeypatch.setattr(memory_copy_source, "WINDOW_ROWS", 7)
    sparse = {"query": {"q": "other", "kind": "all"}, "exclude": []}
    _status, data = await _start(env, action="press-sparse", source="member-bob", selection=sparse)
    assert data.get("code") == "copy_job_unfinished"  # the first copy of the pair still runs
    await _drive(env, first)
    _status, data = await _start(env, action="press-sparse2", selection=sparse)
    head = await asyncio.to_thread(jobs.header, env.tiers["member-alice"], data["job"]["job_id"])
    step = await asyncio.to_thread(
        scheduler.plan_step, bob, env.tiers["member-alice"], head, BIG_STEP
    )
    lo = head["cursor"]["items"]
    assert step["cursor"]["items"] == lo + 7 and step["rows"] == []


@pytest.mark.parametrize("store", ["member-bob", ""])
def test_a_window_reads_the_same_summaries_as_the_list(env, store):
    """A step's window reads its rows by rowid, not through the list's views: the
    summaries (kind, id, facets, dates, scores) must come out the same."""
    tier = env.tiers[store]
    _fill(tier, 3)
    tier.set_semantic("lesson.review", "Run the gate", 1.0, "user_explicit")
    assert tier.write_episodic("a windowed episode to compare", defer_embedding=True)
    query = memory_edit._query({})
    with tier._db_lock:
        listed = {(s["kind"], s["id"]): s for s in memory_edit._rows(tier, query, summaries=True)}
        windowed = {}
        for table in memory_copy_source.tables(tier):
            for summary in memory_edit._rows(tier, query, summaries=True, window=(table, 0, 10**9)):
                summary.pop("rowid"), summary.pop("meta_updated_at")
                windowed[(summary["kind"], summary["id"])] = summary
    assert windowed == listed and len(listed) == 5


@pytest.mark.asyncio
async def test_rows_added_after_start_are_not_copied(env):
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    _fill(bob, 12)
    _status, data = await _start(env)
    _fill(bob, 5, start=100)  # after Start
    done = await _drive(env, data["job"], limit=4)
    assert (done["phase"], done["copied"], done["percent"]) == ("done", 12, 100)
    assert _keys(alice) == {f"project.k{index:05d}" for index in range(12)}


@pytest.mark.asyncio
async def test_global_memory_pins_its_facts_and_its_episodes_apart(env):
    """Global memory keeps facts and episodes in two tables: each has its own cutoff."""
    glob, alice = env.tiers[""], env.tiers["member-alice"]
    glob.set_semantic("project.before", "fact before", 1.0, "user_explicit")
    assert glob.write_episodic("episode before", defer_embedding=True)
    _status, data = await _start(env, source="default")
    assert data["job"]["cutoff"], data
    glob.set_semantic("project.after", "fact after", 1.0, "user_explicit")
    assert glob.write_episodic("episode after", defer_embedding=True)
    done = await _drive(env, data["job"], limit=1)
    assert (done["phase"], done["copied"]) == ("done", 2), done
    assert _keys(alice) == {"project.before"}
    assert [row["text"] for row in alice.get_episodic_list()] == ["episode before"]


@pytest.mark.asyncio
async def test_a_source_restored_since_start_ends_the_copy(env, monkeypatch):
    _fill(env.tiers["member-bob"], 10)
    _status, data = await _start(env)
    await _group(env, data["job"], limit=2)
    real = memory_copy_source._file
    monkeypatch.setattr(memory_copy_source, "_file", lambda store: [*real(store)[:1], -1])
    await _run_scheduler(env, limit=20)
    ended = await _view(env, data["job"])
    assert (ended["state"], ended["reason"], ended["copied"]) == ("ended", "source_restored", 2)
    assert ended["actions"] == ["undo"]


@pytest.mark.asyncio
async def test_a_selected_row_forgotten_after_start_counts_as_deleted(env):
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    _fill(bob, 6)
    bob.delete_semantic("project.k00000", "user_explicit")  # before Start: never selected
    # Set, not slept: on a coarse clock the forget and Start can share one tick.
    with bob._db_lock:
        bob.db.execute(
            "UPDATE memory_record_meta SET updated_at = ? WHERE record_id = ?",
            ("2000-01-01T00:00:00+00:00", "key:project.k00000"),
        )
        bob.db.commit()
    _status, data = await _start(env)
    bob.delete_semantic("project.k00003", "user_explicit")  # after Start, before reached
    done = await _drive(env, data["job"], limit=2)
    assert (done["copied"], done["deleted"]) == (4, 1), done
    assert "project.k00003" not in _keys(alice)


# ── "already there" is the same memory ────────────────────────────────────────


@pytest.mark.asyncio
async def test_already_there_is_the_same_value_and_the_target_keeps_its_own(env):
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    for key, value in (("same", "one"), ("other", "bob's"), ("forgot", "x"), ("new", "y")):
        bob.set_semantic(f"project.{key}", value, 1.0, "user_explicit")
    alice.set_semantic("project.same", "one", 1.0, "user_explicit")
    alice.set_semantic("project.other", "alice's", 1.0, "user_explicit")
    alice.set_semantic("project.forgot", "x", 1.0, "user_explicit")
    alice.delete_semantic("project.forgot", "user_explicit")
    assert bob.write_episodic("an episode both have", defer_embedding=True)
    assert alice.write_episodic("an episode both have", defer_embedding=True)
    _status, data = await _start(env)
    done = await _drive(env, data["job"])
    assert (done["copied"], done["existing"], done["kept_own"]) == (1, 2, 2), done
    assert json.loads(alice.get_semantic("project.other")["value_json"]) == "alice's"
    assert alice.get_semantic("project.forgot") is None


@pytest.mark.asyncio
async def test_a_boolean_and_a_number_are_not_the_same_value(env):
    """JSON true and 1 differ, nested too: the target keeps its own, untouched."""
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    bob.set_semantic("project.flags", {"enabled": [True]}, 1.0, "user_explicit")
    alice.set_semantic("project.flags", {"enabled": [1]}, 1.0, "user_explicit")
    before = alice.get_semantic("project.flags")["value_json"]
    _status, data = await _start(env)
    done = await _drive(env, data["job"])
    assert (done["copied"], done["existing"], done["kept_own"]) == (0, 0, 1), done
    assert alice.get_semantic("project.flags")["value_json"] == before


@pytest.mark.asyncio
async def test_the_episode_lookup_indexes_are_built_before_the_first_step_not_at_start(env):
    alice = env.tiers["member-alice"]
    assert env.tiers["member-bob"].write_episodic("one episode", defer_embedding=True)
    _status, data = await _start(env)
    assert not {"idx_mi_copy_origin", "idx_mi_episode_text"} & _schema(alice)
    await _group(env, data["job"])
    # The exact-text check every episode write makes reads the index, not every episode.
    plan = _rows(
        alice,
        "EXPLAIN QUERY PLAN SELECT 1 FROM episodic_memories WHERE is_deleted = 0 AND text = ?",
        ("x",),
    )
    assert "idx_mi_episode_text" in " ".join(str(row[-1]) for row in plan)
    plan = _rows(
        alice,
        "EXPLAIN QUERY PLAN SELECT id FROM memory_items WHERE json_valid(derived_from) "
        "AND json_extract(derived_from, '$.item_id') = ? AND kind = 'episode'",
        ("x",),
    )
    assert "idx_mi_copy_origin" in " ".join(str(row[-1]) for row in plan)


# ── the scheduler: pauses, pacing, busy, disk full ────────────────────────────


def test_a_turn_steps_for_its_time_with_a_pause_between_steps(monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, scheduler)

    def step(job):
        clock.advance(scheduler.TURN_SECS / 4)
        return {**job, "version": job["version"] + 1}

    after = scheduler.run_steps(step, {"phase": "running", "version": 1})
    # Steps until the turn's time is up, each one after a pause.
    assert after["version"] == 5 and clock.sleeps == (scheduler.PAUSE_SECS,) * 3


@pytest.mark.asyncio
async def test_a_copy_step_and_an_undo_step_take_their_fixed_rows(env, monkeypatch):
    """A copy step writes COPY_STEP_ROWS rows and an undo step forgets UNDO_STEP_ROWS,
    and the job waits PAUSE_SECS before its next turn."""
    _fill(env.tiers["member-bob"], 40)
    _status, data = await _start(env)
    key = ("member-alice", data["job"]["job_id"])
    monkeypatch.setattr(scheduler, "TURN_SECS", 0.0)  # one step a turn
    fresh = scheduler.CopyScheduler(env.state, resolve=lambda n: _resolved(env, n))
    try:
        before = asyncio.get_running_loop().time()
        await fresh.turn(*key)
        # The job waits before its next step, so the bot's own writes go first.
        assert fresh._queue[key] >= before + scheduler.PAUSE_SECS * 0.9
        view = await _view(env, data["job"])
        assert view["copied"] == scheduler.COPY_STEP_ROWS
        status, undo = await _undo(env, view)
        assert status == 200 and not undo["stale"], undo
        await fresh.turn(*key)
        view = await _view(env, data["job"])
        assert view["undo"]["forgot"] == scheduler.UNDO_STEP_ROWS
    finally:
        await fresh.stop()


@pytest.mark.asyncio
async def test_a_busy_store_is_never_a_failed_try(env, monkeypatch):
    _fill(env.tiers["member-bob"], 5)
    _status, data = await _start(env)
    real, busy = jobs._begin_now, iter(range(scheduler.MAX_TRIES * 3))

    def sometimes(db):
        if next(busy, None) is not None:
            raise jobs.StoreBusy("database is locked")
        return real(db)

    monkeypatch.setattr(jobs, "_begin_now", sometimes)
    await _run_scheduler(env, limit=200)
    done = await _view(env, data["job"])
    assert (done["phase"], done["copied"]) == ("done", 5), done


@pytest.mark.asyncio
async def test_a_full_disk_ends_with_its_own_reason(env, monkeypatch):
    _fill(env.tiers["member-bob"], 5)
    _status, data = await _start(env)

    def full(*_args, **_kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(jobs, "advance", full)
    await _run_scheduler(env, limit=20)
    ended = await _view(env, data["job"])
    assert (ended["state"], ended["reason"]) == ("ended", "disk_full"), ended


@pytest.mark.asyncio
async def test_the_recall_caches_drop_at_most_every_30_seconds_and_at_the_end(env, monkeypatch):
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    for index in range(6):
        assert bob.write_episodic(f"a recalled episode {index}", defer_embedding=True)
    clock = ManualClock()
    clock.install(monkeypatch, jobs)
    drops = []
    monkeypatch.setattr(alice, "invalidate_episode_content", lambda: drops.append(1))
    # The per-row writer must not drop the scoring set on its own either.
    row_drops = []
    monkeypatch.setattr(alice, "_invalidate_episodic_scoring", lambda: row_drops.append(1))
    alice._copy_dropped_at = clock.monotonic()
    _status, data = await _start(env)
    job = await _group(env, data["job"], limit=1)
    job = await _group(env, job, limit=1)
    assert drops == []  # two commits inside 30 s: no rebuild for the recalls in between
    assert row_drops == []
    clock.advance(jobs.CACHE_DROP_SECS)
    job = await _group(env, job, limit=1)
    assert drops == [1]
    done = await _drive(env, job, limit=1)
    assert done["phase"] == "done" and len(drops) == 2  # and once at the end


# ── counts and progress come from the job row ─────────────────────────────────


@pytest.mark.asyncio
async def test_a_status_read_takes_its_counts_and_progress_from_the_job_row(env):
    _fill(env.tiers["member-bob"], 10)
    _status, data = await _start(env)
    alice = env.tiers["member-alice"]
    mid = await _group(env, data["job"], limit=4)
    assert 0 < mid["percent"] < 100 and mid["percent"] == mid["checked"] * 100 // mid["span"]
    with alice._db_lock:
        alice.db.execute("DELETE FROM memory_copy_job_items")
        alice.db.commit()
    again = await _view(env, mid)
    assert (again["copied"], again["undo"]["left"]) == (4, 4)


# ── Undo ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_undo_while_copying_stops_the_copy_and_removes_only_what_it_wrote(env):
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    _fill(bob, 20)
    alice.set_semantic("project.k00001", "value 1", 1.0, "user_explicit")  # alice's own
    _status, data = await _start(env)
    shown = await _group(env, data["job"], limit=3)
    later = await _group(env, shown, limit=3)  # more steps commit after the page read
    assert later["version"] != shown["version"] and later["copied"] >= 5
    status, undo = await _undo(env, shown)
    assert status == 200 and not undo["stale"], undo
    assert undo["job"]["phase"] == "undoing"
    # A step planned from before the undo writes nothing.
    head = await asyncio.to_thread(jobs.header, alice, shown["job_id"])
    stale = await asyncio.to_thread(
        scheduler.copy_group, alice, bob, "member-bob", {**head, "phase": "running"}, 3
    )
    assert stale["stale"] is True
    done = await _drive(env, undo["job"])
    assert (done["phase"], done["undo"]["forgot"]) == ("undone", later["copied"])
    assert _keys(alice) == {"project.k00001"}


@pytest.mark.asyncio
async def test_an_undo_from_an_older_run_removes_nothing(env):
    _fill(env.tiers["member-bob"], 6)
    _status, started = await _start(env, action="press-stale")
    job = await _drive(env, started["job"])
    status, data = await _undo(env, job)
    assert status == 200 and not data["stale"]
    status, again = await _undo(env, job)  # the same view, sent again
    assert status == 200 and again["stale"] is True
    assert again["job"]["run"] == job["run"] + 1


@pytest.mark.asyncio
async def test_copying_again_skips_what_is_there_and_only_the_creating_copy_undoes_it(env):
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    for index in range(3):
        assert bob.write_episodic(f"bob episode {index}", defer_embedding=True)
    assert alice.write_episodic("alice had this before", defer_embedding=True)
    _status, first = await _start(env, action="press-twice1")
    first = await _drive(env, first["job"])
    assert (first["copied"], first["existing"]) == (3, 0)
    _status, second = await _start(env, action="press-twice2")
    second = await _drive(env, second["job"])
    assert (second["copied"], second["existing"]) == (0, 3)
    assert second["actions"] == []  # it made nothing, so it has nothing to undo

    def episodes():
        return sorted(row["text"] for row in alice.get_episodic_list())

    assert episodes() == ["alice had this before", *[f"bob episode {i}" for i in range(3)]]
    first = await _view(env, first)
    status, data = await _undo(env, first)
    assert status == 200 and not data["stale"], data
    await _drive(env, data["job"])
    assert episodes() == ["alice had this before"]


@pytest.mark.asyncio
async def test_an_undo_keeps_a_copy_edited_since(env):
    _fill(env.tiers["member-bob"], 3)
    _status, started = await _start(env, action="press-edit")
    job = await _drive(env, started["job"])
    alice = env.tiers["member-alice"]
    alice.set_semantic("project.k00001", "edited by the owner", 1.0, "user_explicit")
    status, data = await _undo(env, job)
    assert status == 200, data
    done = await _drive(env, data["job"])
    assert (done["undo"]["forgot"], done["undo"]["kept"]) == (2, 1)
    assert alice.get_semantic("project.k00001") is not None


def _revision(store, key):
    rows = list(memory_edit._rows(store, memory_edit._query({}), [("fact", key)]))
    return rows[0]["revision"]


@pytest.mark.parametrize(
    "facets",
    [{"surface": "web"}, {"crew": "crew-b"}, {"scope": "project"}, {"session_key": "chat-9"}],
    ids=["surface", "crew", "scope", "session_key"],
)
@pytest.mark.asyncio
async def test_an_undo_keeps_a_copy_whose_facets_were_restamped(env, facets):
    _fill(env.tiers["member-bob"], 2)
    _status, started = await _start(env, action="press-facet")
    job = await _drive(env, started["job"])
    alice = env.tiers["member-alice"]
    key = "project.k00000"
    copied = alice.get_semantic(key)
    before = _revision(alice, key)
    refused = alice.set_semantic(
        key,
        json.loads(copied["value_json"]),
        copied["confidence"],
        copied["source"],
        facets=memory_schema.MemoryFacets(**facets),
        defer_embedding=True,
    )
    assert refused is None, refused
    # The revision hash covers the four facets too, and the receipt keeps
    # them as well: either check alone keeps a re-stamped copy.
    assert _revision(alice, key) != before
    status, data = await _undo(env, job)
    assert status == 200, data
    done = await _drive(env, data["job"])
    assert (done["undo"]["forgot"], done["undo"]["kept"]) == (1, 1)
    assert alice.get_semantic(key) is not None


def _clear(env):
    alice = env.tiers["member-alice"]
    jobs.ensure_schema(alice)
    with alice._db_lock:
        for table in (
            "memory_copy_job_items",
            "memory_copy_job_slices",
            "memory_copy_job_actions",
            "memory_copy_jobs",
        ):
            alice.db.execute(f"DELETE FROM {table}")
        alice.db.execute("DELETE FROM memory_items WHERE key LIKE 'project.%'")
        alice.db.commit()
    alice.invalidate_semantic_content()


async def _make(env, name, press):
    """A job in state *name*, built the way the server gets there."""
    _clear(env)
    _status, started = await _start(env, action=f"press-{press:04d}")
    job = started["job"]
    if name == "copying":
        return await _group(env, job, limit=3)
    if name == "ended":
        job = await _group(env, job, limit=3)
        path = env.home / "memory_stores" / "member-alice" / "memory.db"
        await asyncio.to_thread(jobs.hold_file, path, "restored")
        return await _view(env, job)
    done = await _drive(env, job)
    if name == "done":
        return done
    _status, data = await _undo(env, done)
    if name == "undoing":
        return data["job"]
    return await _drive(env, data["job"])


STATES = ("copying", "ended", "done", "undoing", "undone")


@pytest.mark.asyncio
async def test_every_undo_a_page_is_offered_succeeds_and_a_blocked_one_says_why(env, monkeypatch):
    _fill(env.tiers["member-bob"], 8)
    real = scheduler.copy_allowed
    offered, press = [], 0
    for name in STATES:
        for blocked in (None, "provider_active"):
            press += 1
            job = await _make(env, name, press)
            assert job["state"] == name, job

            def check(target, source, snapshot=None, blocked=blocked):
                return blocked or real(target, source, snapshot)

            with monkeypatch.context() as patch:
                patch.setattr(scheduler, "copy_allowed", check)
                job = await _view(env, job)
                if name in ("ended", "done") and blocked:
                    # Undo is missing for a reason the row can say.
                    assert (job["actions"], job["blocked"]) == ([], blocked)
                if "undo" not in job["actions"]:
                    continue
                status, data = await _undo(env, job)
            assert status == 200 and not data["stale"], (name, blocked, data)
            offered.append((name, blocked))
    assert offered == [("copying", None), ("ended", None), ("done", None)]


# ── a killed gateway's copy or undo finishes with no page ─────────────────────

_KILL = textwrap.dedent("""
    import os, signal, sys
    from pathlib import Path
    from kiro_crew.dashboard import memory_copy_scheduler as scheduler
    from kiro_crew.dashboard.handlers import memory_member
    from kiro_crew.vector_memory_member import open_member_database
    from kiro_crew import memory_copy_job as jobs

    home, job_id, when = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    stores = home / "memory_stores"
    alice = open_member_database(
        stores / "member-alice" / "memory.db", member_id="alice", store_id="member-alice"
    )
    bob = open_member_database(
        stores / "member-bob" / "memory.db", member_id="bob", store_id="member-bob"
    )
    if when == "mid-step":
        real, seen = memory_member.copy_source_row, []

        def dies(*args, **kwargs):
            seen.append(1)
            if len(seen) == 3:
                os.kill(os.getpid(), signal.SIGKILL)
            return real(*args, **kwargs)

        memory_member.copy_source_row = dies
    head = jobs.header(alice, job_id)
    scheduler.copy_group(alice, bob, "member-bob", head, 10)
    os.kill(os.getpid(), signal.SIGKILL)  # after the first of several commits
    """)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL")
@pytest.mark.parametrize("when", ["mid-step", "after-first-commit"])
@pytest.mark.asyncio
async def test_a_killed_copy_finishes_after_restart_with_no_page(env, when, monkeypatch):
    _fill(env.tiers["member-bob"], 25)
    _status, started = await _start(env, action="press-kill")
    job = started["job"]
    run = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", _KILL, str(env.home), job["job_id"], when],
        cwd=env.home,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: the child's own bound, half the test's timeout so it reports first
    )
    assert run.returncode == -9, run.stderr
    after = await _view(env, job)
    if when == "mid-step":
        assert (after["checked"], after["copied"]) == (0, 0)
    else:
        assert 0 < after["checked"] < after["span"] and after["phase"] == "running"
    done = await _restart_gateway(env, monkeypatch, job)
    assert done["phase"] == "done", done
    assert done["copied"] + done["existing"] == 25
    assert len(_keys(env.tiers["member-alice"])) == done["copied"] == 25


@pytest.mark.asyncio
async def test_an_undo_cut_short_finishes_after_restart_with_no_page(env, monkeypatch):
    _fill(env.tiers["member-bob"], 10)
    _status, started = await _start(env, action="press-undokill")
    job = await _drive(env, started["job"])
    _status, data = await _undo(env, job)
    partial = await _undo_step(env, data["job"], limit=4)
    assert partial["phase"] == "undoing" and 0 < partial["undo"]["forgot"] < 10
    undone = await _restart_gateway(env, monkeypatch, job)
    assert (undone["phase"], undone["undo"]["forgot"]) == ("undone", 10)


# ── a copy that cannot go on ends with its reason and keeps Undo ──────────────


@pytest.mark.parametrize("reason", ["restored", "bot_deleted"])
@pytest.mark.asyncio
async def test_a_restore_or_delete_ends_the_copy_and_refuses_an_old_undo(env, reason):
    _fill(env.tiers["member-bob"], 10)
    _status, started = await _start(env, action="press-epoch")
    shown = await _group(env, started["job"], limit=4)
    path = env.home / "memory_stores" / "member-alice" / "memory.db"
    assert await asyncio.to_thread(jobs.hold_file, path, reason) == 1
    now = await _view(env, shown)
    assert (now["state"], now["reason"], now["copied"]) == ("ended", reason, 4)
    assert now["actions"] == ["undo"]
    # The page's view from before names the old epoch: refused with the current view.
    status, data = await _undo(env, {**now, "store_epoch": shown["store_epoch"]})
    assert (status, data["code"]) == (409, "copy_epoch_changed"), data
    assert data["job"]["store_epoch"] == now["store_epoch"]
    # No step writes after the end.
    head = await asyncio.to_thread(jobs.header, env.tiers["member-alice"], now["job_id"])
    after = await asyncio.to_thread(
        scheduler.copy_group,
        env.tiers["member-alice"],
        env.tiers["member-bob"],
        "member-bob",
        {**head, "phase": "running"},
        4,
    )
    assert after["stale"] is True and (await _view(env, now))["copied"] == 4
    status, data = await _undo(env, now)
    assert status == 200 and not data["stale"], data
    undone = await _drive(env, data["job"])
    assert undone["undo"]["forgot"] == 4


@pytest.mark.asyncio
async def test_a_copy_the_scheduler_cannot_take_further_ends_and_keeps_undo(env, monkeypatch):
    _fill(env.tiers["member-bob"], 10)
    _status, started = await _start(env, action="press-ends")
    await _group(env, started["job"], limit=4)
    real = scheduler.copy_allowed
    monkeypatch.setattr(
        scheduler,
        "copy_allowed",
        lambda target, source, snapshot=None: (
            "source_unavailable" if source is not None else real(target, source, snapshot)
        ),
    )
    await _run_scheduler(env, limit=20)
    ended = await _view(env, started["job"])
    assert (ended["state"], ended["reason"], ended["copied"]) == ("ended", "source_unavailable", 4)
    assert ended["actions"] == ["undo"]
    status, data = await _undo(env, ended)
    assert status == 200, data
    undone = await _drive(env, data["job"])
    assert undone["undo"]["forgot"] == 4
    # The copy's own end stays readable after its undo.
    assert (undone["copy_reason"], undone["percent"] < 100) == ("source_unavailable", True)


@pytest.mark.asyncio
async def test_a_target_that_will_not_open_ends_with_its_reason(env):
    _fill(env.tiers["member-bob"], 10)
    _status, started = await _start(env, action="press-shut")
    await _group(env, started["job"], limit=4)

    async def resolve(name):
        if name == "member-alice":
            raise OSError("cannot open")
        return env.tiers.get(name)

    await _run_scheduler(env, resolve=resolve, limit=20)
    ended = await _view(env, started["job"])
    assert (ended["state"], ended["reason"], ended["copied"]) == ("ended", "repeated_error", 4)


@pytest.mark.asyncio
async def test_a_deleted_bots_kept_memory_says_why_undo_is_off(env):
    _fill(env.tiers["member-bob"], 3)
    _status, started = await _start(env, action="press-kept")
    done = await _drive(env, started["job"])
    assert done["phase"] == "done" and done["actions"] == ["undo"]
    path = env.home / "memory_stores" / "member-alice" / "memory.db"
    (kept,) = await asyncio.to_thread(jobs.jobs_in_file, path)
    assert (kept["actions"], kept["blocked"]) == ([], "bot_deleted")


@pytest.mark.asyncio
async def test_a_running_copy_with_nothing_copied_ends_with_no_button(env):
    _fill(env.tiers["member-bob"], 4)
    _status, started = await _start(env, action="press-hold")
    path = env.home / "memory_stores" / "member-alice" / "memory.db"
    assert await asyncio.to_thread(jobs.hold_file, path, "restored") == 1
    now = await _view(env, started["job"])
    assert (now["phase"], now["reason"], now["run"]) == ("ended", "restored", 2)
    assert now["actions"] == []


# ── schema ────────────────────────────────────────────────────────────────────


def test_the_job_tables_are_rowid_tables_and_undo_reads_its_index(env):
    alice = env.tiers["member-alice"]
    jobs.ensure_schema(alice)
    assert jobs.jobs(alice) == [] and jobs.store_epoch(alice) == ""
    names = _schema(alice)
    assert {"memory_copy_jobs", "memory_copy_job_slices", "memory_copy_job_items"} <= names
    # Each undo step reads only the copies no undo reached yet, not every row before.
    plan = _rows(alice, "EXPLAIN QUERY PLAN " + jobs._UNDO_LEFT_SQL, ("j", 65))
    assert "memory_copy_job_items_undo_left" in " ".join(str(row[-1]) for row in plan)
    for table, sql in _rows(
        alice, "SELECT name, sql FROM sqlite_schema WHERE name LIKE 'memory_copy_%'"
    ):
        assert "WITHOUT ROWID" not in (sql or "").upper(), table


def test_hold_file_leaves_a_file_with_no_memory_tables_alone(tmp_path):
    path = tmp_path / "other.db"
    sqlite3.connect(str(path)).close()
    assert jobs.hold_file(path, "restored") == 0
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("SELECT count(*) FROM sqlite_schema").fetchone()[0] == 0
    finally:
        conn.close()


def test_ending_a_copy_in_a_missing_file_creates_no_file(tmp_path):
    path = tmp_path / "gone" / "memory.db"
    path.parent.mkdir()
    with pytest.raises(jobs.CopyJobError) as exc:
        jobs.end_run_in_file(path, "a" * 32, 1, "bot_deleted")
    assert exc.value.code == "copy_job_not_found" and not path.exists()
