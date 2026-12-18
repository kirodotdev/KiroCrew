"""Copy to… copies exactly the set the page counted, from every selection source.

The page shows a number before the press (the graph's "N selected", the list's
total for "Select all N matching"); a copy job must take exactly those rows.
Each test counts through the route the page reads, copies through the copy
route, and compares the copied ids with the counted ids.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_copy_job, memory_graph_selection, memory_graph_service
from kiro_crew.dashboard import memory_copy_scheduler as scheduler
from kiro_crew.dashboard.handlers import memory_copy_jobs as routes
from kiro_crew.dashboard.handlers import memory_edit as edit_routes
from kiro_crew.dashboard.handlers import memory_graph_layout_api as graph_api

pytestmark = pytest.mark.xdist_group("member_memory_api")

env = _member_env


def _fill(env) -> None:
    """Six facts with the word and four without, in bob's memory."""
    bob = env.tiers["member-bob"]
    for i in range(10):
        text = f"note {i} about zebra" if i < 6 else f"note {i} about lions"
        assert bob.set_semantic(f"user.n{i}", text, 0.9, "user_explicit") is None


async def _get(env, handler, **query):
    response = await handler(request(env, query={"store": "member-bob", **query}, owner=True))
    assert response.status == 200, response.text
    return json.loads(response.text)


async def _select(env, **body) -> dict:
    """The graph's box count over every disc of bob's store, sent as the page sends it."""
    overview = await _get(env, graph_api.api_memory_graph_overview)
    boxes = [[c["id"], -1e9, -1e9, 1e9, 1e9] for c in overview["clusters"]]
    response = await graph_api.api_memory_graph_select(
        request(env, query={"store": "member-bob"}, body={"boxes": boxes, **body}, owner=True)
    )
    assert response.status == 200, response.text
    return {**json.loads(response.text), "boxes": boxes}


async def _ready_graph(env) -> None:
    bob = env.tiers["member-bob"]
    for _ in range(3):
        if (await _get(env, graph_api.api_memory_graph_overview))["status"] == "ready":
            return
        built = memory_graph_service.graph_for(Path(bob._db_path))
        await asyncio.to_thread(built.wait_for_build, 50)
    raise AssertionError("the graph never became ready")


async def _copy(env, selection, action="press-count-01") -> set[str]:
    """Copy *selection* from bob to alice, to its end; the fact keys alice then holds."""
    alice, bob = env.tiers["member-alice"], env.tiers["member-bob"]
    body = {
        "source_store": "member-bob",
        "store": "member-alice",
        "action_id": action,
        "epoch": await asyncio.to_thread(memory_copy_job.store_epoch, alice),
        "selection": selection,
    }
    response = await routes.api_memory_copy_job_start(request(env, body=body, owner=True))
    assert response.status == 200, response.text
    job = json.loads(response.text)["job"]
    while job["phase"] == "running":
        head = memory_copy_job.header(alice, job["job_id"])
        await asyncio.to_thread(scheduler.copy_group, alice, bob, "member-bob", head, 8)
        job = memory_copy_job.get(alice, job["job_id"])
    assert job["failed"] == 0, job
    return {row["key"] for row in alice.get_all_semantic()}


async def _listed(env, **query) -> set[str]:
    """The ids the Memories list shows for *query*, across its pages; a box goes in a
    body, as the graph's hand-off sends it."""
    if "box" in query:
        response = await edit_routes.api_memory_records(
            request(env, body={"store": "member-bob", "limit": "100", **query}, owner=True)
        )
        assert response.status == 200, response.text
        body = json.loads(response.text)
    else:
        body = await _get(env, edit_routes.api_memory_records, limit=100, **query)
    assert body["total"] == len(body["entries"]), body
    return {entry["id"] for entry in body["entries"]}


def _box(picked: dict, q: str = "") -> dict:
    filters = {"box": picked["boxes"], "box_layout": picked["layout"]}
    return {"query": {"q": q, "kind": "all", "filters": filters}, "exclude": []}


