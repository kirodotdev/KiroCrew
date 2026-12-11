"""Copy selected memories from one bot's memory to another's.

``POST /api/memory/seed`` copies up to 50 picked items in one request; a copy of
any size is a copy job (``/api/memory/copy-jobs/*``, ``test_memory_copy_jobs.py``).
Both share the per-row copy: the source's metadata window, one source snapshot,
the undo receipt read in the inserting transaction, and the owner checks.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_copy_job, memory_edit
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard import memory_copy_scheduler as scheduler
from kiro_crew.dashboard.handlers import memory_copy_jobs as routes
from kiro_crew.dashboard.handlers import memory_member
from kiro_crew.memory_record_metadata import get_record_metadata

pytestmark = pytest.mark.xdist_group("member_memory_api")

env = _member_env


def _push(*items, source="member-bob", target="member-alice"):
    return {"source_store": source, "store": target, "items": list(items)}


async def _seed(env, body, **kwargs):
    response = await memory_member.api_memory_seed(request(env, body=body, owner=True, **kwargs))
    return response.status, json.loads(response.text)


async def _job(env, action="press-0001", **what):
    """Start a copy job and copy it to its end, a group at a time, as the scheduler does."""
    epoch = await asyncio.to_thread(memory_copy_job.store_epoch, env.tiers["member-alice"])
    body = {
        "source_store": "member-bob",
        "store": "member-alice",
        "action_id": action,
        "epoch": epoch,
        **what,
    }
    response = await routes.api_memory_copy_job_start(request(env, body=body, owner=True))
    data = json.loads(response.text)
    if response.status != 200:
        return response.status, data
    job = data["job"]
    alice, bob = env.tiers["member-alice"], env.tiers["member-bob"]
    while job["phase"] == "running":
        head = memory_copy_job.header(alice, job["job_id"])
        header = await asyncio.to_thread(scheduler.copy_group, alice, bob, "member-bob", head, 8)
        assert not header.pop("stale", False), header
        job = memory_copy_job.get(alice, job["job_id"])
    return 200, job


async def _undo_job(env, job):
    response = await routes.api_memory_copy_job_undo(
        request(
            env,
            body={
                "store": "member-alice",
                "job_id": job["job_id"],
                "run": job["run"],
                "epoch": job["store_epoch"],
            },
            owner=True,
        )
    )
    assert response.status == 200, response.text
    job = json.loads(response.text)["job"]
    alice = env.tiers["member-alice"]
    while job["phase"] == "undoing":
        await asyncio.to_thread(
            memory_copy_job.undo_group, alice, job["job_id"], job["version"], 64
        )
        job = memory_copy_job.get(alice, job["job_id"])
    return job


def _fill_bob(env) -> str:
    bob = env.tiers["member-bob"]
    bob.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    bob.set_semantic("lesson.review", "Run the gate before review", 1.0, "user_explicit")
    assert bob.write_episodic("Reviewed the database migration", defer_embedding=True)
    return bob.get_episodic_list()[0]["id"]


@pytest.mark.asyncio
async def test_push_copies_each_kind_once(env):
    episode = _fill_bob(env)
    items = [
        {"kind": "fact", "id": "project.database"},
        {"kind": "directive", "id": "lesson.review"},
        {"kind": "episode", "id": episode},
    ]
    status, data = await _seed(env, _push(*items))
    assert status == 200, data
    assert (data["imported"], data["existing"], data["failed"]) == (3, 0, [])
    alice = env.tiers["member-alice"]
    assert alice.get_semantic("project.database") is not None
    assert alice.get_semantic("lesson.review") is not None
    assert len(alice.get_episodic_list()) == 1
    assert all("revision" not in result for result in data["results"])
    assert env.tiers["member-bob"].get_semantic("project.database") is not None

    status, again = await _seed(env, _push(*items))
    assert status == 200
    assert (again["imported"], again["existing"]) == (0, 3)


@pytest.mark.asyncio
async def test_a_row_forgotten_since_selection_refuses_the_seed_and_a_job_skips_it(env):
    """The seed route checks the whole selection before it writes, as on main; a copy
    job, which runs with no page open, counts the forgotten row and copies the rest."""
    _fill_bob(env)
    env.tiers["member-bob"].delete_semantic("lesson.review", "user_explicit")
    items = [
        {"kind": "fact", "id": "project.database"},
        {"kind": "directive", "id": "lesson.review"},
    ]
    status, data = await _seed(env, _push(*items))
    assert (status, data["code"]) == (409, "seed_source_changed")
    assert env.tiers["member-alice"].get_semantic("project.database") is None
    status, job = await _job(env, items=items)
    assert (job["phase"], job["copied"], job["deleted"]) == ("done", 1, 1), job
    assert env.tiers["member-alice"].get_semantic("lesson.review") is None


@pytest.mark.asyncio
async def test_the_seed_route_takes_items_only_and_at_most_fifty(env):
    _fill_bob(env)
    status, data = await _seed(
        env, {"source_store": "member-bob", "store": "member-alice", "selection": {"query": {}}}
    )
    assert (status, data["code"]) == (400, "invalid_seed_items")
    many = [{"kind": "fact", "id": f"x.k{index}"} for index in range(51)]
    status, data = await _seed(env, _push(*many))
    assert (status, data["code"]) == (400, "invalid_seed_items")
    assert env.tiers["member-alice"].get_all_semantic() == []


@pytest.mark.asyncio
async def test_a_query_selection_copies_its_matches_less_its_exclusions(env):
    _fill_bob(env)
    env.tiers["member-bob"].set_semantic("project.region", "us-east", 1.0, "user_explicit")
    env.tiers["member-alice"].set_semantic("project.region", "eu-west", 1.0, "user_explicit")
    selection = {
        "query": {"q": "project", "kind": "fact"},
        "exclude": [{"kind": "fact", "id": "project.unknown"}],
    }
    status, job = await _job(env, selection=selection)
    assert status == 200, job
    assert (job["copied"], job["existing"], job["kept_own"]) == (1, 0, 1)
    assert env.tiers["member-alice"].get_semantic("lesson.review") is None
    # The copy kept the target's own value.
    region = env.tiers["member-alice"].get_semantic("project.region")["value_json"]
    assert json.loads(region) == "eu-west"

    excluded = {**selection, "exclude": [{"kind": "fact", "id": "project.database"}]}
    status, job = await _job(env, action="press-0002", selection=excluded)
    assert (job["copied"], job["existing"], job["kept_own"]) == (0, 0, 1)


@pytest.mark.asyncio
async def test_the_global_store_is_not_a_target(env):
    _fill_bob(env)
    status, data = await _seed(
        env, _push({"kind": "fact", "id": "project.database"}, target="default")
    )
    # Global resolves to the unnamed store, which `_private_tier` refuses before any read.
    assert (status, data["code"]) == (400, "member_memory_required")
    assert env.tiers[""].get_semantic("project.database") is None


@pytest.mark.asyncio
async def test_the_internal_secret_path_cannot_copy(env):
    _fill_bob(env)
    response = await memory_member.api_memory_seed(
        request(env, body=_push({"kind": "fact", "id": "project.database"}), internal=True)
    )
    assert response.status == 403
    assert json.loads(response.text)["code"] == "owner_only"
    assert env.tiers["member-alice"].get_all_semantic() == []


@pytest.mark.asyncio
async def test_the_copy_keeps_the_source_category_and_validity_window(env):
    window = {
        "category": "infra",
        "valid_from": "2026-01-01T00:00:00+00:00",
        "valid_until": "2026-02-01T00:00:00+00:00",
    }
    for key in ("project.database", "project.region"):
        env.tiers["member-bob"].set_semantic(key, "value", 1.0, "user_explicit", metadata=window)
    status, data = await _seed(env, _push({"kind": "fact", "id": "project.database"}))
    assert (status, data["imported"]) == (200, 1)
    status, job = await _job(env, items=[{"kind": "fact", "id": "project.region"}])
    assert (status, job["copied"]) == (200, 1)
    for key in ("key:project.database", "key:project.region"):
        source = get_record_metadata(env.tiers["member-bob"].db, key)
        copied = get_record_metadata(env.tiers["member-alice"].db, key)
        assert {name: copied[name] for name in window} == {name: source[name] for name in window}


@pytest.mark.asyncio
async def test_the_security_log_names_both_stores_and_the_counts(env, monkeypatch):
    _fill_bob(env)
    env.tiers["member-alice"].set_semantic("project.database", "MySQL", 1.0, "user_explicit")
    audits: list = []

    async def record(request, operation, outcome, resources):
        audits.append((operation, outcome, resources))

    monkeypatch.setattr(memory_member, "_audit", record)
    episode = env.tiers["member-bob"].get_episodic_list()[0]["id"]
    await _seed(
        env,
        _push(
            {"kind": "fact", "id": "project.database"},
            {"kind": "episode", "id": episode},
        ),
    )
    assert audits == [("memory.seed", "ok", "member-bob->member-alice:1/1/0")]


@pytest.mark.asyncio
async def test_an_undo_keeps_a_copy_another_connection_edited_since(env):
    from kiro_crew.vector_memory import open_member_database

    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    bob.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    bob.set_semantic("project.region", "us-east", 1.0, "user_explicit")
    status, job = await _job(
        env,
        items=[
            {"kind": "fact", "id": "project.database"},
            {"kind": "fact", "id": "project.region"},
        ],
    )
    assert (status, job["copied"]) == (200, 2)
    # A second writer on the same file, as the consolidation child is.
    other = open_member_database(
        env.home / "memory_stores" / "member-alice" / "memory.db",
        member_id="alice",
        store_id="member-alice",
    )
    try:
        other.set_semantic("project.database", "Edited", 1.0, "user_explicit")
    finally:
        other.close()
    done = await _undo_job(env, job)
    assert (done["undo"]["forgot"], done["undo"]["kept"]) == (1, 1)
    assert json.loads(alice.get_semantic("project.database")["value_json"]) == "Edited"
    assert alice.get_semantic("project.region") is None


@pytest.mark.asyncio
async def test_an_unreadable_source_database_leaves_the_item_unconfirmed(env, monkeypatch):
    from kiro_crew import memory_record_metadata

    _fill_bob(env)
    bob = env.tiers["member-bob"]
    original = memory_record_metadata.get_record_metadata

    def broken_for_bob(db, record_id):
        if db is bob.db:
            # A broken source database is not one bad row: the copy stops there
            # unconfirmed, instead of settling the item (and every later one) as failed.
            raise sqlite3.DatabaseError("file is not a database")
        return original(db, record_id)

    monkeypatch.setattr(memory_record_metadata, "get_record_metadata", broken_for_bob)
    status, data = await _seed(env, _push({"kind": "fact", "id": "project.database"}))
    assert status == 200, data
    assert data["imported"] == 0
    assert data["failed"] == [{"kind": "fact", "id": "project.database", "reason": "unconfirmed"}]
    assert env.tiers["member-alice"].get_semantic("project.database") is None


@pytest.mark.asyncio
async def test_a_copy_whose_receipt_cannot_be_read_is_rolled_back(env, monkeypatch):
    _fill_bob(env)
    alice = env.tiers["member-alice"]
    original = memory_edit.refresh_records

    def broken_for_alice(store, *args, **kwargs):
        if store is alice:
            # Not retryable: a busy or I/O error leaves the row pending instead
            # (test_memory_copy_jobs.py::test_a_busy_or_failing_disk_leaves_the_group_pending_not_failed).
            raise sqlite3.DatabaseError("file is not a database")
        return original(store, *args, **kwargs)

    monkeypatch.setattr(memory_edit, "refresh_records", broken_for_alice)
    status, data = await _seed(env, _push({"kind": "fact", "id": "project.database"}))
    assert status == 200, data
    assert data["imported"] == 0
    assert data["failed"] == [
        {"kind": "fact", "id": "project.database", "reason": "receipt_unreadable"}
    ]
    assert alice.get_semantic("project.database") is None
    # In a job the same row fails alone and the job finishes.
    status, job = await _job(env, items=[{"kind": "fact", "id": "project.database"}])
    assert (job["phase"], job["copied"], job["failed"]) == ("done", 0, 1)
    assert alice.get_semantic("project.database") is None


@pytest.mark.asyncio
async def test_one_unreadable_metadata_row_fails_alone_in_a_query_selection(env, monkeypatch):
    from kiro_crew import memory_record_metadata

    bob = env.tiers["member-bob"]
    bob.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    bob.set_semantic("project.region", "us-east", 1.0, "user_explicit")
    original = memory_record_metadata.get_record_metadata

    def broken_row(db, record_id):
        if db is bob.db and record_id == "key:project.region":
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return original(db, record_id)

    monkeypatch.setattr(memory_record_metadata, "get_record_metadata", broken_row)
    status, job = await _job(env, selection={"query": {"q": "project", "kind": "fact"}})
    assert status == 200, job
    assert (job["copied"], job["failed"]) == (1, 1)


@pytest.mark.asyncio
async def test_the_value_and_its_window_come_from_one_source_snapshot(env, monkeypatch):
    from kiro_crew import memory_record_metadata
    from kiro_crew.vector_memory import open_member_database

    bob = env.tiers["member-bob"]
    old = {"valid_from": "2026-01-01T00:00:00+00:00", "valid_until": "2026-02-01T00:00:00+00:00"}
    new = {"valid_from": "2026-03-01T00:00:00+00:00", "valid_until": "2026-04-01T00:00:00+00:00"}
    bob.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit", metadata=old)
    other = open_member_database(
        env.home / "memory_stores" / "member-bob" / "memory.db",
        member_id="bob",
        store_id="member-bob",
    )
    original = memory_record_metadata.get_record_metadata
    corrected: list[bool] = []

    def correct_between_reads(db, record_id):
        if db is bob.db and not corrected:
            corrected.append(True)
            # A second writer corrects the fact after its value was read.
            other.set_semantic("project.database", "MySQL", 1.0, "user_explicit", metadata=new)
        return original(db, record_id)

    monkeypatch.setattr(memory_record_metadata, "get_record_metadata", correct_between_reads)
    try:
        status, data = await _seed(env, _push({"kind": "fact", "id": "project.database"}))
    finally:
        other.close()
    assert (status, data["imported"], corrected) == (200, 1, [True]), data
    alice = env.tiers["member-alice"]
    value = json.loads(alice.get_semantic("project.database")["value_json"])
    window = get_record_metadata(alice.db, "key:project.database")
    pair = (value, window["valid_from"][:10])
    assert pair in {("PostgreSQL", "2026-01-01"), ("MySQL", "2026-03-01")}


@pytest.mark.asyncio
async def test_a_copy_undone_and_copied_again_is_imported_with_new_provenance(env):
    _fill_bob(env)
    alice = env.tiers["member-alice"]
    item = {"kind": "fact", "id": "project.database"}
    status, first = await _job(env, items=[item])
    assert (status, first["copied"]) == (200, 1)
    copied_at = json.loads(alice.list_by_facets(kind="fact")[0]["derived_from"])["copied_at"]
    done = await _undo_job(env, first)
    assert done["undo"]["forgot"] == 1
    assert alice.get_semantic("project.database") is None
    status, again = await _job(env, action="press-0002", items=[item])
    assert (again["copied"], again["existing"]) == (1, 0)
    assert get_record_metadata(alice.db, "key:project.database")["status"] == "active"
    provenance = json.loads(alice.list_by_facets(kind="fact")[0]["derived_from"])
    assert provenance["store"] == "member-bob" and provenance["copied_at"] >= copied_at
    assert provenance["copy_job"] == again["job_id"]


@pytest.mark.asyncio
async def test_a_revived_copy_drops_the_old_window_of_the_forgotten_row(env):
    from kiro_crew.memory_record_metadata import eligible

    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    expired = {
        "valid_from": "2020-01-01T00:00:00+00:00",
        "valid_until": "2020-02-01T00:00:00+00:00",
    }
    # A copy job copied the expired fact, then its undo forgot it.
    bob.set_semantic("project.database", "Old", 1.0, "user_explicit", metadata=expired)
    await _undone_copy(env, "project.database")
    bob.set_semantic(
        "project.database",
        "PostgreSQL",
        1.0,
        "user_explicit",
        metadata={"valid_from": "", "valid_until": ""},
    )
    status, data = await _seed(env, _push({"kind": "fact", "id": "project.database"}))
    assert (status, data["imported"], data["existing"]) == (200, 1, 0), data
    meta = get_record_metadata(alice.db, "key:project.database")
    assert (meta["valid_from"], meta["valid_until"]) == ("", "")
    assert eligible(meta)
    assert json.loads(alice.get_semantic("project.database")["value_json"]) == "PostgreSQL"


async def _undone_copy(env, key):
    """Copy *key* from Bob to Alice with a job, then undo that job."""
    status, job = await _job(
        env, action="press-" + key.replace(".", "-"), items=[{"kind": "fact", "id": key}]
    )
    assert (status, job["copied"]) == (200, 1), job
    done = await _undo_job(env, job)
    assert done["undo"]["forgot"] == 1
    assert env.tiers["member-alice"].get_semantic(key) is None


@pytest.mark.asyncio
async def test_a_forget_between_the_tombstone_check_and_the_revive_stays_forgotten(
    env, monkeypatch
):
    """The revive re-checks the undo's mark in its own statement: an owner who wrote
    and forgot the key after the check keeps it forgotten."""
    from kiro_crew.vector_memory_runtime import semantic_insert

    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    bob.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    await _undone_copy(env, "project.database")
    real = semantic_insert._find_tombstone

    def then_the_owner_forgets(store, key):
        found = real(store, key)
        alice.set_semantic(key, "Mine", 1.0, "user_explicit")
        alice.delete_semantic(key, "user_explicit")
        return found

    monkeypatch.setattr(semantic_insert, "_find_tombstone", then_the_owner_forgets)
    status, data = await _seed(env, _push({"kind": "fact", "id": "project.database"}))
    assert (status, data["imported"]) == (200, 0), data
    assert alice.get_semantic("project.database") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["seed", "job"])
async def test_a_key_the_owner_forgot_stays_forgotten_when_copied_again(env, route):
    """Row 12: only a copy job's undo makes a forgotten key copyable again; a key the
    owner forgot stays forgotten on both copy routes: the seed route reports it as
    there, as on main, and a job as the target keeping its own."""
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    alice.set_semantic("project.database", "Mine", 1.0, "user_explicit")
    alice.delete_semantic("project.database", "user_explicit")
    bob.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    if route == "seed":
        status, data = await _seed(env, _push({"kind": "fact", "id": "project.database"}))
        assert (status, data["imported"], data["existing"]) == (200, 0, 1), data
    else:
        status, job = await _job(env, items=[{"kind": "fact", "id": "project.database"}])
        assert (status, job["copied"], job["kept_own"]) == (200, 0, 1), job
    assert alice.get_semantic("project.database") is None


@pytest.mark.asyncio
async def test_an_undone_episode_written_since_is_never_copied_twice(env):
    """The undo's mark holds only while its forget is the row's last write: a
    restored copy is still this source's copy, and one the owner forgot after
    restoring it stays forgotten."""
    episode = _fill_bob(env)
    alice = env.tiers["member-alice"]
    item = {"kind": "episode", "id": episode}
    status, first = await _job(env, action="press-e1", items=[item])
    assert (status, first["copied"]) == (200, 1), first
    assert (await _undo_job(env, first))["undo"]["forgot"] == 1
    copy_id = _rows_of(alice, "SELECT id FROM memory_items WHERE kind = 'episode'")[0][0]
    assert alice.restore_episodic(copy_id)
    status, again = await _job(env, action="press-e2", items=[item])
    assert (again["copied"], again["existing"]) == (0, 1), again
    assert len(alice.get_episodic_list()) == 1
    assert alice.delete_episodic(copy_id)
    status, third = await _job(env, action="press-e3", items=[item])
    assert (third["copied"], third["kept_own"]) == (0, 1), third
    assert alice.get_episodic_list() == []


@pytest.mark.asyncio
async def test_an_undone_fact_the_owner_wrote_and_forgot_stays_forgotten(env):
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    bob.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    await _undone_copy(env, "project.database")
    alice.set_semantic("project.database", "Mine", 1.0, "user_explicit")
    alice.delete_semantic("project.database", "user_explicit")
    status, job = await _job(
        env, action="press-again", items=[{"kind": "fact", "id": "project.database"}]
    )
    assert (status, job["copied"], job["kept_own"]) == (200, 0, 1), job
    assert alice.get_semantic("project.database") is None


@pytest.mark.asyncio
async def test_an_episode_the_targets_own_dedup_matches_is_already_there(env, monkeypatch):
    """The write's own duplicate check (after its normalization) is reported as
    such, so the copy counts the row as already there, never as a failure."""
    episode = _fill_bob(env)
    alice = env.tiers["member-alice"]
    assert alice.write_episodic("Reviewed the database migration", defer_embedding=True)
    monkeypatch.setattr(type(alice), "has_episodic_text", lambda self, text: False)
    status, job = await _job(env, action="press-dup", items=[{"kind": "episode", "id": episode}])
    assert (status, job["copied"], job["existing"], job["failed"]) == (200, 0, 1, 0), job


def _copied_pair(env):
    """A fact and an episode copied from Bob to Alice by a job; returns their ids."""
    episode = _fill_bob(env)
    items = [{"kind": "fact", "id": "project.database"}, {"kind": "episode", "id": episode}]
    return episode, items


@pytest.mark.asyncio
async def test_a_copy_is_deep_the_sources_edits_and_forgets_leave_it_as_copied(env):
    episode, items = _copied_pair(env)
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    status, job = await _job(env, action="press-deep1", items=items)
    assert (status, job["copied"]) == (200, 2), job
    (copy,) = alice.get_episodic_list()
    assert copy["id"] != episode  # its own row, not the source's
    bob.set_semantic("project.database", "MySQL", 1.0, "user_explicit")
    bob.delete_semantic("project.database", "user_explicit")
    assert bob.delete_episodic(episode)
    assert json.loads(alice.get_semantic("project.database")["value_json"]) == "PostgreSQL"
    assert [row["text"] for row in alice.get_episodic_list()] == ["Reviewed the database migration"]


@pytest.mark.asyncio
async def test_a_copy_is_deep_its_edits_and_forgets_leave_the_source_as_it_was(env):
    episode, items = _copied_pair(env)
    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    status, job = await _job(env, action="press-deep2", items=items)
    assert (status, job["copied"]) == (200, 2), job
    alice.set_semantic("project.database", "SQLite", 1.0, "user_explicit")
    alice.delete_semantic("project.database", "user_explicit")
    assert alice.delete_episodic(alice.get_episodic_list()[0]["id"])
    assert json.loads(bob.get_semantic("project.database")["value_json"]) == "PostgreSQL"
    assert [row["id"] for row in bob.get_episodic_list()] == [episode]


def _rows_of(store, sql):
    with store._db_lock:
        return store.db.execute(sql).fetchall()


@pytest.mark.asyncio
async def test_a_key_restored_by_another_writer_during_revival_is_kept(env, monkeypatch):
    from kiro_crew.vector_memory import open_member_database
    from kiro_crew.vector_memory_runtime import semantic_insert as semantic

    bob, alice = env.tiers["member-bob"], env.tiers["member-alice"]
    bob.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    await _undone_copy(env, "project.database")
    other = open_member_database(
        env.home / "memory_stores" / "member-alice" / "memory.db",
        member_id="alice",
        store_id="member-alice",
    )
    original = semantic._find_tombstone

    def restore_after_check(store, key):
        found = original(store, key)
        assert found is not None  # the undone copy's tombstone is eligible
        # Another writer restores the key between the check and the write.
        other.set_semantic(key, "Restored", 1.0, "user_explicit")
        return found

    monkeypatch.setattr(semantic, "_find_tombstone", restore_after_check)
    try:
        status, data = await _seed(env, _push({"kind": "fact", "id": "project.database"}))
    finally:
        other.close()
    assert status == 200, data
    assert (data["imported"], data["existing"]) == (0, 1)
    assert json.loads(alice.get_semantic("project.database")["value_json"]) == "Restored"


@pytest.mark.asyncio
async def test_a_graph_box_copies_the_rows_inside_it_and_a_stale_box_is_refused(env):
    import asyncio
    from pathlib import Path

    from kiro_crew import memory_graph_service
    from kiro_crew.dashboard.handlers import memory_graph_layout_api as graph_api

    bob = env.tiers["member-bob"]
    for i in range(40):
        assert bob.set_semantic(f"user.n{i}", f"note {i} about zebra", 0.9, "user_explicit") is None

    async def graph(handler, **query):
        response = await handler(request(env, query={"store": "member-bob", **query}, owner=True))
        assert response.status == 200, response.text
        return json.loads(response.text)

    for _ in range(2):
        if (await graph(graph_api.api_memory_graph_overview))["status"] == "ready":
            break
        built = memory_graph_service.graph_for(Path(bob._db_path))
        await asyncio.to_thread(built.wait_for_build, 50)
    page = await graph(graph_api.api_memory_graph_nodes, bbox="-1e9,-1e9,1e9,1e9")
    one = page["nodes"][0]
    # One disc's box, as the page sends a box select: [disc, x0, y0, x1, y1].
    box = [[one["cluster"], one["x"] - 1e-6, one["y"] - 1e-6, one["x"] + 1e-6, one["y"] + 1e-6]]

    def box_query(layout):
        return {"query": {"q": "", "kind": "all", "filters": {"box": box, "box_layout": layout}}}

    # The box is frozen into its ids at Start: a relayout while the copy runs
    # (any later box read would be refused as stale) changes nothing it copies.
    real_box = memory_edit._with_box
    frozen = []

    def relaid(store, filters, q="", **kw):
        if frozen and "box" in filters:
            raise memory_edit.MemoryEditError("stale", "stale_memory_box", 409)
        frozen.append(True)
        return real_box(store, filters, q, **kw)

    memory_edit._with_box = relaid
    try:
        status, job = await _job(env, selection=box_query(page["layout"]))
    finally:
        memory_edit._with_box = real_box
    assert status == 200, job
    assert (job["span"], job["copied"], job["cutoff"]) == (1, 1, False)
    assert (
        env.tiers["member-alice"].get_semantic(one["record"]["id"].removeprefix("key:")) is not None
    )

    status, data = await _job(env, action="press-0002", selection=box_query("an-old-layout"))
    assert (status, data["code"]) == (409, "stale_memory_box")
