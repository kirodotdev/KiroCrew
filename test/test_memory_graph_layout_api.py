"""The memory graph routes over every memory in a store, and the upkeep behind them."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import struct
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_graph_files
from kiro_crew import memory_graph_redact as graph_redact
from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_edit
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api
from kiro_crew.security import redaction
from kiro_crew.testing import synthetic_credentials

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

EVERYWHERE = "-1e9,-1e9,1e9,1e9"
STORES = ["default", "member-alice"]


def _tier(env, name):
    return env.tiers["" if name == "default" else name]


async def _get(env, handler, store, **query):
    response = await handler(request(env, query={"store": store, **query}, owner=True))
    assert response.status == 200, response.text
    return json.loads(response.text)


async def _ready(env, store):
    """The overview once the first build is in, waiting for the build child."""
    # One build at most, waited on for under half the per-test timeout; the reset
    # fixture kills a child that stalls past it.
    for _ in range(2):
        body = await _get(env, api.api_memory_graph_overview, store)
        if body["status"] == memory_graph_service.STATUS_READY:
            return body
        graph = memory_graph_service.graph_for(Path(_tier(env, store)._db_path))
        await asyncio.to_thread(graph.wait_for_build, 50)
    raise AssertionError("the layout never became ready")


def _seed(tier, n, word="zebra", every=1):
    for i in range(n):
        text = f"note {i} about {word}" if i % every == 0 else f"note {i} about otters"
        assert tier.set_semantic(f"user.n{i}", text, 0.9, "user_explicit") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_each_node_names_its_links_both_ways_and_a_forgotten_memory_loses_them(env, name):
    tier = _tier(env, name)
    _seed(tier, 30)
    # Two tight topics, so each memory has near neighbours above the floor.
    table = "memory_items" if tier.algorithm_version == "v2" else "semantic_memory"
    with tier._db_lock:
        for i in range(30):
            v = (1.0, 0.02 * i, 0.0, 0.0) if i % 2 else (0.0, 0.0, 1.0, 0.02 * i)
            tier.db.execute(
                f"UPDATE {table} SET embedding = ? WHERE key = ?",
                (struct.pack("4f", *v), f"user.n{i}"),
            )
        tier.db.commit()
    await _ready(env, name)
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    links = {n["id"]: {other: sim for other, sim in n["links"]} for n in page["nodes"]}
    assert any(links.values()), "a store of near-identical memories has links"
    for a, out in links.items():
        for b, sim in out.items():
            assert links[b][a] == sim
            assert sim >= 0.55
    gone = next(i for i, out in links.items() if out)
    tier.delete_semantic(gone, "user_explicit")
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    assert all(gone not in {o for o, _ in n["links"]} for n in page["nodes"])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_overview_counts_every_memory_in_the_store(env, name):
    _seed(_tier(env, name), 30)
    body = await _ready(env, name)
    assert body["totals"].get("fact", 0) == 30
    assert sum(c["count"] for c in body["clusters"]) == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", *STORES])
async def test_activity_locates_ids_in_the_overview_without_reading_node_tiles(env, name):
    from kiro_crew import memory_graph_activity

    _seed(_tier(env, name), 30)
    overview = await _ready(env, name)
    frame = await asyncio.to_thread(
        memory_graph_activity._located_frame, name, "recall", ["user.n0", "user.n29"]
    )
    assert frame["layout"] == overview["layout"]
    assert set(frame["clusters"]) == {"user.n0", "user.n29"}
    assert set(frame["clusters"].values()) <= {c["id"] for c in overview["clusters"]}
    assert frame["store"] == ("" if name == "default" else name)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_search_finds_every_match_none_of_them_loaded(env, name):
    _seed(_tier(env, name), 300, every=6)
    await _ready(env, name)

    body = await _get(env, api.api_memory_graph_search, name, q="zebra")

    assert body["total"] == 50
    assert {m["id"] for m in body["matches"]} == {f"user.n{i}" for i in range(0, 300, 6)}
    assert all(isinstance(m["x"], float) and isinstance(m["y"], float) for m in body["matches"])
    # Every match names its cluster, so the page counts hits per topic unloaded.
    overview = await _get(env, api.api_memory_graph_overview, name)
    assert {m["cluster"] for m in body["matches"]} <= {c["id"] for c in overview["clusters"]}
    assert all(m["score"] == 1.0 for m in body["matches"])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_graph_search_set_and_count_equal_the_list_with_word_and_meaning_hits(env, name):
    from kiro_crew import memory_edit as records

    tier = _tier(env, name)
    tier.embed_fn = lambda text: (
        [1.0, 0.0] if "checkout" in text or text == "worktree" else [0.0, 1.0]
    )
    for key, text in (
        ("user.word", "worktree keyword"),
        ("user.meaning", "checkout notes"),
        ("user.both", "worktree checkout"),
    ):
        assert tier.set_semantic(key, text, 0.9, "user_explicit") is None
    await _ready(env, name)
    semantic = await asyncio.to_thread(records.list_records, tier, {"q": "worktree"}, meaning=True)
    assert {row["id"] for row in semantic["entries"]} == {"user.meaning", "user.both"}
    listed = await memory_edit.api_memory_records(
        request(env, query={"store": name, "q": "worktree"}, owner=True)
    )
    assert listed.status == 200
    words = json.loads(listed.text)
    graph = await _get(env, api.api_memory_graph_search, name, q="worktree")
    assert {m["id"] for m in graph["matches"]} == {row["id"] for row in words["entries"]}
    assert {m["id"] for m in graph["matches"]} == {"user.word", "user.both"}
    assert graph["total"] == words["total"] == 2
    assert graph["meaning"] is False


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
        assert {m["id"]: m["score"] for m in graph["matches"]} == {
            row["id"]: row["match"] for row in rows["entries"]
        }
        assert graph["total"] == rows["total"] > 0
        # "worktree keyword" shares the word, not the meaning: meaning leaves it dark.
        assert "user.word" not in {m["id"] for m in graph["matches"]}
        # A box drawn over the lit search counts what the canvas lights.
        selected = await _get(
            env,
            api.api_memory_graph_select,
            name,
            bbox=EVERYWHERE,
            q="worktree",
            mode="meaning",
            **({"kind": graph_kind} if graph_kind else {}),
        )
        assert selected["count"] == graph["total"]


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
    box = {**query, "bbox": EVERYWHERE}
    refused = await api.api_memory_graph_select(request(env, query=box, owner=True))
    assert refused.status == 409
    bad = await api.api_memory_graph_select(
        request(env, query={**box, "mode": "fuzzy"}, owner=True)
    )
    assert bad.status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_box_select_counts_nodes_never_loaded_and_the_list_shows_them(env, name):
    _seed(_tier(env, name), 120)
    await _ready(env, name)
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE, limit="5")
    assert len(page["nodes"]) == 5

    selected = await _get(env, api.api_memory_graph_select, name, bbox=EVERYWHERE)
    assert selected["count"] == 120

    listed = await memory_edit.api_memory_records(
        request(
            env,
            query={
                "store": name,
                "box": EVERYWHERE,
                "box_layout": selected["layout"],
                "limit": "100",
            },
            owner=True,
        )
    )
    assert listed.status == 200, listed.text
    assert json.loads(listed.text)["total"] == 120


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_box_search_counts_and_lists_only_matching_memories(env, name):
    _seed(_tier(env, name), 12, every=3)
    await _ready(env, name)
    selected = await _get(env, api.api_memory_graph_select, name, bbox=EVERYWHERE, q="zebra")
    assert selected["count"] == 4
    searched = await _get(env, api.api_memory_graph_search, name, q="zebra")
    assert selected["count"] == searched["total"]
    filters = {"box": EVERYWHERE, "box_layout": selected["layout"]}
    listed = await _get(env, memory_edit.api_memory_records, name, q="zebra", **filters)
    assert {e["id"] for e in listed["entries"]} == {m["id"] for m in searched["matches"]}
    preview = await memory_edit.api_memory_bulk_preview(
        request(
            env,
            body={
                "store": name,
                "selection": {"query": {"q": "zebra", "filters": filters}, "exclude": []},
                "operation": {"type": "forget"},
            },
            owner=True,
        )
    )
    assert preview.status == 200, preview.text
    assert json.loads(preview.text)["matched_count"] == 4
    for query in ({"q": "absent"}, {"q": "zebra", "kind": "lesson"}):
        empty = await _get(env, api.api_memory_graph_select, name, bbox=EVERYWHERE, **query)
        assert empty["count"] == 0
    one = searched["matches"][0]
    box = f"{one['x'] - 1e-6},{one['y'] - 1e-6},{one['x'] + 1e-6},{one['y'] + 1e-6}"
    inside = await _get(env, api.api_memory_graph_select, name, bbox=box, q="zebra")
    assert inside["count"] == 1


@pytest.mark.asyncio
async def test_a_box_over_a_capped_search_counts_only_the_lit_matches(env, monkeypatch):
    _seed(_tier(env, "default"), 6, every=3)
    await _ready(env, "default")
    cap = api.SEARCH_CAP
    monkeypatch.setattr(api, "SEARCH_CAP", 1)
    searched = await _get(env, api.api_memory_graph_search, "default", q="zebra")
    assert searched["total"] == 2
    assert len(searched["matches"]) == 1
    selected = await _get(env, api.api_memory_graph_select, "default", bbox=EVERYWHERE, q="zebra")
    assert selected["count"] == 1
    spec = Path(__file__).parents[1] / "docs/system-specs/modules/memory-skills-hooks.md"
    (row,) = [
        line
        for line in spec.read_text(encoding="utf-8").splitlines()
        if line.startswith("| GET | `/api/memory/graph/select` |")
    ]
    assert f"first {cap:,}" in row
    assert "all matches" not in row and "every match" not in row


@pytest.mark.asyncio
async def test_a_box_lists_only_the_records_inside_it(env):
    name = "member-alice"
    _seed(_tier(env, name), 40)
    await _ready(env, name)
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    one = page["nodes"][0]
    box = f"{one['x'] - 1e-6},{one['y'] - 1e-6},{one['x'] + 1e-6},{one['y'] + 1e-6}"

    listed = await memory_edit.api_memory_records(
        request(env, query={"store": name, "box": box, "box_layout": page["layout"]}, owner=True)
    )
    body = json.loads(listed.text)
    assert [e["id"] for e in body["entries"]] == [one["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_box_pages_cover_every_node(env, name):
    _seed(_tier(env, name), 75)
    await _ready(env, name)
    seen, cursor = [], None
    for _ in range(75):
        query = {"bbox": EVERYWHERE, "limit": "20", **({"cursor": cursor} if cursor else {})}
        page = await _get(env, api.api_memory_graph_nodes, name, **query)
        seen += [n["id"] for n in page["nodes"]]
        cursor = page["cursor"]
        if cursor is None:
            break
    assert cursor is None
    assert sorted(seen) == sorted(f"user.n{i}" for i in range(75))


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_new_and_forgotten_memories_reach_the_graph_without_a_rebuild(env, name):
    tier = _tier(env, name)
    _seed(tier, 30)
    await _ready(env, name)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    built_at = graph.sidecar.meta()["built_at"]

    assert tier.set_semantic("user.late", "arrived after the build", 0.9, "user_explicit") is None
    tier.delete_semantic("user.n3", "user_explicit")
    await _get(env, api.api_memory_graph_overview, name)

    ids = set(graph.sidecar.ids_in_box((-1e9, -1e9, 1e9, 1e9)))
    assert "user.late" in ids and "user.n3" not in ids
    assert graph.sidecar.meta()["built_at"] == built_at


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
@pytest.mark.parametrize("change", ["backfill", "new", "forget"])
async def test_box_revision_tracks_reconciled_placements(env, name, change):
    tier = _tier(env, name)
    _seed(tier, 30)
    table = "memory_items" if tier.algorithm_version == "v2" else "semantic_memory"
    vector = struct.pack("4f", 1.0, 0.0, 0.0, 0.0)
    with tier._db_lock:
        tier.db.execute(f"UPDATE {table} SET embedding = ? WHERE key != 'user.n0'", (vector,))
        tier.db.commit()
    first = await _ready(env, name)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    built_at = graph.sidecar.meta()["built_at"]
    assert first["layout"] == f"{built_at}.0"
    before = graph.sidecar.positions(["user.n0"])["user.n0"]
    selected = await _get(env, api.api_memory_graph_select, name, bbox=EVERYWHERE)
    filters = {"box": EVERYWHERE, "box_layout": selected["layout"]}
    selection = {"query": {"filters": filters}, "exclude": []}
    body = {"store": name, "selection": selection, "operation": {"type": "forget"}}
    preview = await memory_edit.api_memory_bulk_preview(request(env, body=body, owner=True))
    assert preview.status == 200, preview.text
    token = json.loads(preview.text)["preview_id"]

    if change == "backfill":
        with tier._db_lock:
            tier.db.execute(f"UPDATE {table} SET embedding = ? WHERE key = 'user.n0'", (vector,))
            tier.db.commit()
    elif change == "new":
        assert tier_write(tier, "user.late", "new memory")
    else:
        tier.delete_semantic("user.n0", "user_explicit")
    current = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    assert graph.sidecar.meta()["built_at"] == built_at
    if change == "forget":
        assert current["layout"] == first["layout"]
        assert "user.n0" not in {n["id"] for n in current["nodes"]}
        listed = await _get(env, memory_edit.api_memory_records, name, **filters)
        assert listed["total"] == 29
        return
    if change == "backfill":
        assert graph.sidecar.positions(["user.n0"])["user.n0"] != before
    else:
        assert "user.late" in {n["id"] for n in current["nodes"]}
    assert current["layout"] == f"{built_at}.1"
    listed = await memory_edit.api_memory_records(
        request(env, query={"store": name, **filters}, owner=True)
    )
    assert listed.status == 409, listed.text
    for handler, payload in (
        (memory_edit.api_memory_bulk_preview, body),
        (memory_edit.api_memory_bulk_apply, {"store": name, "preview_id": token}),
    ):
        response = await handler(request(env, body=payload, owner=True))
        assert response.status == 409, response.text
        assert json.loads(response.text)["code"] == "stale_memory_box"
    unchanged = await _get(env, memory_edit.api_memory_records, name)
    assert unchanged["total"] == (31 if change == "new" else 30)


@pytest.mark.asyncio
async def test_every_reply_names_the_layout_and_a_rebuild_changes_it(env, monkeypatch):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    first = (await _ready(env, name))["layout"]
    replies = [
        await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE),
        await _get(env, api.api_memory_graph_search, name, q="zebra"),
        await _get(env, api.api_memory_graph_select, name, bbox=EVERYWHERE),
    ]
    assert first and all(r["layout"] == first for r in replies)

    graph = memory_graph_service.graph_for(Path(tier._db_path))
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", -1.0)
    await _get(env, api.api_memory_graph_overview, name)  # starts a full rebuild
    await asyncio.to_thread(graph.wait_for_build, 50)
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", 0.2)
    adopted = await _get(env, api.api_memory_graph_overview, name)

    assert adopted["layout"] not in ("", first)


#: One memory of each kind, each with a six-letter word an edit swaps for another
#: six-letter word, so the edited text keeps its byte length.
_EDITABLE = {"fact": "ocelot", "lesson": "walrus", "episode": "wombat"}


def _seed_kinds(tier) -> None:
    _seed(tier, 30)
    assert tier_write(tier, "user.pet", "the pet is an ocelot")
    assert tier_write(tier, "lesson.feed", "Feed the walrus first.")
    # No vector, so the edit cannot move the row's vector fingerprint either.
    assert tier.write_episodic("We met a wombat today", defer_embedding=True)


def _edit(tier, find: str, replacement: str) -> None:
    """The Memory page's own record editor (``memory_edit``), in place."""
    from kiro_crew import memory_edit as edits

    body = {
        "selection": {"query": {"q": find}},
        "operation": {"type": "replace_text", "find": find, "replacement": replacement},
    }
    preview = edits.preview_edit(tier, "graph", b"secret", body)
    assert edits.apply_edit(tier, "graph", b"secret", preview["preview_id"])["changed_count"] == 1


