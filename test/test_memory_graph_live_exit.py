"""Every graph route that answers with memories passes its rows through one exit
last (``memory_graph_forgotten.only_live``), so a memory forgotten while the
route read the layout file is not returned: not its dot, its opaque id, a link
to it, its search hit or its count in a box. The overview's topic names are the
one exception: they take the forgotten rows read before and again after the
names, bracketed by the layout file's removals counter, so a topic that held a
forgotten memory goes unnamed."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import struct
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_edit
from kiro_crew import memory_graph_forgotten as forgotten
from kiro_crew import memory_graph_selection as selection
from kiro_crew import memory_graph_service
from kiro_crew import memory_graph_sidecar as sidecar_mod
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

EVERYWHERE = "-1e9,-1e9,1e9,1e9"
N = 12
LATE = "user.n3"


async def _get(env, handler, **query):
    response = await handler(request(env, query={"store": "member-alice", **query}, owner=True))
    assert response.status == 200, response.text
    return json.loads(response.text)


def _tier(env):
    return env.tiers["member-alice"]


async def _ready(env):
    """A store of N memories in two tight topics (so they link), its layout built."""
    tier = _tier(env)
    for i in range(N):
        text = f"note {i} about zebra"
        assert tier.set_semantic(f"user.n{i}", text, 0.9, "user_explicit") is None
    table = "memory_items" if tier.algorithm_version == "v2" else "semantic_memory"
    with tier._db_lock:
        for i in range(N):
            v = (1.0, 0.02 * i, 0.0, 0.0) if i % 2 else (0.0, 0.0, 1.0, 0.02 * i)
            tier.db.execute(
                f"UPDATE {table} SET embedding = ? WHERE key = ?",
                (struct.pack("4f", *v), f"user.n{i}"),
            )
        tier.db.commit()
    for _ in range(2):
        body = await _get(env, api.api_memory_graph_overview)
        if body["status"] == memory_graph_service.STATUS_READY:
            return body
        graph = memory_graph_service.graph_for(Path(tier._db_path))
        await asyncio.to_thread(graph.wait_for_build, 50)
    raise AssertionError("the layout never became ready")


async def _select_all(env):
    """``POST /api/memory/graph/select`` over the whole store, one box per disc."""
    graph = memory_graph_service.graph_for(Path(_tier(env)._db_path))
    boxes = [[c["id"], -1e9, -1e9, 1e9, 1e9] for c in graph.sidecar.clusters()]
    req = request(env, query={"store": "member-alice"}, body={"boxes": boxes}, owner=True)
    response = await api.api_memory_graph_select(req)
    assert response.status == 200, response.text
    return json.loads(response.text)


async def _page_ids(env):
    """Each memory's key -> the id the nodes route gives the page for it."""
    page = await _get(env, api.api_memory_graph_nodes, bbox=EVERYWHERE)
    return {n["record"]["id"]: n["id"] for n in page["nodes"]}


def _forget_after(monkeypatch, owner, name, env):
    """*owner.name* answers as before, then LATE is forgotten: between the route's
    read of the layout file and its exit."""
    real = getattr(owner, name)
    done: list[bool] = []

    def then_forget(*args, **kwargs):
        out = real(*args, **kwargs)
        if not done:
            done.append(True)
            _tier(env).delete_semantic(LATE, "user_explicit")
        return out

    monkeypatch.setattr(owner, name, then_forget)


@pytest.mark.asyncio
async def test_a_dots_page_leaves_out_a_memory_forgotten_while_it_was_read(env, monkeypatch):
    await _ready(env)
    late = (await _page_ids(env))[LATE]
    _forget_after(monkeypatch, sidecar_mod.LayoutSidecar, "nodes_in_box", env)
    page = await _get(env, api.api_memory_graph_nodes, bbox=EVERYWHERE, fields="dots")
    ids = {n["id"] for n in page["nodes"]}
    assert late not in ids and len(ids) == N - 1


@pytest.mark.asyncio
async def test_a_full_page_leaves_out_the_memory_and_every_link_to_it(env, monkeypatch):
    await _ready(env)
    before = await _get(env, api.api_memory_graph_nodes, bbox=EVERYWHERE)
    late = next(n["id"] for n in before["nodes"] if n["record"]["id"] == LATE)
    assert any(o == late for n in before["nodes"] for o, _sim in n["links"]), "it is linked"
    _forget_after(monkeypatch, sidecar_mod.LayoutSidecar, "links", env)
    page = await _get(env, api.api_memory_graph_nodes, bbox=EVERYWHERE)
    assert late not in {n["id"] for n in page["nodes"]}
    assert all(other != late for n in page["nodes"] for other, _sim in n["links"])


@pytest.mark.asyncio
async def test_a_search_leaves_out_a_hit_forgotten_after_the_store_was_scored(env, monkeypatch):
    await _ready(env)
    late = (await _page_ids(env))[LATE]
    _forget_after(monkeypatch, selection, "placed_matches", env)
    body = await _get(env, api.api_memory_graph_search, q="zebra")
    assert late not in {m["id"] for m in body["matches"]}
    assert body["total"] == N - 1


@pytest.mark.asyncio
async def test_a_box_count_leaves_out_a_memory_forgotten_after_the_box_was_read(env, monkeypatch):
    await _ready(env)
    _forget_after(monkeypatch, memory_edit, "_with_box", env)
    body = await _select_all(env)
    assert body["count"] == N - 1


