"""The copy-job routes' reads and the refusals they answer before anything is written.

``test_memory_copy_jobs.py`` drives a copy and its undo from start to end; this
file pins what the routes themselves answer: the job list a bot's Memory page
reads, the outgoing list the source page reads (a living bot's store, a deleted
bot's kept store, a store that will not open), and each malformed body Start and
Undo refuse with nothing recorded.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import forget_declared_stores, request, write_member_home

from kiro_crew import memory_copy_job as jobs
from kiro_crew import memory_schema
from kiro_crew.dashboard import memory_copy_scheduler as scheduler
from kiro_crew.dashboard.handlers import memory_copy_jobs as routes

pytestmark = [pytest.mark.xdist_group("member_memory_api"), pytest.mark.asyncio]

env = _member_env

ALL = {"query": {"q": "", "kind": "all"}, "exclude": []}


async def _call(env, handler, body=None, query=None):
    response = await handler(request(env, body=body, query=query, owner=True))
    return response.status, json.loads(response.text)


async def _epoch(env, store="member-alice"):
    return await asyncio.to_thread(jobs.store_epoch, env.tiers[store])


def _fill(store, count=3):
    """*count* facts ``project.k<n>`` in one transaction."""
    now = datetime(2026, 1, 2, tzinfo=timezone.utc).isoformat()
    with store._db_lock:
        for index in range(count):
            store.db.execute(
                memory_schema.semantic_insert(store._lineage),
                memory_schema.semantic_insert_params(
                    store._lineage,
                    f"project.k{index:05d}",
                    json.dumps(f"value {index}"),
                    1.0,
                    "user_explicit",
                    now,
                ),
            )
        store.db.commit()


async def _start(env, **over):
    """Press Copy from bob into alice; a value of ``...`` leaves that field out."""
    await asyncio.to_thread(_fill, env.tiers["member-bob"])
    body = {
        "source_store": "member-bob",
        "store": "member-alice",
        "action_id": "press-route-01",
        "epoch": await _epoch(env),
        "selection": ALL,
        **over,
    }
    body = {key: value for key, value in body.items() if value is not ...}
    return await _call(env, routes.api_memory_copy_job_start, body)


def _job_count(env, store="member-alice"):
    tier = env.tiers[store]
    with tier._db_lock:
        found = tier.db.execute(
            "SELECT count(*) FROM sqlite_schema WHERE name = 'memory_copy_jobs'"
        ).fetchone()[0]
        if not found:
            return 0
        return tier.db.execute("SELECT count(*) FROM memory_copy_jobs").fetchone()[0]


async def test_a_bots_page_lists_its_jobs_newest_first_with_its_epoch(env):
    status, body = await _call(env, routes.api_memory_copy_jobs, query={"store": "member-alice"})
    assert status == 200, body
    assert body["store"] == "member-alice" and body["jobs"] == []
    status, started = await _start(env)
    assert status == 200, started
    status, body = await _call(env, routes.api_memory_copy_jobs, query={"store": "member-alice"})
    assert status == 200, body
    assert [job["job_id"] for job in body["jobs"]] == [started["job"]["job_id"]]
    assert body["epoch"] == started["epoch"] == await _epoch(env)


async def test_the_source_page_lists_the_copies_it_sent_into_each_bot(env):
    status, started = await _start(env)
    assert status == 200, started
    status, body = await _call(
        env, routes.api_memory_copy_jobs_outgoing, query={"store": "member-bob"}
    )
    assert status == 200, body
    assert body["store"] == "member-bob"
    (target,) = body["targets"]
    assert target["store"] == "member-alice" and "name" not in target and "error" not in target
    assert [job["job_id"] for job in target["jobs"]] == [started["job"]["job_id"]]
    # A store that sent nothing has no targets.
    status, body = await _call(
        env, routes.api_memory_copy_jobs_outgoing, query={"store": "member-alice"}
    )
    assert status == 200 and body["targets"] == []


async def test_a_deleted_bots_kept_store_still_shows_its_copies_by_its_name(env, monkeypatch):
    status, started = await _start(env)
    assert status == 200, started
    config, living = scheduler.binding_snapshot()
    monkeypatch.setattr(scheduler, "binding_snapshot", lambda: (config, living - {"member-alice"}))
    status, body = await _call(
        env, routes.api_memory_copy_jobs_outgoing, query={"store": "member-bob"}
    )
    assert status == 200, body
    (target,) = body["targets"]
    assert target["store"] == "member-alice" and target["name"] == "alice"
    assert [job["job_id"] for job in target["jobs"]] == [started["job"]["job_id"]]


async def test_a_target_that_will_not_open_is_listed_with_an_error(env, monkeypatch):
    status, started = await _start(env)
    assert status == 200, started

    async def closed(state, store):
        return None

    monkeypatch.setattr(routes, "vector_memory_for_store", closed)
    status, body = await _call(
        env, routes.api_memory_copy_jobs_outgoing, query={"store": "member-bob"}
    )
    assert status == 200, body
    assert body["targets"] == [{"store": "member-alice", "jobs": [], "error": "store_unavailable"}]


async def test_unreadable_job_headers_still_name_the_store(env, monkeypatch):
    def broken(path):
        raise OSError(path)

    monkeypatch.setattr(jobs, "headers", broken)
    names, cursor = await asyncio.to_thread(routes._targets_holding, "member-bob")
    assert ("member-alice", None) in names and cursor is None


async def test_the_outgoing_list_opens_one_page_of_stores_and_names_the_next(env, monkeypatch):
    """Each reply opens at most a page of stores; its ``cursor`` reads the rest."""
    status, started = await _start(env)
    assert status == 200, started
    await asyncio.to_thread(write_member_home, env.home, "alice", "bob", "carol")
    forget_declared_stores(monkeypatch)
    monkeypatch.setattr(routes, "_OUTGOING_PAGE", 1, raising=False)
    opened = []
    real_headers = jobs.headers
    monkeypatch.setattr(
        jobs, "headers", lambda path: opened.append(path.parent.name) or real_headers(path)
    )
    query = {"store": "member-bob"}
    status, body = await _call(env, routes.api_memory_copy_jobs_outgoing, query=query)
    assert status == 200, body
    assert [target["store"] for target in body["targets"]] == ["member-alice"]
    assert body.get("cursor") == "member-alice" and opened == ["member-alice"]
    status, body = await _call(
        env, routes.api_memory_copy_jobs_outgoing, query=query | {"cursor": body["cursor"]}
    )
    assert status == 200, body
    assert body["targets"] == [] and body["cursor"] is None
    assert opened == ["member-alice", "member-carol"]


@pytest.mark.parametrize(
    "over, code",
    [
        ({"action_id": "x"}, "invalid_copy_job"),
        ({"epoch": "not-an-epoch"}, "invalid_copy_job"),
        ({"items": [{"kind": "fact", "id": "project.k00000"}]}, "invalid_seed_items"),
        ({"selection": ...}, "invalid_seed_items"),
        ({"selection": {"exclude": []}}, "invalid_memory_edit"),
        ({"source_store": "  "}, "invalid_seed_source"),
        ({"source_store": "member-alice"}, "same_memory_store"),
    ],
    ids=[
        "short-action-id",
        "bad-epoch",
        "items-and-selection",
        "neither",
        "selection-without-query",
        "blank-source",
        "same-store",
    ],
)
async def test_a_malformed_start_is_refused_and_records_no_job(env, over, code):
    status, body = await _start(env, **over)
    assert status >= 400 and body["code"] == code, body
    assert _job_count(env) == 0


async def test_a_start_of_hand_picked_rows_records_them_as_one_job(env):
    status, body = await _start(
        env, selection=..., items=[{"kind": "fact", "id": "project.k00000"}]
    )
    assert status == 200, body
    assert body["job"]["source_store"] == "member-bob" and _job_count(env) == 1


@pytest.mark.parametrize(
    "over, code",
    [
        ({"job_id": "nope"}, "invalid_copy_job"),
        ({"epoch": 7}, "invalid_copy_job"),
        ({"run": -1}, "invalid_copy_job"),
        ({"run": True}, "invalid_copy_job"),
    ],
    ids=["bad-job-id", "bad-epoch", "negative-run", "boolean-run"],
)
async def test_a_malformed_undo_is_refused(env, over, code):
    status, started = await _start(env)
    assert status == 200, started
    job = started["job"]
    body = {
        "store": "member-alice",
        "job_id": job["job_id"],
        "epoch": job["store_epoch"],
        "run": job["run"],
        **over,
    }
    status, reply = await _call(env, routes.api_memory_copy_job_undo, body)
    assert status == 400 and reply["code"] == code, reply
    status, view = await _call(env, routes.api_memory_copy_jobs, query={"store": "member-alice"})
    assert view["jobs"][0]["state"] != "undoing"