async def _revision(env, name) -> str:
    return (await _get(env, api.api_memory_graph_overview, name))["revision"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
@pytest.mark.parametrize(
    "change", ["add", "remove", "retire", "edit-fact", "edit-lesson", "edit-episode", "rebuild"]
)
async def test_the_overview_revision_moves_when_a_node_page_can_differ(
    env, monkeypatch, name, change
):
    tier = _tier(env, name)
    _seed_kinds(tier)
    first = (await _ready(env, name))["revision"]
    assert first and await _revision(env, name) == first

    graph = memory_graph_service.graph_for(Path(tier._db_path))
    if change == "add":
        assert tier_write(tier, "user.late", "arrived after the build")
    elif change == "remove":
        tier.delete_semantic("user.n3", "user_explicit")
    elif change == "retire":
        # Conflict retirement tombstones an experience with no revision row.
        table = "memory_items" if tier.algorithm_version == "v2" else "episodic_memories"
        with tier._db_lock:
            tier.db.execute(f"UPDATE {table} SET is_deleted = 1 WHERE text LIKE '%wombat%'")
            tier.db.commit()
    elif change.startswith("edit-"):
        word = _EDITABLE[change.removeprefix("edit-")]
        _edit(tier, word, "marmot")
        page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
        labels = " ".join(n["label"] for n in page["nodes"])
        assert "marmot" in labels and word not in labels
    else:
        monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", -1.0)
        await _get(env, api.api_memory_graph_overview, name)  # starts a full rebuild
        await asyncio.to_thread(graph.wait_for_build, 50)
        monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", 0.2)
    moved = await _revision(env, name)

    assert moved not in ("", first)
    assert await _revision(env, name) == moved


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
@pytest.mark.parametrize("change", ["exemption", "process"])
async def test_the_overview_revision_moves_when_redaction_or_the_process_changes(
    env, monkeypatch, name, change
):
    from kiro_crew.security import exfil

    tier = _tier(env, name)
    _seed_kinds(tier)
    first = (await _ready(env, name))["revision"]
    assert await _revision(env, name) == first

    if change == "exemption":
        # A companion that trusts one more host: the chain answers differently.
        monkeypatch.setattr(exfil, "_exempt_exact_hosts", lambda: frozenset({"tenant.example"}))
    else:
        monkeypatch.setattr(api, "_PROCESS", "another")
    moved = await _revision(env, name)

    assert moved != first
    assert await _revision(env, name) == moved


def _retire_around_the_writers(tier, word: str) -> None:
    """Tombstone a row the way foreign code would: no revision row."""
    table = "memory_items" if tier.algorithm_version == "v2" else "episodic_memories"
    with tier._db_lock:
        tier.db.execute(f"UPDATE {table} SET is_deleted = 1 WHERE text LIKE ?", (f"%{word}%",))
        tier.db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_refresh_reconciles_a_write_that_moves_no_stamp_and_a_poll_does_not(
    env, monkeypatch, name
):
    tier = _tier(env, name)
    _seed_kinds(tier)
    await _ready(env, name)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    (wombat,) = graph.sidecar.ids_in_box((-1e9, -1e9, 1e9, 1e9), ["episode"])
    # Neither the file stamp nor the revision counter moves for this write.
    monkeypatch.setattr(memory_graph_service, "_files_stamp", lambda _path: ("held",))
    await _revision(env, name)
    _retire_around_the_writers(tier, "wombat")
    calls = []
    real = graph._reconcile
    monkeypatch.setattr(graph, "_reconcile", lambda *a: (calls.append(1), real(*a)))

    await _get(env, api.api_memory_graph_overview, name)
    await _get(env, api.api_memory_graph_overview, name, reconcile="yes")
    assert calls == []
    assert wombat in graph.sidecar.ids_in_box((-1e9, -1e9, 1e9, 1e9))

    await _get(env, api.api_memory_graph_overview, name, reconcile="1")
    assert calls == [1]
    assert wombat not in graph.sidecar.ids_in_box((-1e9, -1e9, 1e9, 1e9))


@pytest.mark.asyncio
async def test_forced_reconciles_are_rate_limited_per_store(env, monkeypatch):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 5)
    await _ready(env, name)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    monkeypatch.setattr(memory_graph_service, "_files_stamp", lambda _path: ("held",))
    await _revision(env, name)
    clock = [1000.0]
    monkeypatch.setattr(memory_graph_service, "_embedding_clock", lambda: clock[0])
    calls = []
    real = graph._reconcile
    monkeypatch.setattr(graph, "_reconcile", lambda *a: (calls.append(clock[0]), real(*a)))

    await _get(env, api.api_memory_graph_overview, name, reconcile="1")
    clock[0] += memory_graph_service.FORCED_RECONCILE_SECS - 0.5
    await _get(env, api.api_memory_graph_overview, name, reconcile="1")
    assert len(calls) == 1
    clock[0] += 0.5
    await _get(env, api.api_memory_graph_overview, name, reconcile="1")
    assert len(calls) == 2


