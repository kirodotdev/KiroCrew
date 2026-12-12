"""A box select's body (``POST /api/memory/graph/select``) and the Memories
list's box hand-off (``POST /api/memory/records``): each refuses a malformed
body, a body past its cap, an undeclared store,
and a box in a list's query string, at the same owner gate as the other graph
routes. A select naming more discs than the layout has names the current build;
the hand-off refuses it."""

from __future__ import annotations

import json

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request
from test_memory_graph_layout_api import (
    EVERYWHERE,
    _around,
    _everywhere,
    _get,
    _ready,
    _records,
    _seed,
    _tier,
)

from kiro_crew import memory_record_facets
from kiro_crew.dashboard.handlers import memory_edit
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

#: Every refusal text these routes may answer with: each one these handlers (or
#: the record filter they share) already answered with before the box went by
#: disc. The page shows a refusal's text, so no route may add a sentence.
BASE_TEXTS = {
    "Invalid memory filter.",
    "kind is episode, fact or lesson",
    "mode is words or meaning",
    "Use a valid kind and a query up to 2000 characters.",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"boxes": "0,0,1,1"},
        {"boxes": []},
        {"boxes": [[0, 0, 0, 1]]},
        {"boxes": [[0.5, 0, 0, 1, 1]]},
        {"boxes": [[True, 0, 0, 1, 1]]},
        {"boxes": [[0, float("nan"), 0, 1, 1]]},
        {"boxes": [[0, 0, 0, 1, float("inf")]]},
        {"boxes": [[0, "0", 0, 1, 1]]},
        {"boxes": [[2**40, 0, 0, 1, 1]]},
        {"boxes": [[0, 0, 0, 1, 1], [0, 2, 2, 3, 3]]},
        {"boxes": [[i, 0, 0, 1, 1] for i in range(2049)]},
        {"boxes": [[0, 0, 0, 1, 1]], "kinds": ["people"]},
        {"boxes": [[0, 0, 0, 1, 1]], "mode": "loud"},
        {"boxes": [[0, 0, 0, 1, 1]], "q": 3},
        {"boxes": [[0, 0, 0, 1, 1]], "bbox": "0,0,1,1"},
        # A number too large for a double, and kinds that are not a list.
        {"boxes": [[0, 10**400, 0, 1, 1]]},
        {"boxes": [[10**400, 0, 0, 1, 1]]},
        {"boxes": [[0, 0, 0, 1, 1]], "kinds": 0},
        {"boxes": [[0, 0, 0, 1, 1]], "kinds": ""},
        {"boxes": [[0, 0, 0, 1, 1]], "kinds": False},
        {"boxes": [[0, 0, 0, 1, 1]], "kinds": "fact"},
        {"boxes": [[0, 0, 0, 1, 1]], "q": "x" * 2001},
    ],
)
async def test_a_malformed_select_body_is_refused(env, body):
    _seed(_tier(env, "member-alice"), 5)
    await _ready(env, "member-alice")
    response = await api.api_memory_graph_select(
        request(env, query={"store": "member-alice"}, body=body, owner=True)
    )
    assert response.status == 400, response.text
    reply = json.loads(response.text)
    assert reply["code"] == "invalid_graph_query"
    assert reply["error"] in BASE_TEXTS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "box",
    ["0,0,1,1", [], [[0, 0, 0, 1]], [[0, 10**400, 0, 1, 1]], [[0, 0, 0, 1, 1], [0, 2, 2, 3, 3]]],
)
async def test_a_malformed_box_in_the_list_hand_off_is_refused_with_a_text_it_had(env, box):
    _seed(_tier(env, "member-alice"), 5)
    layout = (await _ready(env, "member-alice"))["layout"]
    listed = await _records(env, "member-alice", box=box, box_layout=layout)
    assert listed.status == 400, listed.text
    assert json.loads(listed.text)["error"] in BASE_TEXTS


@pytest.mark.asyncio
async def test_repeated_kinds_reach_the_layout_file_once_each(env, monkeypatch):
    _seed(_tier(env, "member-alice"), 5)
    await _ready(env, "member-alice")
    boxes = await _everywhere(env, "member-alice")
    from kiro_crew import memory_graph_service

    graph = memory_graph_service.graph_for(_tier(env, "member-alice")._db_path)
    seen: list = []
    # The count resolves the box as every reader does (memory_edit._with_box), whose
    # read of the layout file is ids_at_revision.
    real = graph.sidecar.ids_at_revision
    monkeypatch.setattr(
        graph.sidecar,
        "ids_at_revision",
        lambda rev, b, k=None: seen.append(k) or real(rev, b, k),
    )
    response = await api.api_memory_graph_select(
        request(
            env,
            query={"store": "member-alice"},
            body={"boxes": boxes, "kinds": ["fact", "lesson"] * 2000},
            owner=True,
        )
    )
    assert response.status == 200, response.text
    assert seen and sorted(seen[-1]) == ["fact", "lesson"]


@pytest.mark.asyncio
async def test_a_select_naming_more_discs_than_the_layout_has_names_the_build(env):
    """More boxes than the layout has discs is a box drawn on another build (a
    rebuild with fewer discs): the select names the current build with no count,
    so the page takes its other-build path instead of a refusal Retry cannot clear.
    The hand-off, which names the build it was counted at, still refuses."""
    _seed(_tier(env, "member-alice"), 5)
    layout = (await _ready(env, "member-alice"))["layout"]
    boxes = await _everywhere(env, "member-alice")
    spare = max(b[0] for b in boxes) + 1
    response = await api.api_memory_graph_select(
        request(
            env,
            query={"store": "member-alice"},
            body={"boxes": [*boxes, [spare, 0, 0, 1, 1]]},
            owner=True,
        )
    )
    assert response.status == 200, response.text
    assert json.loads(response.text) == {"status": "ready", "count": 0, "layout": layout}
    # The hand-off refuses the same boxes before it lists anything.
    listed = await _records(
        env, "member-alice", box=[*boxes, [spare, 0, 0, 1, 1]], box_layout=layout
    )
    assert listed.status == 400, listed.text
    assert json.loads(listed.text)["error"] in BASE_TEXTS


