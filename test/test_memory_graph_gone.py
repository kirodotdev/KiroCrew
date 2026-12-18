"""The overview names every memory that left the layout since the page's token,
so the page drops it from every cached picture at once (``gone``)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_graph_service
from kiro_crew import memory_graph_sidecar as sidecar_mod
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

EVERYWHERE = "-1e9,-1e9,1e9,1e9"


async def _get(env, handler, **query):
    response = await handler(request(env, query={"store": "member-alice", **query}, owner=True))
    assert response.status == 200, response.text
    return json.loads(response.text)


def _tier(env):
    return env.tiers["member-alice"]


async def _ready(env, n=30):
    tier = _tier(env)
    for i in range(n):
        assert (
            tier.set_semantic(f"user.n{i}", f"note {i} about zebra", 0.9, "user_explicit") is None
        )
    for _ in range(2):
        body = await _get(env, api.api_memory_graph_overview)
        if body["status"] == memory_graph_service.STATUS_READY:
            return body
        graph = memory_graph_service.graph_for(Path(tier._db_path))
        await asyncio.to_thread(graph.wait_for_build, 50)
    raise AssertionError("the layout never became ready")


async def _page_ids(env):
    """Each memory's key -> the id the nodes route gives the page for it."""
    page = await _get(env, api.api_memory_graph_nodes, bbox=EVERYWHERE)
    return {n["record"]["id"]: n["id"] for n in page["nodes"]}


@pytest.mark.asyncio
async def test_the_overview_names_a_memory_forgotten_since_the_token_as_the_page_spells_it(env):
    first = await _ready(env)
    token = first["gone_at"]
    assert "gone" not in first, "no token asked, no list"
    ids = await _page_ids(env)
    from memory_graph_upkeep import after_upkeep

    _tier(env).delete_semantic("user.n3", "user_explicit")
    # A read starts the catch-up, which takes it out of the file before the check
    # is asked: the file's own record names it, once.
    await after_upkeep(
        lambda: api.api_memory_graph_overview(
            request(env, query={"store": "member-alice"}, owner=True)
        ),
        _tier(env)._db_path,
    )

    body = await _get(env, api.api_memory_graph_overview, gone_since=token)

    assert body["gone"] == [ids["user.n3"]]
    assert body["gone_at"] != token
    again = await _get(env, api.api_memory_graph_overview, gone_since=body["gone_at"])
    assert again["gone"] == []


def _swap(token, **part):
    built, removals, process, exempt = token.rsplit(".", 3)
    fields = {"built": built, "removals": removals, "process": process, "exempt": exempt, **part}
    return "{built}.{removals}.{process}.{exempt}".format(**fields)


@pytest.mark.parametrize(
    "spoil",
    [
        lambda t: "",
        lambda t: "not-a-token",
        lambda t: _swap(t, built="1.2"),
        lambda t: _swap(t, exempt="00000000"),
        lambda t: _swap(t, removals=str(int(t.rsplit(".", 3)[1]) + 5)),
        lambda t: _swap(t, removals="\u00b2"),
        lambda t: _swap(t, removals="9" * 5000),
    ],
    ids=[
        "empty",
        "malformed",
        "build",
        "exemptions",
        "ahead",
        "non-ascii-digit",
        "too-long",
    ],
)
@pytest.mark.asyncio
async def test_a_token_the_route_cannot_answer_gets_null(env, spoil):
    first = await _ready(env)
    body = await _get(env, api.api_memory_graph_overview, gone_since=spoil(first["gone_at"]))
    assert body["gone"] is None


@pytest.mark.parametrize("part", ["process"])
@pytest.mark.asyncio
async def test_a_token_from_another_gateway_process_is_answered(env, part):
    # A page keeps its token across a gateway restart (its stored picture): the
    # removals are the layout file's, so the new process names them, and the
    # page keeps its picture instead of reading the whole graph again. Another
    # redaction set still answers null (test_a_token_the_route_cannot_answer_gets_null).
    first = await _ready(env)
    ids = await _page_ids(env)
    from memory_graph_upkeep import after_upkeep

    _tier(env).delete_semantic("user.n5", "user_explicit")
    await after_upkeep(
        lambda: api.api_memory_graph_overview(
            request(env, query={"store": "member-alice"}, owner=True)
        ),
        _tier(env)._db_path,
    )
    old = _swap(first["gone_at"], **{part: "0badf00d"})

    body = await _get(env, api.api_memory_graph_overview, gone_since=old)

    assert body["gone"] == [ids["user.n5"]]


def test_removed_since_keeps_the_newest_removals_and_refuses_an_older_token(env, monkeypatch):
    asyncio.run(_ready(env))
    graph = memory_graph_service.graph_for(Path(_tier(env)._db_path))
    side = graph.sidecar
    monkeypatch.setattr(sidecar_mod, "REMOVED_KEEP", 3)
    built, start, ids = side.removed_since(None)
    assert ids is None and built
    keys = [r[0] for r in side._read("SELECT id FROM nodes ORDER BY id LIMIT 5")]

    side.remove(keys)

    _, now, ids = side.removed_since(start + 2)
    assert now == start + 5 and ids == keys[2:]
    assert side.removed_since(start + 1)[2] is None, "older than the kept removals"
    assert side.removed_since(now)[2] == []
    assert side.removed_since(now + 1)[2] is None
    assert side._read("SELECT COUNT(*) FROM removed")[0][0] == 3


@pytest.mark.asyncio
async def test_a_memory_forgotten_but_still_in_the_layout_file_is_named_gone(env, monkeypatch):
    from memory_graph_upkeep import settle

    from kiro_crew import memory_graph_forgotten

    await _ready(env)
    tier = _tier(env)
    await settle(tier._db_path)
    token = (await _get(env, api.api_memory_graph_overview))["gone_at"]
    ids = await _page_ids(env)
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    (cluster,) = graph.sidecar._read("SELECT cluster FROM nodes WHERE id = 'user.n3'")[0]
    # Forgotten in the store, not yet out of the file: the catch-up has not run, so
    # the file names no removal and every reply already leaves the row out.
    monkeypatch.setattr(memory_graph_forgotten, "forgotten_in", lambda _graph: {"user.n3": cluster})

    body = await _get(env, api.api_memory_graph_overview, gone_since=token)

    assert body["gone"] == [ids["user.n3"]]
    assert body["gone_at"] == token