def test_a_failed_counter_read_keeps_the_last_known_value():
    """A busy store must not read as a change, nor as a counter of 0."""

    class Busy:
        def execute(self, *_args):
            raise memory_graph_service.sqlite3.OperationalError("database is locked")

    assert memory_graph_service._revision_seq(Busy(), 7) == 7
    assert memory_graph_service._revision_seq(Busy()) is None


def test_a_store_with_no_autoincrement_row_yet_counts_zero(tmp_path):
    db = memory_graph_service.sqlite3.connect(tmp_path / "s.db")
    db.execute("CREATE TABLE memory_revisions (id INTEGER PRIMARY KEY AUTOINCREMENT)")
    assert memory_graph_service._revision_seq(db, 7) == 0
    db.execute("INSERT INTO memory_revisions DEFAULT VALUES")
    assert memory_graph_service._revision_seq(db, 7) == 1
    db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_a_commit_the_file_stamp_misses_still_moves_the_overview_revision(
    env, monkeypatch, name
):
    tier = _tier(env, name)
    _seed_kinds(tier)
    await _ready(env, name)
    # A commit in the same mtime tick with a WAL of the same size: the stamp holds.
    monkeypatch.setattr(memory_graph_service, "_files_stamp", lambda _path: ("held",))
    first = await _revision(env, name)
    assert await _revision(env, name) == first

    _edit(tier, "ocelot", "marmot")

    assert await _revision(env, name) != first


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
@pytest.mark.parametrize("write", ["access", "event", "meta"])
async def test_a_write_that_changes_no_memory_leaves_the_overview_revision(env, name, write):
    tier = _tier(env, name)
    _seed_kinds(tier)
    first = (await _ready(env, name))["revision"]
    db_path = Path(tier._db_path)
    stamp = memory_graph_service._files_stamp(db_path)
    now = datetime.now(timezone.utc).isoformat()
    table = "memory_items" if tier.algorithm_version == "v2" else "episodic_memories"
    sql = {
        "access": (f"UPDATE {table} SET last_accessed_at = ?", (now,)),
        "event": (
            "INSERT INTO memory_events (event_type, memory_type, memory_key, source, created_at) "
            "VALUES ('recall', 'episodic', 'k', 'test', ?)",
            (now,),
        ),
        "meta": (
            "INSERT INTO memory_meta (key, value, updated_at) VALUES ('graph.test', '1', ?)",
            (now,),
        ),
    }[write]
    with tier._db_lock:
        tier.db.execute(*sql)
        tier.db.commit()
    # The store's files moved, so the read below reconciles.
    assert memory_graph_service._files_stamp(db_path) != stamp

    assert await _revision(env, name) == first
    assert await _revision(env, name) == first


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_a_new_day_moves_the_overview_revision_only_when_a_weight_changed(
    env, monkeypatch, manual_clock, name
):
    from kiro_crew import memory_decay

    manual_clock.install(monkeypatch, memory_graph_service, time=False, datetime=True)
    tier = _tier(env, name)
    _seed(tier, 5)
    assert tier.write_episodic("aged memory", tags=["t"], defer_embedding=True)
    created = (manual_clock.now(timezone.utc) - timedelta(days=30)).isoformat()
    table = "memory_items" if tier.algorithm_version == "v2" else "episodic_memories"
    with tier._db_lock:
        tier.db.execute(f"UPDATE {table} SET created_at = ? WHERE text = 'aged memory'", (created,))
        tier.db.commit()
    first = (await _ready(env, name))["revision"]
    assert await _revision(env, name) == first

    manual_clock.advance(timedelta(days=1).total_seconds())
    after = await _revision(env, name)

    # Facts never fade, and a V2 store fades nothing: their weights stay 1.
    assert (after != first) == memory_decay.applies(tier)


def _clock_at(monkeypatch, when: datetime):
    """A frozen clock for the graph service, reading *when* (UTC)."""
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock(start=when.timestamp())
    clock.install(monkeypatch, memory_graph_service, time=False, datetime=True)
    return clock


def _fading_store(env, created: datetime):
    """Global memory (a store that fades) with one experience written at *created*."""
    tier = _tier(env, "default")
    _seed(tier, 5)
    assert tier.write_episodic("aged memory", tags=["t"], defer_embedding=True)
    with tier._db_lock:
        tier.db.execute(
            "UPDATE episodic_memories SET created_at = ? WHERE text = 'aged memory'",
            (created.isoformat(),),
        )
        tier.db.commit()
    return tier


def _stamp_access(tier, when: datetime) -> None:
    """What a recall writes: the access stamp, nothing else."""
    with tier._db_lock:
        tier.db.execute("UPDATE episodic_memories SET last_accessed_at = ?", (when.isoformat(),))
        tier.db.commit()


@pytest.mark.asyncio
async def test_an_access_stamp_inside_one_utc_day_leaves_the_revision(env, monkeypatch):
    morning = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    clock = _clock_at(monkeypatch, morning)
    # The row's own day line (13:00) falls inside this UTC day.
    tier = _fading_store(env, morning - timedelta(days=30) + timedelta(hours=3))
    first = (await _ready(env, "default"))["revision"]
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    calls = []
    real = graph._reconcile
    monkeypatch.setattr(graph, "_reconcile", lambda *a: (calls.append(1), real(*a)))

    clock.advance(timedelta(hours=5).total_seconds())
    _stamp_access(tier, clock.now(timezone.utc))

    assert await _revision(env, "default") == first
    assert calls == [1]


@pytest.mark.asyncio
async def test_the_weights_and_their_key_turn_over_together_at_utc_midnight(
    env, monkeypatch, local_tz
):
    # A host far from UTC: at UTC+14 its local midnight falls at 10:00 UTC.
    local_tz("Pacific/Kiritimati")
    before = datetime(2026, 12, 1, 23, 59, tzinfo=timezone.utc)
    clock = _clock_at(monkeypatch, before)
    tier = _fading_store(env, before - timedelta(days=30, hours=11))
    first = (await _ready(env, "default"))["revision"]
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    day = graph._weights_key[0]

    clock.advance(30)
    _stamp_access(tier, clock.now(timezone.utc))
    assert await _revision(env, "default") == first
    assert graph._weights_key[0] == day

    clock.advance(60)  # 00:00:30 UTC
    _stamp_access(tier, clock.now(timezone.utc))
    moved = await _revision(env, "default")
    assert moved != first
    assert graph._weights_key[0] == "2026-12-02"

    clock.advance(timedelta(hours=1).total_seconds())
    _stamp_access(tier, clock.now(timezone.utc))
    assert await _revision(env, "default") == moved