@pytest.mark.asyncio
async def test_a_box_over_a_search_copies_the_lit_matches_the_graph_counted(env, monkeypatch):
    _fill(env)
    await _ready_graph(env)
    # The graph lights the first SEARCH_CAP matches only, and counts only those.
    monkeypatch.setattr(memory_graph_selection, "SEARCH_CAP", 2)
    picked = await _select(env, q="zebra")
    lit = await _get(env, graph_api.api_memory_graph_search, q="zebra")
    assert picked["count"] == 2 and lit["total"] == 6
    copied = await _copy(env, _box(picked, "zebra"))
    assert len(copied) == picked["count"]
    assert copied <= {f"user.n{i}" for i in range(6)}


@pytest.mark.asyncio
@pytest.mark.parametrize("q", ["", "zebra"])
async def test_a_box_copies_what_it_counted(env, q):
    _fill(env)
    await _ready_graph(env)
    picked = await _select(env, q=q)
    copied = await _copy(env, _box(picked, q))
    assert picked["count"] == (6 if q else 10)
    assert copied == {f"user.n{i}" for i in range(picked["count"])}


@pytest.mark.asyncio
async def test_show_in_memories_then_select_all_copies_the_rows_the_list_counted(env, monkeypatch):
    _fill(env)
    await _ready_graph(env)
    monkeypatch.setattr(memory_graph_selection, "SEARCH_CAP", 2)
    picked = await _select(env, q="zebra")
    # The hand-off lists the box's lit matches, as many as the graph counted;
    # "Select all" there copies exactly those.
    listed = await _listed(env, q="zebra", box=picked["boxes"], box_layout=picked["layout"])
    query = {
        "q": "zebra",
        "kind": "all",
        "filters": {"box": picked["boxes"], "box_layout": picked["layout"]},
    }
    copied = await _copy(env, {"query": query, "exclude": []})
    assert copied == listed and len(listed) == picked["count"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [{"q": "zebra"}, {"q": "zebra", "kind": "fact"}, {"q": ""}])
async def test_select_all_matching_copies_the_rows_the_list_counted(env, query):
    _fill(env)
    listed = await _listed(env, **query)
    copied = await _copy(env, {"query": {"kind": "all", **query}, "exclude": []})
    assert copied == listed


@pytest.mark.asyncio
async def test_hand_picked_rows_copy_as_picked(env):
    _fill(env)
    picks = [{"kind": "fact", "id": "user.n1"}, {"kind": "fact", "id": "user.n8"}]
    alice, bob = env.tiers["member-alice"], env.tiers["member-bob"]
    body = {
        "source_store": "member-bob",
        "store": "member-alice",
        "action_id": "press-picks-01",
        "epoch": await asyncio.to_thread(memory_copy_job.store_epoch, alice),
        "items": picks,
    }
    response = await routes.api_memory_copy_job_start(request(env, body=body, owner=True))
    assert response.status == 200, response.text
    job = json.loads(response.text)["job"]
    while job["phase"] == "running":
        head = memory_copy_job.header(alice, job["job_id"])
        await asyncio.to_thread(scheduler.copy_group, alice, bob, "member-bob", head, 8)
        job = memory_copy_job.get(alice, job["job_id"])
    assert {row["key"] for row in alice.get_all_semantic()} == {"user.n1", "user.n8"}


@pytest.mark.asyncio
async def test_a_meaning_search_cannot_be_copied_as_a_query(env):
    # A search by meaning ranks by an embedding the server cannot replay, so the
    # copy route takes no search mode: the page offers no "Select all" for it, and
    # its hand picks copy as picked.
    _fill(env)
    alice = env.tiers["member-alice"]
    body = {
        "source_store": "member-bob",
        "store": "member-alice",
        "action_id": "press-meaning-01",
        "epoch": await asyncio.to_thread(memory_copy_job.store_epoch, alice),
        "selection": {"query": {"q": "zebra", "kind": "all", "mode": "meaning"}, "exclude": []},
    }
    response = await routes.api_memory_copy_job_start(request(env, body=body, owner=True))
    assert response.status == 400, response.text
    assert alice.get_all_semantic() == []