@pytest.mark.asyncio
async def test_a_select_body_past_the_cap_is_refused_unread(env, monkeypatch):
    monkeypatch.setattr(api, "SELECT_BODY_BYTES", 64)
    response = await api.api_memory_graph_select(
        request(
            env, query={"store": "member-alice"}, body={"boxes": [[0, 0, 0, 1, 1]] * 8}, owner=True
        )
    )
    assert response.status == 413, response.text


@pytest.mark.asyncio
async def test_a_select_of_an_undeclared_store_is_refused(env):
    response = await api.api_memory_graph_select(
        request(
            env, query={"store": "member-nobody"}, body={"boxes": [[0, 0, 0, 1, 1]]}, owner=True
        )
    )
    assert response.status == 404, response.text
    listed = await _records(env, "member-nobody", box=[[0, 0, 0, 1, 1]], box_layout="L1")
    assert listed.status == 404, listed.text


@pytest.mark.asyncio
async def test_a_box_in_a_list_query_string_is_refused(env):
    """A box select is a list of disc boxes, which only a body carries."""
    _seed(_tier(env, "member-alice"), 5)
    layout = (await _ready(env, "member-alice"))["layout"]
    listed = await memory_edit.api_memory_records(
        request(
            env,
            query={"store": "member-alice", "box": EVERYWHERE, "box_layout": layout},
            owner=True,
        )
    )
    assert listed.status == 400, listed.text
    assert json.loads(listed.text)["error"] in BASE_TEXTS


@pytest.mark.asyncio
async def test_a_box_lists_only_the_records_inside_it(env):
    name = "member-alice"
    _seed(_tier(env, name), 40)
    await _ready(env, name)
    page = await _get(env, api.api_memory_graph_nodes, name, bbox=EVERYWHERE)
    one = page["nodes"][0]

    listed = await _records(env, name, box=_around(one), box_layout=page["layout"])
    body = json.loads(listed.text)
    assert [e["id"] for e in body["entries"]] == [one["record"]["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", [None, "", 3, ["L1"]])
async def test_box_requires_a_layout_id(env, layout):
    filters: dict = {"box": [[0, -1e9, -1e9, 1e9, 1e9]]}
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
async def test_the_list_by_post_is_for_a_boxed_query_only(env):
    """``POST /api/memory/records`` exists for a box's disc boxes; any other list
    goes by GET, as before."""
    _seed(_tier(env, "member-alice"), 5)
    await _ready(env, "member-alice")
    listed = await _records(env, "member-alice", q="zebra")
    assert listed.status == 400, listed.text
    assert json.loads(listed.text)["error"] in BASE_TEXTS


#: Each optional field of the select body, with a value of a type it never takes.
_SELECT_WRONG: list[tuple[str, object]] = [
    (field, value) for field in ("kinds", "q", "mode") for value in (None, 0, {}, True)
] + [("kinds", ["fact", None]), ("q", ["zebra"]), ("mode", ["words"])]


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value"), _SELECT_WRONG)
async def test_a_select_field_sent_null_or_as_another_type_is_refused(env, field, value):
    """Absent is the field's default; null is not absent, and is refused as any
    other value of the wrong type is, with a text the route already had."""
    body = {"boxes": [[0, 0, 0, 1, 1]], field: value}
    response = await api.api_memory_graph_select(
        request(env, query={"store": "member-alice"}, body=body, owner=True)
    )
    assert response.status == 400, response.text
    assert json.loads(response.text)["error"] in BASE_TEXTS


@pytest.mark.asyncio
async def test_an_absent_select_field_is_its_default(env):
    _seed(_tier(env, "member-alice"), 5)
    await _ready(env, "member-alice")
    boxes = await _everywhere(env, "member-alice")

    async def count(**extra):
        response = await api.api_memory_graph_select(
            request(
                env, query={"store": "member-alice"}, body={"boxes": boxes, **extra}, owner=True
            )
        )
        assert response.status == 200, response.text
        return json.loads(response.text)["count"]

    every = await count()
    assert every == 5
    assert await count(q="", mode="words", kinds=["episode", "fact", "lesson"]) == every


#: Each optional key of the list's POST body (``store`` and ``box`` aside: an
#: unnamed or mistyped store answers 404 as an undeclared one does, and the box
#: is the body's reason to exist).
_RECORDS_OPTIONAL = sorted(
    {
        "q",
        "kind",
        "limit",
        "offset",
        "sort",
        "order",
        "facets",
        "ref",
        "conf_min",
        "conf_max",
        "since",
        "until",
        "date_field",
        "mode",
        "weak",
        "box_layout",
        "box_kinds",
        "token",
        *memory_record_facets.FACET_GROUPS,
    }
)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, 0, {}, True, ["x", None]])
@pytest.mark.parametrize("field", _RECORDS_OPTIONAL)
async def test_a_list_body_field_sent_null_or_as_another_type_is_refused(env, field, value):
    """Refused as the body is read, before any store is opened."""
    extra = {"box_layout": "L1"} if field != "box_layout" else {}
    listed = await _records(env, "member-alice", box=[[0, 0, 0, 1, 1]], **extra, **{field: value})
    assert listed.status == 400, listed.text
    assert json.loads(listed.text)["error"] == "Invalid memory filter."