@pytest.mark.asyncio
async def test_refresh_reads_its_clock_while_it_holds_the_store_lock(env, monkeypatch):
    tier = _fading_store(env, datetime(2026, 11, 1, tzinfo=timezone.utc))
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    held: list[bool] = []
    real = memory_graph_service.datetime

    class Watched(real):  # type: ignore[misc, valid-type]
        @classmethod
        def now(cls, tz=None):
            held.append(graph._lock.locked())
            return real.now(tz)

    monkeypatch.setattr(memory_graph_service, "datetime", Watched)
    assert await asyncio.to_thread(graph.refresh, tier) == memory_graph_service.STATUS_READY
    assert held == [True]


@pytest.mark.asyncio
async def test_a_store_without_a_revision_counter_is_read_again_once_per_reconcile(
    env, monkeypatch
):
    clock = _clock_at(monkeypatch, datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc))
    tier = _fading_store(env, datetime(2026, 11, 1, tzinfo=timezone.utc))
    # The read the product makes when the store has no memory_revisions table.
    monkeypatch.setattr(memory_graph_service, "_revision_seq", lambda _db, last=None: None)
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    forced_clock = [1000.0]
    monkeypatch.setattr(memory_graph_service, "_embedding_clock", lambda: forced_clock[0])
    builds: list[int] = []
    monkeypatch.setattr(
        memory_graph_service.gl, "spawn_rebuild", lambda *_a: builds.append(1) or _HeldBuild()
    )
    reconciles: list[int] = []
    real = graph._reconcile
    monkeypatch.setattr(graph, "_reconcile", lambda *a: (reconciles.append(1), real(*a)))

    async def overview(**query) -> str:
        body = await _get(env, api.api_memory_graph_overview, "default", **query)
        assert body["status"] == memory_graph_service.STATUS_READY
        return body["revision"]

    seen = [await overview()]
    triggers = ["file", "file", "forced", "file"]
    for n, trigger in enumerate(triggers, start=1):
        clock.advance(60)
        forced_clock[0] += memory_graph_service.FORCED_RECONCILE_SECS
        if trigger == "file":
            _stamp_access(tier, clock.now(timezone.utc))
            seen.append(await overview())
        else:
            seen.append(await overview(reconcile="1"))
        assert len(reconciles) == n
        # Plain polls in between change nothing and reconcile nothing.
        for _ in range(3):
            assert await overview() == seen[-1]
        assert len(reconciles) == n

    assert len(set(seen)) == len(triggers) + 1
    assert builds == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_secret_fact_keys_are_redacted_consistently_in_nodes_and_search(env, name):
    token = synthetic_credentials.github_classic()
    key = f"user.{token}"
    tier = _tier(env, name)
    assert tier_write(tier, "user.secret", "zebra")
    # Stored keys can predate today's write validation or come from an import.
    table = "memory_items" if tier.algorithm_version == "v2" else "semantic_memory"
    with tier._db_lock:
        tier.db.execute(f"UPDATE {table} SET key = ? WHERE key = ?", (key, "user.secret"))
        if tier.algorithm_version == "v2":
            tier.db.execute("UPDATE memory_items SET id = ? WHERE key = ?", (f"key:{key}", key))
        tier.db.commit()
    await _ready(env, name)

    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    search = await _get(env, api.api_memory_graph_search, name, q="zebra")
    # Read again: the second reply comes from the redaction cache and is as clean.
    again = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    for reply in (page, search, again):
        assert token[4:] not in json.dumps(reply)
    assert again["nodes"] == page["nodes"]
    assert len(page["nodes"]) == search["total"] == 1
    node = page["nodes"][0]
    match = search["matches"][0]
    assert node["id"] == match["id"]
    assert node["id"].startswith(node["record"]["id"] + "#")
    assert node["id"] != key
    for value in (node["id"], node["record"]["id"], node["label"], match["id"]):
        assert token[:4] not in value
        assert token[4:] not in value
    # Search highlights by node id; the opaque ref still opens the same record.
    assert node["id"] in {m["id"] for m in search["matches"]}
    listed = await _get(env, memory_edit.api_memory_records, name, ref=node["ref"])
    assert [e["id"] for e in listed["entries"]] == [node["record"]["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_two_keys_that_redact_alike_stay_two_nodes_each_opening_its_own(env, name):
    first, second = synthetic_credentials.github_classic(
        seed=1
    ), synthetic_credentials.github_classic(seed=2)
    assert first != second
    tier = _tier(env, name)
    assert tier_write(tier, "user.one", "zebra one")
    assert tier_write(tier, "user.two", "zebra two")
    table = "memory_items" if tier.algorithm_version == "v2" else "semantic_memory"
    with tier._db_lock:
        for old, token in (("user.one", first), ("user.two", second)):
            tier.db.execute(f"UPDATE {table} SET key = ? WHERE key = ?", (f"user.{token}", old))
            if tier.algorithm_version == "v2":
                tier.db.execute(
                    "UPDATE memory_items SET id = ? WHERE key = ?",
                    (f"key:user.{token}", f"user.{token}"),
                )
        tier.db.commit()
    await _ready(env, name)

    nodes = (await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE))["nodes"]
    search = await _get(env, api.api_memory_graph_search, name, q="zebra")
    # Both redact to the same text, yet the browser, which keys nodes by id, gets two.
    assert nodes[0]["record"]["id"] == nodes[1]["record"]["id"]
    assert len({n["id"] for n in nodes}) == 2
    assert {m["id"] for m in search["matches"]} == {n["id"] for n in nodes}
    for token in (first, second):
        assert token[4:] not in json.dumps(nodes)
    # The suffix is keyed with the layout file's own salt, which no reply carries:
    # from the stored id alone, nobody can check a guess against it.
    salt = memory_graph_service.graph_for(Path(tier._db_path)).sidecar.id_salt()
    assert salt.hex() not in json.dumps([nodes, search])
    for token in (first, second):
        raw = f"user.{token}"
        bare = hashlib.blake2b(raw.encode(), digest_size=4).hexdigest()
        keyed = hashlib.blake2b(raw.encode(), digest_size=4, key=salt).hexdigest()
        assert not any(n["id"].endswith(bare) for n in nodes)
        assert any(n["id"].endswith("#" + keyed) for n in nodes)
    # Each node's ref still opens its own memory.
    opened = set()
    for n in nodes:
        listed = await _get(env, memory_edit.api_memory_records, name, ref=n["ref"])
        assert len(listed["entries"]) == 1
        opened.add(listed["entries"][0]["text"])
    assert opened == {json.dumps("zebra one"), json.dumps("zebra two")}


@pytest.mark.asyncio
async def test_a_secret_across_the_label_cut_is_redacted_whole(env):
    name = "member-alice"
    token = synthetic_credentials.github_classic()
    # The label is "user.secret = <text>": the token starts at character 47 of
    # it, so a cut at 80 before redaction would leave 33 of its characters.
    text = "x" * 32 + " " + token + " tail"
    assert tier_write(_tier(env, name), "user.secret", text)
    await _ready(env, name)

    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    label = next(n["label"] for n in page["nodes"] if n["id"] == "user.secret")
    assert token[4:30] not in label
    assert len(label) <= memory_graph_files.LABEL_CHARS


def test_a_remembered_redaction_follows_the_contexts_exempt_prefixes(monkeypatch):
    """The token-parameter exemption is read from the installed context, which can move.

    An answer cached under one prefix set must not be served under another: in the
    tightened direction that would return a token the current set redacts.
    """
    prefix = "https://approve.example.com/auth"  # neutral placeholder, not a real host
    value = "Zq7vK2mP9xR4tL8nW3cY6bH1"
    link = f"Approve here: {prefix}?token={value} then reply."
    prefixes = [(prefix,)]
    monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: prefixes[0])

    assert value in api._redacted(link)
    prefixes[0] = ()
    assert value not in api._redacted(link)
    prefixes[0] = (prefix,)
    assert value in api._redacted(link)


@pytest.mark.asyncio
async def test_a_fresh_gateway_reads_the_builds_redactions_instead_of_running_the_chain(
    env, monkeypatch
):
    """The build files every id and label redacted; a gateway that just started
    (nothing remembered in its process) answers a whole page from the file."""
    name = "member-alice"
    _seed(_tier(env, name), 40)
    await _ready(env, name)
    graph_redact.clear()
    calls = []
    real = graph_redact._chain
    monkeypatch.setattr(graph_redact, "_chain", lambda text: calls.append(text) or real(text))
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    assert len(page["nodes"]) == 40
    assert calls == []
    # The file's answers are the chain's own.
    graph_redact.clear()
    monkeypatch.setattr(graph_redact, "_chain", real)
    direct = [graph_redact.redact(n["label"]) for n in page["nodes"]]
    assert [n["label"] for n in page["nodes"]] == direct


@pytest.mark.asyncio
async def test_redactions_filed_by_an_older_chain_are_redacted_again(env, monkeypatch):
    """An upgrade that changes the redaction code must not be answered by what
    the old code filed: the chain runs again for every label on the page."""
    name = "member-alice"
    _seed(_tier(env, name), 12)
    await _ready(env, name)
    graph_redact.clear()
    monkeypatch.setattr(graph_redact, "chain_identity", lambda: "a newer chain")
    calls = []
    real = graph_redact._chain
    monkeypatch.setattr(graph_redact, "_chain", lambda text: calls.append(text) or real(text))
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    assert len(page["nodes"]) == 12
    assert calls


