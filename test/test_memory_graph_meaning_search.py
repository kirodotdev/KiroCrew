"""Search the memory graph by meaning, as the Memories list does.

Helpers and the ``env`` fixture are the layout API tests' own
(test_memory_graph_layout_api.py), imported so both files build stores the same way.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request
from test_memory_graph_layout_api import STORES, _get, _gid, _ready, _seed, _tier

from kiro_crew import memory_edit as edit_core
from kiro_crew.dashboard.handlers import memory_edit
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_graph_search_by_meaning_lights_what_the_list_lists_per_kind(env, name):
    tier = _tier(env, name)
    tier.embed_fn = lambda text, **_: (
        [1.0, 0.0] if "checkout" in text or text == "worktree" else [0.0, 1.0]
    )
    for key, text in (("user.word", "worktree keyword"), ("user.meaning", "checkout notes")):
        assert tier.set_semantic(key, text, 0.9, "user_explicit") is None
    assert tier.write_episodic("Kept the checkout clean.", conversation_id="c1", tags=["ops"])
    tier.backfill_missing_embeddings(pace=False)
    await _ready(env, name)
    for graph_kind, list_kind in ((None, None), ("fact", "fact"), ("episode", "episode")):
        kind = {"kind": list_kind} if list_kind else {}
        listed = await memory_edit.api_memory_records(
            request(
                env,
                query={"store": name, "q": "worktree", "mode": "meaning", "limit": "100", **kind},
                owner=True,
            )
        )
        assert listed.status == 200, listed.text
        rows = json.loads(listed.text)
        graph = await _get(
            env,
            api.api_memory_graph_search,
            name,
            q="worktree",
            mode="meaning",
            **({"kind": graph_kind} if graph_kind else {}),
        )
        assert graph["meaning"] is True
        # The graph names each memory by its opaque id; the list by its raw id.
        assert {m["id"]: m["score"] for m in graph["matches"]} == {
            _gid(env, name, row["id"]): row["match"] for row in rows["entries"]
        }
        assert graph["total"] == rows["total"] > 0
        # "worktree keyword" shares the word, not the meaning: meaning leaves it dark.
        assert _gid(env, name, "user.word") not in {m["id"] for m in graph["matches"]}
        # A box drawn over the lit search counts what the canvas lights.
        overview = await _get(env, api.api_memory_graph_overview, name)
        boxes = [[c["id"], -1e9, -1e9, 1e9, 1e9] for c in overview["clusters"]]
        body = {"boxes": boxes, "q": "worktree", "mode": "meaning"}
        response = await api.api_memory_graph_select(
            request(
                env,
                query={"store": name},
                body={**body, **({"kinds": [graph_kind]} if graph_kind else {})},
                owner=True,
            )
        )
        assert response.status == 200, response.text
        assert json.loads(response.text)["count"] == graph["total"]


@pytest.mark.asyncio
async def test_graph_search_by_meaning_refuses_as_the_list_does_without_a_model(env):
    tier = _tier(env, "member-alice")
    _seed(tier, 3)
    await _ready(env, "member-alice")
    tier.embed_fn = None
    tier.embed_fn_factory = None
    query = {"store": "member-alice", "q": "zebra", "mode": "meaning"}
    graph = await api.api_memory_graph_search(request(env, query=query, owner=True))
    listed = await memory_edit.api_memory_records(request(env, query=query, owner=True))
    assert graph.status == listed.status == 409
    assert (
        json.loads(graph.text)["code"] == json.loads(listed.text)["code"] == "meaning_unavailable"
    )
    bad = await api.api_memory_graph_search(
        request(env, query={**query, "mode": "fuzzy"}, owner=True)
    )
    assert bad.status == 400
    box = {"boxes": [[0, -1e9, -1e9, 1e9, 1e9]], "q": "zebra", "mode": "meaning"}
    refused = await api.api_memory_graph_select(
        request(env, query={"store": "member-alice"}, body=box, owner=True)
    )
    assert refused.status == 409
    bad = await api.api_memory_graph_select(
        request(env, query={"store": "member-alice"}, body={**box, "mode": "fuzzy"}, owner=True)
    )
    assert bad.status == 400


@pytest.mark.asyncio
async def test_a_copy_of_a_box_over_a_meaning_search_takes_the_ids_the_graph_lights(env):
    from kiro_crew import memory_copy_source, memory_graph_service

    name = "member-alice"
    tier = _tier(env, name)
    tier.embed_fn = lambda text, **_: (
        [1.0, 0.0] if "checkout" in text or text == "worktree" else [0.0, 1.0]
    )
    # "worktree keyword" matches the words, not the meaning; "checkout notes" the meaning only.
    for key, text in (("user.word", "worktree keyword"), ("user.meaning", "checkout notes")):
        assert tier.set_semantic(key, text, 0.9, "user_explicit") is None
    tier.backfill_missing_embeddings(pace=False)
    await _ready(env, name)
    sidecar = memory_graph_service.graph_for(Path(tier._db_path)).sidecar
    layout = sidecar.revision()
    lit = await _get(env, api.api_memory_graph_search, name, q="worktree", mode="meaning")
    lit_ids = {m["id"] for m in lit["matches"]}
    # The box as the page sends it: one box per disc, each over everything.
    every = [[c["id"], -1e9, -1e9, 1e9, 1e9] for c in sidecar.clusters()]
    box = {"box": every, "box_layout": layout}

    def copied(**query):
        selection = {"query": {"q": "worktree", "kind": "all", "filters": box, **query}}
        (plan, _cursor, _span), entries = memory_copy_source.plan(
            tier, selection, "2026-12-05T00:00:00Z"
        )
        # The job's own step reads the stored plan back, id by id.
        stepped = memory_copy_source.named(tier, plan, entries)
        return {identity for _kind, identity in stepped["rows"]}

    by_meaning = copied(meaning=True)
    by_words = copied()
    # The copy acts on what the graph lights by meaning, not on the word matches.
    assert len(by_meaning) == len(lit_ids) > 0
    assert any("user.meaning" in str(i) for i in by_meaning)
    assert not any("user.word" in str(i) for i in by_meaning)
    assert any("user.word" in str(i) for i in by_words)


def test_a_query_by_meaning_is_refused_outside_a_box_copy(env):
    tier = _tier(env, "member-alice")
    for bad in (
        {"q": "worktree", "kind": "all", "meaning": True},
        {
            "q": "",
            "kind": "all",
            "filters": {"box": [[0, 0, 0, 1, 1]], "box_layout": "L"},
            "meaning": True,
        },
        {
            "q": "worktree",
            "kind": "all",
            "filters": {"box": [[0, 0, 0, 1, 1]], "box_layout": "L"},
            "meaning": "yes",
        },
    ):
        with pytest.raises(edit_core.MemoryEditError):
            edit_core._query(bad)
    query = edit_core._query(
        {
            "q": "worktree",
            "kind": "all",
            "filters": {"box": [[0, 0, 0, 1, 1]], "box_layout": "L"},
            "meaning": True,
        }
    )
    assert query["meaning"] is True
    # A bulk edit reads rows: a query by meaning never reaches it, box or not.
    with pytest.raises(edit_core.MemoryEditError):
        list(edit_core._rows(tier, {"q": "worktree", "kind": "all", "meaning": True}))
