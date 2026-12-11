"""The memory graph's dots page: what the tab reads to paint the whole store."""

from __future__ import annotations

import json

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request
from memory_graph_upkeep import settle

from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api
from kiro_crew.testing import synthetic_credentials

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

EVERYWHERE = "-1e9,-1e9,1e9,1e9"
DOT_FIELDS = {"id", "kind", "x", "y", "cluster", "weight"}


async def _get(env, store, **query):
    response = await api.api_memory_graph_nodes(
        request(env, query={"store": store, "bbox": EVERYWHERE, **query}, owner=True)
    )
    assert response.status == 200, response.text
    return json.loads(response.text)


async def _ready(env, store):
    tier = env.tiers[store]
    for _ in range(3):
        body = json.loads(
            (
                await api.api_memory_graph_overview(
                    request(env, query={"store": store}, owner=True)
                )
            ).text
        )
        if body["status"] == memory_graph_service.STATUS_READY and "catchup" not in body:
            return
        # The build, then its adoption and catch-up, run apart from the request.
        await settle(tier._db_path)
    raise AssertionError("the layout never became ready")


@pytest.mark.asyncio
async def test_a_dots_page_carries_places_and_no_memory_text(env):
    name = "member-alice"
    tier = env.tiers[name]
    token = synthetic_credentials.github_classic()
    # The planted words sit in the KEYS: a fact's raw id is its key.
    for i in range(12):
        key = f"user.quokka_meadow_{i}"
        assert tier.set_semantic(key, f"note {i} about zebras", 0.9, "user_explicit") is None
    assert tier.set_semantic("user.secret", f"the key is {token}", 0.9, "user_explicit") is None
    await _ready(env, name)

    full = await _get(env, name)
    dots = await _get(env, name, fields="dots")
    assert dots["layout"] == full["layout"]
    assert [n["id"] for n in dots["nodes"]] == [n["id"] for n in full["nodes"]]
    for dot, node in zip(dots["nodes"], full["nodes"]):
        assert set(dot) == DOT_FIELDS
        assert (dot["kind"], dot["cluster"]) == (node["kind"], node["cluster"])
        assert abs(dot["x"] - node["x"]) <= 0.005 and abs(dot["y"] - node["y"]) <= 0.005
    page = json.dumps(dots)
    for word in ("quokka", "meadow", "zebras", "secret", "user.", token[4:30]):
        assert word not in page


@pytest.mark.asyncio
async def test_every_graph_route_names_a_memory_by_one_opaque_id(env):
    """Search, the full page's links and the dots page agree on an id that holds no key."""
    name = "member-alice"
    tier = env.tiers[name]
    for i in range(6):
        key = f"user.wombat_lantern_{i}"
        assert tier.set_semantic(key, f"note {i} about wombats", 0.9, "user_explicit") is None
    await _ready(env, name)
    dots = {n["id"] for n in (await _get(env, name, fields="dots"))["nodes"]}
    full = (await _get(env, name))["nodes"]
    assert {n["id"] for n in full} == dots
    # The full page keeps the list's identity of the row, so a tap still opens it.
    assert {n["record"]["id"] for n in full} == {f"user.wombat_lantern_{i}" for i in range(6)}
    linked = {o for n in full for o, _sim in n["links"]}
    assert linked <= dots
    search = json.loads(
        (
            await api.api_memory_graph_search(
                request(env, query={"store": name, "q": "wombats"}, owner=True)
            )
        ).text
    )
    assert search["matches"] and {m["id"] for m in search["matches"]} <= dots
    for i in dots | linked:
        assert "wombat" not in i and "lantern" not in i and "user" not in i


@pytest.mark.asyncio
async def test_a_dots_page_follows_the_cursor_like_the_full_page(env):
    name = "member-alice"
    tier = env.tiers[name]
    for i in range(7):
        assert tier.set_semantic(f"user.n{i}", f"note {i}", 0.9, "user_explicit") is None
    await _ready(env, name)
    seen: list[str] = []
    cursor = None
    while True:
        page = await _get(
            env, name, fields="dots", limit="3", **({"cursor": cursor} if cursor else {})
        )
        seen += [n["id"] for n in page["nodes"]]
        cursor = page["cursor"]
        if not cursor:
            break
    assert sorted(seen) == sorted(n["id"] for n in (await _get(env, name))["nodes"])