@pytest.mark.asyncio
async def test_a_node_page_is_sent_compressed(env):
    name = "member-alice"
    _seed(_tier(env, name), 5)
    await _ready(env, name)
    response = await api.api_memory_graph_nodes(
        request(env, query={"store": name, "bbox": EVERYWHERE}, owner=True)
    )
    assert response.status == 200
    assert response.compression


@pytest.mark.asyncio
async def test_drift_rebuilds_wait_until_embedding_stops(env, monkeypatch):
    """While rows keep getting their vectors, each moves into its topic and the
    layout is not rebuilt; once embedding goes quiet, one rebuild settles it."""
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    await _ready(env, name)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", -1.0)
    clock = [1000.0]
    monkeypatch.setattr(memory_graph_service, "_embedding_clock", lambda: clock[0])
    graph._embedded_at = clock[0]  # a row got its vector just now
    await _get(env, api.api_memory_graph_overview, name)
    assert graph._build is None
    clock[0] += memory_graph_service.EMBEDDING_QUIET_SECS + 1
    await _get(env, api.api_memory_graph_overview, name)
    assert graph._build is not None
    await asyncio.to_thread(graph.wait_for_build, 50)


def tier_write(tier, key: str, value: str) -> bool:
    return tier.set_semantic(key, value, 0.9, "user_explicit") is None


@pytest.mark.asyncio
async def test_a_write_during_the_reconcile_after_a_rebuild_reaches_the_graph(env, monkeypatch):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    await _ready(env, name)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", -1.0)
    await _get(env, api.api_memory_graph_overview, name)  # starts a full rebuild
    await asyncio.to_thread(graph.wait_for_build, 50)

    real = graph._reconcile
    calls = []

    def reconcile_then_write(*args):
        real(*args)
        if not calls:
            calls.append(1)
            assert (
                tier.set_semantic("user.mid", "written mid-reconcile", 0.9, "user_explicit") is None
            )

    monkeypatch.setattr(graph, "_reconcile", reconcile_then_write)
    await _get(env, api.api_memory_graph_overview, name)  # adopts the build
    assert calls
    await _get(env, api.api_memory_graph_overview, name)

    assert "user.mid" in set(graph.sidecar.ids_in_box((-1e9, -1e9, 1e9, 1e9)))


class _HeldBuild:
    """A rebuild child that has not exited yet, until it is killed."""

    def __init__(self):
        self.killed = False

    def poll(self):
        return -9 if self.killed else None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return None


@pytest.mark.asyncio
async def test_the_old_layout_serves_during_a_rebuild_and_forgetting_it_ends_the_build(
    env, monkeypatch
):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    await _ready(env, name)
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", -1.0)
    monkeypatch.setattr(memory_graph_service.gl, "spawn_rebuild", lambda *_a: _HeldBuild())

    assert (
        tier.set_semantic("user.late", "arrived during the rebuild", 0.9, "user_explicit") is None
    )
    for _ in range(2):
        body = await _get(env, api.api_memory_graph_overview, name)
        assert body["status"] == memory_graph_service.STATUS_READY
        assert body["totals"]["fact"] == 31
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    held, out = graph._build.proc, graph._build.out
    assert isinstance(held, _HeldBuild)
    out.write_bytes(b"half a build")

    memory_graph_service.forget_graphs()

    assert held.killed
    assert not out.exists()


class _StuckBuild(_HeldBuild):
    """A build child that never exits; waiting on it is a test failure."""

    def wait(self, timeout=None):
        # Only the reset's stop() may wait, after it killed the child.
        assert self.killed, "a graph request waited on the build child"


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["overview", "nodes", "search", "select"])
async def test_a_request_during_a_build_answers_at_once_without_waiting(env, monkeypatch, route):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    monkeypatch.setattr(memory_graph_service.gl, "spawn_rebuild", lambda *_a: _StuckBuild())
    handler = getattr(api, f"api_memory_graph_{route}")

    for _ in range(3):
        body = await _get(env, handler, name, bbox=EVERYWHERE, q="zebra")
        assert body["status"] == memory_graph_service.STATUS_BUILDING

    graph = memory_graph_service.graph_for(Path(_tier(env, name)._db_path))
    assert isinstance(graph._build.proc, _StuckBuild)


@pytest.mark.asyncio
async def test_a_build_an_earlier_gateway_left_is_removed_when_a_new_build_starts(env, monkeypatch):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    await _ready(env, name)
    store_dir = Path(tier._db_path).parent
    # What a gateway that restarted mid-build leaves: its pid's file and journal.
    left = store_dir / memory_graph_files.building_name(999_999_999)
    left.write_bytes(b"half a build")
    journal = Path(f"{left}-journal")
    journal.write_bytes(b"j")
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", -1.0)
    monkeypatch.setattr(memory_graph_service.gl, "spawn_rebuild", lambda *_a: _HeldBuild())

    assert tier.set_semantic("user.late", "starts a rebuild", 0.9, "user_explicit") is None
    await _get(env, api.api_memory_graph_overview, name)

    assert memory_graph_service.graph_for(Path(tier._db_path))._build is not None
    assert not left.exists()
    assert not journal.exists()
    assert (store_dir / memory_graph_files.GRAPH_LAYOUT_FILE).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_a_node_opens_its_own_record_in_the_list(env, name):
    tier = _tier(env, name)
    _seed(tier, 5)
    assert tier.write_episodic("a lesson-free experience", tags=["t"], defer_embedding=True)
    await _ready(env, name)
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    for node in page["nodes"]:
        listed = await memory_edit.api_memory_records(
            request(env, query={"store": name, "ref": node["ref"]}, owner=True)
        )
        entries = json.loads(listed.text)["entries"]
        assert [(e["kind"], e["id"]) for e in entries] == [
            (node["record"]["kind"], node["record"]["id"])
        ]


@pytest.mark.asyncio
async def test_node_labels_are_the_memory_text(env):
    name = "member-alice"
    assert (
        _tier(env, name).set_semantic("user.pet", "alice has a cat", 0.9, "user_explicit") is None
    )
    await _ready(env, name)
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    assert [n["label"] for n in page["nodes"]] == ["user.pet = alice has a cat"]


def _age(tier, text: str, days: int) -> None:
    """Backdate the experience *text* by *days* in the table its store keeps it in."""
    row = next(r for r in tier.get_episodic_list(limit=10) if r["text"] == text)
    table = "memory_items" if tier.algorithm_version == "v2" else "episodic_memories"
    when = (datetime.now(tz=timezone.utc) - timedelta(days=days)).isoformat()
    with tier._db_lock:
        tier.db.execute(f"UPDATE {table} SET created_at = ? WHERE id = ?", (when, row["id"]))
        tier.db.commit()


@pytest.mark.asyncio
async def test_experiences_fade_by_their_recall_weight(env):
    tier = _tier(env, "default")
    assert tier.algorithm_version == "v1"
    assert tier.write_episodic("fresh memory", tags=["t"], defer_embedding=True)
    assert tier.write_episodic("old memory", tags=["t"], defer_embedding=True)
    _age(tier, "old memory", 90)
    await _ready(env, "default")

    page = await _get(env, api.api_memory_graph_nodes, "default", bbox=EVERYWHERE, kind="episode")
    weight = {n["label"]: n["weight"] for n in page["nodes"]}
    assert weight["old memory"] < weight["fresh memory"] <= 1.0


@pytest.mark.asyncio
async def test_a_v2_store_draws_no_experience_faded(env):
    tier = _tier(env, "member-alice")
    assert tier.algorithm_version == "v2"
    assert tier.write_episodic("fresh memory", tags=["t"], defer_embedding=True)
    assert tier.write_episodic("old memory", tags=["t"], defer_embedding=True)
    _age(tier, "old memory", 90)
    await _ready(env, "member-alice")

    page = await _get(
        env, api.api_memory_graph_nodes, "member-alice", bbox=EVERYWHERE, kind="episode"
    )
    assert {n["label"]: n["weight"] for n in page["nodes"]} == {
        "old memory": 1.0,
        "fresh memory": 1.0,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [{"bbox": "1,2,3"}, {"bbox": "a,b,c,d"}, {"bbox": EVERYWHERE, "kind": "people"}],
)
async def test_malformed_queries_are_refused(env, query):
    response = await api.api_memory_graph_nodes(
        request(env, query={"store": "member-alice", **query}, owner=True)
    )
    assert response.status == 400


@pytest.mark.asyncio
async def test_a_non_owner_cannot_read_the_graph(env):
    for handler in (
        api.api_memory_graph_overview,
        api.api_memory_graph_nodes,
        api.api_memory_graph_search,
        api.api_memory_graph_select,
    ):
        response = await handler(request(env, query={"store": "member-alice", "bbox": EVERYWHERE}))
        assert response.status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STORES)