@pytest.mark.asyncio
async def test_the_overview_unnames_the_topic_of_a_memory_forgotten_while_names_were_read(
    env, monkeypatch
):
    await _ready(env)
    graph = memory_graph_service.graph_for(Path(_tier(env)._db_path))
    db = sqlite3.connect(graph.sidecar.path)
    try:
        (topic,) = db.execute("SELECT cluster FROM nodes WHERE id = ?", (LATE,)).fetchone()
        db.execute("UPDATE clusters SET label = 'Zebra notes' WHERE id = ?", (topic,))
        db.commit()
    finally:
        db.close()
    assert topic >= 0, "the memory sits in a topic, not a band"
    first = await _get(env, api.api_memory_graph_overview)
    assert next(c for c in first["clusters"] if c["id"] == topic)["label"] == "Zebra notes"
    _forget_after(monkeypatch, sidecar_mod.LayoutSidecar, "clusters", env)
    body = await _get(env, api.api_memory_graph_overview)
    assert next(c for c in body["clusters"] if c["id"] == topic)["label"] is None


def _name_late_topic(env) -> int:
    """LATE's topic is named after its words, from LATE alone, as a build that took
    the name from it records (``name_parts``, ``name_rows``): its id."""
    graph = memory_graph_service.graph_for(Path(_tier(env)._db_path))
    db = sqlite3.connect(graph.sidecar.path)
    try:
        (topic,) = db.execute("SELECT cluster FROM nodes WHERE id = ?", (LATE,)).fetchone()
        db.execute("UPDATE clusters SET label = 'Zebra notes' WHERE id = ?", (topic,))
        db.execute("DELETE FROM name_rows WHERE cluster = ?", (topic,))
        db.execute("DELETE FROM name_parts WHERE cluster = ?", (topic,))
        db.execute("INSERT INTO name_parts VALUES (?, 0)", (topic,))
        db.execute("INSERT INTO name_rows VALUES (?, 0, ?)", (topic, LATE))
        db.commit()
    finally:
        db.close()
    return topic


def _count_names_reads(monkeypatch, after=None) -> list[int]:
    """Count the overview's reads of the names; *after* runs after each one."""
    calls: list[int] = []
    real = sidecar_mod.LayoutSidecar.clusters

    def clusters(self):
        out = real(self)
        calls.append(1)
        if after:
            after(self, len(calls))
        return out

    monkeypatch.setattr(sidecar_mod.LayoutSidecar, "clusters", clusters)
    return calls


@pytest.mark.asyncio
async def test_a_removal_completed_between_the_names_reads_leaves_no_forgotten_word(
    env, monkeypatch
):
    """LATE is live at the first forgotten read; its forget and its removal from the
    layout file complete while the names are read, so the second forgotten read no
    longer sees it. The removals counter moved: the names are read again."""
    await _ready(env)
    topic = _name_late_topic(env)

    def forget_and_remove(side, n):
        if n == 1:
            _tier(env).delete_semantic(LATE, "user_explicit")
            side.remove([LATE])

    calls = _count_names_reads(monkeypatch, forget_and_remove)
    body = await _get(env, api.api_memory_graph_overview)
    assert "Zebra notes" not in json.dumps(body)
    assert next(c for c in body["clusters"] if c["id"] == topic)["label"] is None
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_the_overview_names_no_topic_when_removals_keep_landing(env, monkeypatch):
    await _ready(env)
    _name_late_topic(env)
    real = sidecar_mod.LayoutSidecar.removed_since
    moved = [0]

    def removed_since(self, since):
        built_at, removals, ids = real(self, since)
        moved[0] += 1
        return built_at, removals + moved[0], ids

    monkeypatch.setattr(sidecar_mod.LayoutSidecar, "removed_since", removed_since)
    calls = _count_names_reads(monkeypatch)
    body = await _get(env, api.api_memory_graph_overview)
    assert len(calls) == api.NAMES_TRIES
    assert [c["label"] for c in body["clusters"] if c["id"] >= 0] == [None] * sum(
        1 for c in body["clusters"] if c["id"] >= 0
    )


@pytest.mark.asyncio
async def test_the_overview_reads_the_names_once_when_nothing_is_removed(env, monkeypatch):
    await _ready(env)
    calls = _count_names_reads(monkeypatch)
    body = await _get(env, api.api_memory_graph_overview)
    assert len(calls) == 1
    assert any(c["label"] for c in body["clusters"] if c["id"] >= 0)


@pytest.mark.asyncio
async def test_every_route_that_answers_with_memories_passes_the_exit(env, monkeypatch):
    """With the exit answering that nothing is live, no route returns a memory:
    a route that skips it fails here. The overview's topic names are the one
    exception, named here with the mechanism they pass instead."""
    await _ready(env)
    monkeypatch.setattr(forgotten, "only_live", lambda graph, ids: set())
    dots = await _get(env, api.api_memory_graph_nodes, bbox=EVERYWHERE, fields="dots")
    full = await _get(env, api.api_memory_graph_nodes, bbox=EVERYWHERE)
    hits = await _get(env, api.api_memory_graph_search, q="zebra")
    box = await _select_all(env)
    returned = (dots["nodes"], full["nodes"], hits["matches"], hits["total"], box["count"])
    assert returned == ([], [], [], 0, 0)
    # The one exception, the overview: its topic names hold no memory ids to filter,
    # so they pass the forgotten rows instead (read before and after the names). With
    # every topic holding a forgotten row, no topic is named.
    first = await _get(env, api.api_memory_graph_overview)
    assert any(
        c["label"] for c in first["clusters"] if c["id"] >= 0
    ), "the exit does not touch the names"
    monkeypatch.setattr(
        forgotten,
        "forgotten_in",
        lambda graph: {f"row{c['id']}": c["id"] for c in graph.sidecar.clusters()},
    )
    body = await _get(env, api.api_memory_graph_overview)
    assert [c["label"] for c in body["clusters"] if c["id"] >= 0] == [None] * sum(
        1 for c in body["clusters"] if c["id"] >= 0
    )