async def test_box_from_replaced_layout_is_refused_before_any_edit(env, name, monkeypatch):
    tier = _tier(env, name)
    _seed(tier, 5)
    layout = (await _ready(env, name))["layout"]
    filters = {"box": EVERYWHERE, "box_layout": layout}
    selection = {"query": {"filters": filters}, "exclude": []}
    body = {"store": name, "selection": selection, "operation": {"type": "forget"}}
    preview = await memory_edit.api_memory_bulk_preview(request(env, body=body, owner=True))
    assert preview.status == 200, preview.text
    token = json.loads(preview.text)["preview_id"]
    assert json.loads(preview.text)["changed_count"] == 5

    graph = memory_graph_service.graph_for(Path(tier._db_path))
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", -1.0)
    await _get(env, api.api_memory_graph_overview, name)
    await asyncio.to_thread(graph.wait_for_build, 50)
    monkeypatch.setattr(memory_graph_service.gl, "REBUILD_DRIFT", 0.2)
    adopted = await _get(env, api.api_memory_graph_overview, name)
    assert adopted["layout"] != layout

    for view in ({}, {"sort": "updated", "facets": "1"}):
        listed = await memory_edit.api_memory_records(
            request(env, query={"store": name, **filters, **view}, owner=True)
        )
        assert listed.status == 409, listed.text
        assert json.loads(listed.text)["code"] == "stale_memory_box"
    for handler, payload in (
        (memory_edit.api_memory_records_refresh, {"store": name, "selection": selection}),
        (memory_edit.api_memory_bulk_preview, body),
        (memory_edit.api_memory_bulk_preview, {"store": name, "preview_id": token, "offset": 0}),
        (memory_edit.api_memory_bulk_apply, {"store": name, "preview_id": token}),
    ):
        response = await handler(request(env, body=payload, owner=True))
        assert response.status == 409, response.text
        assert json.loads(response.text)["code"] == "stale_memory_box"
    unchanged = await _get(env, memory_edit.api_memory_records, name)
    assert unchanged["total"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", [None, "", 3, ["L1"]])
async def test_box_requires_a_layout_id(env, layout):
    filters = {"box": EVERYWHERE}
    if layout is not None:
        filters["box_layout"] = layout
    body = {
        "store": "default",
        "selection": {"query": {"filters": filters}},
        "operation": {"type": "forget"},
    }
    response = await memory_edit.api_memory_bulk_preview(request(env, body=body, owner=True))
    assert response.status == 400, response.text
    assert "box_layout" in json.loads(response.text)["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["default", "tag"])
async def test_live_decay_rates_refresh_graph_weights_without_a_write(
    env, monkeypatch, manual_clock, setting
):
    manual_clock.install(monkeypatch, memory_graph_service, time=False, datetime=True)
    tier = _tier(env, "default")
    assert tier.write_episodic("aged memory", tags=["t"], defer_embedding=True)
    created = (manual_clock.now(timezone.utc) - timedelta(days=30)).isoformat()
    with tier._db_lock:
        tier.db.execute("UPDATE episodic_memories SET created_at = ?", (created,))
        tier.db.commit()
    monkeypatch.setattr(tier, "_decay_default", 0.01)
    monkeypatch.setattr(tier, "_decay_by_tag", {})
    await _ready(env, "default")
    before = await _get(env, api.api_memory_graph_nodes, "default", bbox=EVERYWHERE)
    stamp = memory_graph_service._files_stamp(Path(tier._db_path))
    if setting == "default":
        monkeypatch.setattr(tier, "_decay_default", 0.1)
    else:
        tier._decay_by_tag["t"] = 0.1
    after = await _get(env, api.api_memory_graph_nodes, "default", bbox=EVERYWHERE)
    assert memory_graph_service._files_stamp(Path(tier._db_path)) == stamp
    assert after["layout"] == before["layout"]
    assert 0 < after["nodes"][0]["weight"] < before["nodes"][0]["weight"]


def _db(env, name) -> Path:
    return Path(_tier(env, "" if name == "default" else name)._db_path)


def _stores(env, *names):
    """``(name, open store)`` pairs as the gateway's memory loop passes them."""
    return [(n, _tier(env, n)) for n in names or ("default", "member-alice", "member-bob")]


def _closed(env, *names):
    """``(name, database path)`` pairs: stores the gateway has not opened."""
    return [(n, _db(env, n)) for n in names]


def _written_at(env, name, seconds: int) -> None:
    """Set store *name*'s database and WAL modification times to *seconds* past
    a fixed instant, so the pass's order does not hang on the clock's grain."""
    ns = (10**9 + seconds) * 10**9
    for path in (_db(env, name), Path(f"{_db(env, name)}-wal")):
        if path.exists():
            os.utime(path, ns=(ns, ns))


def _spawned(monkeypatch, proc_for=lambda _db, _out: _HeldBuild()):
    """Record each build child the service starts; *proc_for* makes its stand-in."""
    started: list[Path] = []

    def spawn(db_path, out):
        started.append(Path(db_path))
        return proc_for(db_path, out)

    monkeypatch.setattr(memory_graph_service.gl, "spawn_rebuild", spawn)
    return started


def _layout_file(env, name) -> Path:
    return _db(env, name).parent / memory_graph_files.GRAPH_LAYOUT_FILE


def _build_here(env, name, out: Path | None = None) -> Path:
    """Build store *name*'s layout in this process (no child), into *out* or its
    layout file."""
    out = out or _layout_file(env, name)
    memory_graph_service.gl.build_sidecar(_db(env, name), out)
    return out


@pytest.mark.asyncio
async def test_start_up_builds_a_stale_layout_and_leaves_a_current_one_and_an_empty_store(
    env, monkeypatch
):
    for name in STORES:
        _seed(_tier(env, name), 30)
        _build_here(env, name)
    # A layout of another version, as after an update that bumped LAYOUT_VERSION.
    db = sqlite3.connect(_layout_file(env, "default"))
    db.execute("UPDATE meta SET value = ? WHERE key = 'version'", (json.dumps(-1),))
    db.commit()
    db.close()
    started = _spawned(monkeypatch)
    stores = _stores(env)

    assert memory_graph_service.start_due_build(stores) is True
    assert started == [_db(env, "default")]
    assert memory_graph_service.start_due_build(stores) is False
    # The build fails and a graph read takes its exit: the start-up starter does
    # not try that store again; the read path retries on its own clock.
    memory_graph_service.graph_for(_db(env, "default"))._build.proc.kill()
    body = await _get(env, api.api_memory_graph_overview, "default")
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert memory_graph_service.graph_for(_db(env, "default"))._build is None
    assert memory_graph_service.start_due_build(stores) is False
    assert started == [_db(env, "default")]
    assert not _layout_file(env, "member-bob").exists()


@pytest.mark.asyncio
async def test_start_up_builds_stores_with_memories_and_no_layout_one_at_a_time(env, monkeypatch):
    _seed(_tier(env, "member-alice"), 30)
    _seed(_tier(env, "member-bob"), 30)
    _written_at(env, "member-alice", 2)
    _written_at(env, "member-bob", 1)
    started = _spawned(monkeypatch)
    stores = _stores(env)

    assert memory_graph_service.start_due_build(stores) is True
    assert started == [_db(env, "member-alice")]
    # Bob waits while Alice's child runs, and starts once it has exited.
    assert memory_graph_service.start_due_build(stores) is False
    memory_graph_service.graph_for(_db(env, "member-alice"))._build.proc.kill()
    assert memory_graph_service.start_due_build(stores) is True
    assert started == [_db(env, "member-alice"), _db(env, "member-bob")]


@pytest.mark.asyncio
async def test_start_up_on_a_blank_install_spawns_nothing_and_writes_nothing(env, monkeypatch):
    started = _spawned(monkeypatch)

    assert memory_graph_service.start_due_build(_stores(env)) is False
    assert started == []
    for name in ("default", "member-alice", "member-bob"):
        assert sorted(p.name for p in _db(env, name).parent.glob("*graph_layout*")) == []


@pytest.mark.asyncio
async def test_start_up_skips_a_store_whose_upkeep_is_off(env, monkeypatch):
    _seed(_tier(env, "member-alice"), 30)
    started = _spawned(monkeypatch)
    asked: list[str] = []

    def allowed(name):
        asked.append(name)
        return False

    stores = _stores(env, "member-alice")
    assert memory_graph_service.start_due_build(stores, allowed) is False
    assert started == [] and asked == ["member-alice"]


def _tied(monkeypatch, tied: bool) -> None:
    """Make this platform tie the build child to the gateway, or not (Windows)."""
    monkeypatch.setattr(memory_graph_files, "child_tied_to_gateway", lambda: tied)


@pytest.fixture
def stopping(monkeypatch):
    """The process-wide stop signal is set, where the child is tied to the
    gateway: no new build child is admitted."""
    from kiro_crew import shutdown_event

    _tied(monkeypatch, True)
    shutdown_event.set()
    try:
        yield
    finally:
        shutdown_event.clear()


@pytest.mark.asyncio
async def test_once_the_gateway_is_stopping_a_first_graph_open_starts_no_build(
    env, monkeypatch, stopping
):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch)

    body = await _get(env, api.api_memory_graph_overview, name)

    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == []
    assert sorted(_db(env, name).parent.glob("*graph_layout*")) == []


@pytest.mark.asyncio
async def test_once_the_gateway_is_stopping_the_background_pass_starts_no_build(
    env, monkeypatch, stopping
):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch)

    assert memory_graph_service.start_due_build(_stores(env, name)) is False
    assert started == []
    assert sorted(_db(env, name).parent.glob("*graph_layout*")) == []


@pytest.mark.asyncio
async def test_a_finished_build_an_earlier_gateway_left_is_never_adopted(env, monkeypatch):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    # A complete layout of the current version, left unadopted by a gateway that
    # stopped: its file proves nothing about the child's exit, so it is dropped.
    left = _build_here(env, name, _db(env, name).parent / memory_graph_files.building_name(1))
    assert memory_graph_service.LayoutSidecar(left).meta() is not None
    started = _spawned(monkeypatch)

    body = await _get(env, api.api_memory_graph_overview, name)

    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, name)]
    assert not left.exists()
    assert not _layout_file(env, name).exists()


class _UnendingBuild(_HeldBuild):
    """A build child that does not exit within the stop's wait."""

    def wait(self, timeout=None):
        import subprocess

        raise subprocess.TimeoutExpired("build", timeout)


def _half_written(out: Path) -> None:
    """What a child killed inside a write leaves: the file and its journal."""
    out.write_bytes(b"half a build")
    Path(f"{out}-journal").write_bytes(b"j")


@pytest.mark.asyncio
@pytest.mark.parametrize("tied", [True, False], ids=["posix", "windows"])
async def test_a_failed_build_removes_its_journal_only_off_windows(env, monkeypatch, tied):
    _tied(monkeypatch, tied)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    outs: list[Path] = []

    def failed(_db, out):
        outs.append(Path(out))
        _half_written(Path(out))
        return _ExitedBuild(1)

    _spawned(monkeypatch, failed)
    for _ in range(2):
        body = await _get(env, api.api_memory_graph_overview, name)
        assert body["status"] == memory_graph_service.STATUS_BUILDING

    assert not outs[0].exists()
    # On Windows the journal waits for the next build's start, as on main.
    assert Path(f"{outs[0]}-journal").exists() is not tied


@pytest.mark.asyncio
@pytest.mark.parametrize("tied", [True, False], ids=["posix", "windows"])
async def test_a_stop_whose_wait_times_out_removes_the_files_only_off_windows(
    env, monkeypatch, tied
):
    _tied(monkeypatch, tied)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    outs: list[Path] = []

    def unending(_db, out):
        outs.append(Path(out))
        _half_written(Path(out))
        return _UnendingBuild()

    _spawned(monkeypatch, unending)
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    graph = memory_graph_service.graph_for(_db(env, name))
    proc = graph._build.proc

    import subprocess

    with pytest.raises(subprocess.TimeoutExpired):
        graph.stop()

    assert proc.killed
    # On Windows the wait raises before the file is removed, as on main.
    assert outs[0].exists() is not tied
    assert Path(f"{outs[0]}-journal").exists() is not tied


@pytest.mark.asyncio
async def test_the_stop_ends_each_child_and_removes_its_output_and_journal(env, monkeypatch):
    _tied(monkeypatch, True)
    outs: dict[str, Path] = {}

    def spawn(db_path, out):
        out = Path(out)
        _half_written(out)
        outs[Path(db_path).parent.name] = out
        return _UnendingBuild() if Path(db_path) == _db(env, "member-alice") else _HeldBuild()

    _spawned(monkeypatch, spawn)
    for name in ("member-alice", "member-bob"):
        _seed(_tier(env, name), 30)
        body = await _get(env, api.api_memory_graph_overview, name)
        assert body["status"] == memory_graph_service.STATUS_BUILDING
    procs = {
        n: memory_graph_service.graph_for(_db(env, n))._build.proc
        for n in ("member-alice", "member-bob")
    }

    # Alice's child does not exit in time; Bob's is still ended.
    memory_graph_service.stop_builds()

    assert procs["member-alice"].killed and procs["member-bob"].killed
    for out in outs.values():
        assert not out.exists() and not Path(f"{out}-journal").exists()


@pytest.mark.asyncio
async def test_opening_the_graph_during_a_start_up_build_waits_for_it(env, monkeypatch):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch)
    assert memory_graph_service.start_due_build(_stores(env, name)) is True

    for _ in range(2):
        body = await _get(env, api.api_memory_graph_overview, name)
        assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, name)]


@pytest.mark.asyncio
async def test_opening_a_store_during_a_background_build_of_it_or_another_store_not_open(
    env, monkeypatch
):
    for name in ("member-alice", "member-bob"):
        _seed(_tier(env, name), 30)
    _written_at(env, "member-alice", 2)
    _written_at(env, "member-bob", 1)
    started = _spawned(monkeypatch)
    stores = _closed(env, "member-alice", "member-bob")
    assert memory_graph_service.start_due_build(stores) is True
    assert started == [_db(env, "member-alice")]

    # Alice's open waits for the background build of her store.
    body = await _get(env, api.api_memory_graph_overview, "member-alice")
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, "member-alice")]
    # Bob's open is not queued behind it: his build starts at once.
    body = await _get(env, api.api_memory_graph_overview, "member-bob")
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, "member-alice"), _db(env, "member-bob")]


@pytest.mark.asyncio
async def test_a_store_not_open_is_adopted_without_a_reconcile_and_its_first_read_reconciles(
    env, monkeypatch
):
    name = "member-alice"
    tier = _tier(env, name)
    _seed(tier, 30)
    built = await _built_copy(env, name, 1.0)
    _spawned(monkeypatch, _finished_from(built))
    widths: list[str] = []
    real_width = memory_graph_service.StoreGraph._store_width
    monkeypatch.setattr(
        memory_graph_service.StoreGraph,
        "_store_width",
        lambda self: widths.append(self.name) or real_width(self),
    )
    stores = _closed(env, name)
    graph = memory_graph_service.graph_for(_db(env, name))

    assert memory_graph_service.start_due_build(stores) is True
    # Written while the child ran, after the rows it read.
    assert tier.set_semantic("user.late", "written during the build", 0.9, "user_explicit") is None
    # The next pass adopts the file with no open store to reconcile with.
    assert memory_graph_service.start_due_build(stores) is False
    assert graph._build is None and graph.sidecar.meta() is not None
    assert "user.late" not in graph.sidecar.fingerprints()
    # The probe of a store not open never scans it for its vector width.
    assert widths == []

    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_READY
    assert "user.late" in graph.sidecar.fingerprints()


@pytest.mark.asyncio
async def test_the_pass_starts_at_most_its_cap_and_leaves_the_rest_to_their_first_open(
    env, monkeypatch
):
    monkeypatch.setattr(memory_graph_service, "BACKGROUND_BUILD_CAP", 2)
    for i, name in enumerate(("default", "member-alice", "member-bob")):
        _seed(_tier(env, name), 30)
        _written_at(env, name, 3 - i)
    started = _spawned(monkeypatch)
    stores = _stores(env, "default") + _closed(env, "member-alice", "member-bob")

    for _ in range(4):
        memory_graph_service.start_due_build(stores)
        for graph in list(memory_graph_service._GRAPHS.values()):
            if graph._build is not None:
                graph._build.proc.kill()
    assert started == [_db(env, "default"), _db(env, "member-alice")]
    body = await _get(env, api.api_memory_graph_overview, "member-bob")
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started[-1] == _db(env, "member-bob")


@pytest.mark.asyncio
async def test_a_store_over_the_size_cap_is_left_to_its_first_open(env, monkeypatch):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch)
    size = _db(env, name).stat().st_size
    monkeypatch.setattr(memory_graph_service, "BACKGROUND_BUILD_MAX_BYTES", size - 1)

    assert memory_graph_service.start_due_build(_closed(env, name)) is False
    assert started == []
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, name)]


class _ExitedBuild:
    """A build child that has exited with *rc*."""

    def __init__(self, rc: int):
        self.rc = rc

    def poll(self):
        return self.rc

    def wait(self, timeout=None):
        return self.rc


async def _built_copy(env, name, seconds) -> Path:
    """A finished layout of store *name* filed with *seconds*, and no layout in place."""
    built = _build_here(env, name, _layout_file(env, name).with_name("built-copy.sqlite"))
    db = sqlite3.connect(built)
    db.execute(
        "INSERT OR REPLACE INTO meta VALUES (?, ?)",
        (memory_graph_service.gl.BUILD_SECONDS, json.dumps(seconds)),
    )
    db.commit()
    db.close()
    return built


def _finished_from(built: Path):
    import shutil

    def finished(_db, out):
        shutil.copy(built, out)
        return _ExitedBuild(0)

    return finished


def _graph_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "memory graph" in r.getMessage()]


@pytest.mark.asyncio
async def test_an_adopted_build_logs_its_store_rows_seconds_and_bytes(env, monkeypatch):
    _tied(monkeypatch, True)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    built = await _built_copy(env, name, 1.25)
    size = built.stat().st_size
    _spawned(monkeypatch, _finished_from(built))
    # The gateway log as it runs by default: ``agent.log_level`` leaves the
    # ``kiro_crew`` gate at WARNING, and its handlers carry no level of their own.
    records: list[logging.LogRecord] = []
    gateway_log = logging.Handler()
    gateway_log.emit = records.append  # type: ignore[method-assign]
    crew, own = logging.getLogger("kiro_crew"), memory_graph_service.logger
    levels = (crew.level, own.level)
    # The line follows the adoption: a file that was not adopted is never named.
    lines_at_adoption: list[int] = []
    adopt = memory_graph_service.LayoutSidecar.adopt

    def adopting(sidecar, built_file):
        lines_at_adoption.append(sum("memory graph" in r.getMessage() for r in records))
        return adopt(sidecar, built_file)

    monkeypatch.setattr(memory_graph_service.LayoutSidecar, "adopt", adopting)
    try:
        crew.addHandler(gateway_log)
        crew.setLevel(logging.WARNING)
        own.setLevel(logging.NOTSET)
        body = await _get(env, api.api_memory_graph_overview, name)
        assert body["status"] == memory_graph_service.STATUS_BUILDING
        body = await _get(env, api.api_memory_graph_overview, name)
        assert body["status"] == memory_graph_service.STATUS_READY
    finally:
        crew.removeHandler(gateway_log)
        crew.setLevel(levels[0])
        own.setLevel(levels[1])

    written = [(r.levelno, r.getMessage()) for r in records if "memory graph" in r.getMessage()]
    assert written == [
        (
            logging.INFO,
            f"memory graph layout of store member-alice built: 30 rows in 1.25 s, {size} bytes",
        )
    ]
    lines = [line for _level, line in written]
    assert lines_at_adoption == [0]
    assert str(env.home) not in lines[0]


@pytest.mark.asyncio
async def test_on_windows_a_built_file_is_adopted_unopened_and_logs_nothing(
    env, monkeypatch, caplog
):
    _tied(monkeypatch, False)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    # Even a file that carries a build time is not read for it before adoption.
    built = await _built_copy(env, name, 1.25)
    _spawned(monkeypatch, _finished_from(built))
    opened: list[Path] = []
    real = memory_graph_service.LayoutSidecar

    def sidecar(path, *args, **kwargs):
        opened.append(Path(path))
        return real(path, *args, **kwargs)

    caplog.set_level("INFO", logger=memory_graph_service.logger.name)
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    monkeypatch.setattr(memory_graph_service, "LayoutSidecar", sidecar)
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_READY

    assert opened == []
    assert _graph_lines(caplog) == []


@pytest.mark.asyncio
async def test_the_loop_adopts_its_own_build_and_the_next_start_builds_nothing(
    env, monkeypatch, caplog
):
    _tied(monkeypatch, True)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    built = await _built_copy(env, name, 2.5)
    started = _spawned(monkeypatch, _finished_from(built))
    caplog.set_level("INFO", logger=memory_graph_service.logger.name)
    stores = _stores(env, name)

    assert memory_graph_service.start_due_build(stores) is True
    # The next pass adopts the exited build, with no graph read.
    assert memory_graph_service.start_due_build(stores) is False
    assert memory_graph_service.graph_for(_db(env, name))._build is None
    assert memory_graph_service.graph_for(_db(env, name)).sidecar.meta() is not None
    assert [line.split(":")[0] for line in _graph_lines(caplog)] == [
        "memory graph layout of store member-alice built"
    ]
    assert sorted(p.name for p in _db(env, name).parent.glob(".graph_layout*")) == []
    # A new gateway on the same store finds the layout current.
    memory_graph_service.forget_graphs()
    assert memory_graph_service.start_due_build(stores) is False
    assert len(started) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("opened", [True, False], ids=["open", "not-open"])
async def test_the_loop_logs_a_failed_build_and_does_not_start_it_again(
    env, monkeypatch, caplog, opened
):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch, lambda _db, _out: _ExitedBuild(1))
    caplog.set_level("INFO", logger=memory_graph_service.logger.name)
    stores = _stores(env, name) if opened else _closed(env, name)

    assert memory_graph_service.start_due_build(stores) is True
    assert memory_graph_service.start_due_build(stores) is False
    assert memory_graph_service.start_due_build(stores) is False
    assert len(started) == 1
    assert _graph_lines(caplog) == ["memory graph build for store member-alice exited 1"]
    assert memory_graph_service.graph_for(_db(env, name))._build is None
    assert sorted(p.name for p in _db(env, name).parent.glob("*graph_layout*")) == []


@pytest.mark.asyncio
async def test_a_pass_checks_a_store_only_when_it_acts_on_it(env, monkeypatch):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    built = await _built_copy(env, name, 1.0)
    _spawned(monkeypatch, _finished_from(built))
    checks: list[str] = []

    def admitted(store):
        checks.append(store)
        return True

    stores = _stores(env, "default", name)
    _written_at(env, "default", 2)
    _written_at(env, name, 1)
    assert memory_graph_service.start_due_build(stores, admitted=admitted) is True
    assert checks == ["default", name]
    checks.clear()
    # Adopting Alice's finished build is the only act left.
    assert memory_graph_service.start_due_build(stores, admitted=admitted) is False
    assert checks == [name]
    checks.clear()
    for _ in range(2):
        assert memory_graph_service.start_due_build(stores, admitted=admitted) is False
    assert checks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("opened", [True, False], ids=["open", "not-open"])
async def test_a_store_the_check_refuses_is_not_probed_started_or_adopted(env, monkeypatch, opened):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch, lambda _db, _out: _ExitedBuild(0))
    graph = memory_graph_service.graph_for(_db(env, name))
    probed: list[str] = []
    monkeypatch.setattr(
        memory_graph_service.StoreGraph, "_has_rows", lambda self: probed.append(self.name)
    )
    stores = _stores(env, name) if opened else _closed(env, name)

    assert memory_graph_service.start_due_build(stores, admitted=lambda _n: False) is False
    assert started == [] and probed == [] and graph.due_to_ask()
    # A build a graph read started is not adopted while the check refuses the store.
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    held = graph._build
    assert memory_graph_service.start_due_build(stores, admitted=lambda _n: False) is False
    assert graph._build is held


@pytest.mark.asyncio
async def test_the_pass_starts_nothing_for_a_store_whose_read_started_build_failed(
    env, monkeypatch, caplog
):
    name = "member-alice"
    _seed(_tier(env, name), 30)
    started = _spawned(monkeypatch, lambda _db, _out: _ExitedBuild(1))
    caplog.set_level("INFO", logger=memory_graph_service.logger.name)
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_BUILDING

    assert memory_graph_service.start_due_build(_stores(env, name)) is False
    assert len(started) == 1
    assert _graph_lines(caplog) == ["memory graph build for store member-alice exited 1"]


@pytest.mark.asyncio
async def test_a_child_that_lost_its_gateway_is_not_adopted_even_with_a_whole_file(
    env, monkeypatch
):
    from kiro_crew.memory_graph_build_child import OWNER_GONE_EXIT

    name = "member-alice"
    _seed(_tier(env, name), 30)
    outs: list[Path] = []

    def spawn(_db, out):
        # A complete, current layout where the child writes, then the exit a
        # watcher makes when the gateway's end of the pipe closes.
        outs.append(_build_here(env, name, Path(out)))
        return _ExitedBuild(OWNER_GONE_EXIT)

    _spawned(monkeypatch, spawn)
    for _ in range(2):
        body = await _get(env, api.api_memory_graph_overview, name)
        assert body["status"] == memory_graph_service.STATUS_BUILDING
    graph = memory_graph_service.graph_for(_db(env, name))
    assert graph.sidecar.meta() is None
    assert not outs[0].exists()


@pytest.mark.asyncio
async def test_each_attempt_writes_its_own_work_file_and_only_its_own_is_adopted(env, monkeypatch):
    _tied(monkeypatch, True)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    outs: list[Path] = []
    # Two distinct draws, pinned so the test does not rest on chance.
    draws = iter(["a" * 16, "b" * 16])
    monkeypatch.setattr(
        memory_graph_service, "secrets", types.SimpleNamespace(token_hex=lambda _n: next(draws))
    )
    _spawned(monkeypatch, lambda _db, out: outs.append(Path(out)) or _HeldBuild())
    db = _db(env, name)
    assert memory_graph_service.graph_for(db).refresh(_tier(env, name)) == "building"
    # An in-place restart keeps the pid and forgets the first child, which runs on.
    with memory_graph_service._GRAPHS_LOCK:
        memory_graph_service._GRAPHS.clear()
    left = outs[0]
    left.write_bytes(b"half a build")

    def successor(_db, out):
        outs.append(Path(out))
        _build_here(env, name, Path(out))
        return _ExitedBuild(0)

    _spawned(monkeypatch, successor)
    graph = memory_graph_service.graph_for(db)
    assert graph.refresh(_tier(env, name)) == "building"
    assert outs[1] != left and outs[1].parent == left.parent
    # The successor's start dropped the leftover file, whatever its name.
    assert not left.exists()
    # The leftover child writes late, to its own path: never the one adopted.
    left.write_bytes(b"not a layout")
    assert graph.refresh(_tier(env, name)) == memory_graph_service.STATUS_READY
    assert graph.sidecar.meta() is not None
    assert left.read_bytes() == b"not a layout"


@pytest.mark.asyncio
async def test_on_windows_a_read_builds_as_on_main_whatever_the_stop_signal(
    env, monkeypatch, caplog
):
    from kiro_crew import shutdown_event

    _tied(monkeypatch, False)
    name = "member-alice"
    _seed(_tier(env, name), 30)
    outs: list[Path] = []

    def plain(_db, out):
        # What the plain child leaves: a whole layout with no build time.
        outs.append(_build_here(env, name, Path(out)))
        return _ExitedBuild(0)

    _spawned(monkeypatch, plain)
    caplog.set_level("INFO", logger=memory_graph_service.logger.name)
    shutdown_event.set()
    try:
        body = await _get(env, api.api_memory_graph_overview, name)
    finally:
        shutdown_event.clear()
    assert body["status"] == memory_graph_service.STATUS_BUILDING
    # The plain child's work file, named by the pid alone.
    assert [p.name for p in outs] == [memory_graph_files.building_name(os.getpid())]
    body = await _get(env, api.api_memory_graph_overview, name)
    assert body["status"] == memory_graph_service.STATUS_READY
    assert _graph_lines(caplog) == []
