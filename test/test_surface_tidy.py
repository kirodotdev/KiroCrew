"""The page's measure of a diagram board: its fixes applied as the agent's, its findings told.

The route is the person's: owner-only, refused to an internal caller. A report about a
version the board has moved on from changes nothing, and a fix goes through the step
engine and the surface's access rules like any write.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from guide_route_helpers import FakeState, agent, run_guide_app

from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers import surface_agent as agent_routes
from kiro_crew.dashboard.handlers import surface_tidy as tidy_routes
from kiro_crew.dashboard.handlers import surfaces as person_routes
from kiro_crew.surfaces import canvas_tidy as T
from kiro_crew.surfaces import store as surfaces

OWNER = {"X-Test-Auth": "owner"}

ROUTES = [
    ("POST", "/api/surfaces", person_routes.api_surface_create),
    ("POST", "/api/surfaces/{surface_id}/entries", person_routes.api_surface_append),
    ("POST", "/api/surfaces/{surface_id}/tidy", tidy_routes.api_surface_tidy),
    ("POST", "/api/surface/agent/canvas", agent_routes.api_surface_agent_canvas),
    ("GET", "/api/surface/agent/canvas/summary", agent_routes.api_surface_agent_canvas_summary),
]


def _node(i: str, x: int, y: int, h: int = 64, text: str = "Box") -> dict[str, Any]:
    return {
        "id": i,
        "type": "text",
        "shape": "rect",
        "text": text,
        "x": x,
        "y": y,
        "width": 160,
        "height": h,
    }


BOARD = {
    "mode": "diagram",
    "nodes": [
        {
            "id": "f",
            "type": "group",
            "shape": "section",
            "label": "Core",
            "titleInside": True,
            "x": 0,
            "y": 0,
            "width": 208,
            "height": 232,
        },
        _node("a", 24, 40),
        _node("b", 24, 144),
        _node("far", 600, 0),
    ],
    "edges": [],
}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    import kiro_crew.artifacts as artifacts

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    store = ArtifactStore(root=tmp_path / "artifacts")
    monkeypatch.setattr(person_routes, "_store", lambda: store)
    monkeypatch.setattr(artifacts, "get_default_store", lambda: store)
    surfaces.reset_for_tests()
    agent_routes.reset_for_tests()
    T._reports.clear()
    yield store
    surfaces.reset_for_tests()
    agent_routes.reset_for_tests()
    T._reports.clear()


@pytest.fixture
def store(_isolated) -> ArtifactStore:
    return _isolated


def _call(state: FakeState, method: str, path: str, headers: dict, body=None):
    async def go(client):
        resp = await client.request(method, path, json=body, headers=headers)
        return resp.status, await resp.json()

    return run_guide_app(go, state, extra_routes=ROUTES)


def _board(state: FakeState, store: ArtifactStore, doc: dict[str, Any] = BOARD) -> tuple[str, str]:
    slug = store.create(name="Map", content=json.dumps(doc), kind="canvas").slug
    status, body = _call(state, "POST", "/api/surfaces", OWNER, {"artifact": slug})
    assert status == 201, body
    sid = body["surface"]["id"]
    state.open_slot("conductor-1")._surface_tag = {"id": sid}
    entry = {
        "type": "surface/conductor_set",
        "data": {"conversation": "conductor-1", "agent": "kirocrew-surface-conductor"},
    }
    status, body = _call(state, "POST", f"/api/surfaces/{sid}/entries", OWNER, entry)
    assert status == 200, body
    return sid, slug


def _nodes(store: ArtifactStore, slug: str) -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in json.loads(store.get(slug).content)["nodes"]}


def _report(store: ArtifactStore, slug: str, **extra: Any) -> dict[str, Any]:
    """A report as the page sends it: each fix with the finding it answers."""
    fixes = extra.get("fixes", [])
    answers = [
        (
            {"kind": "overset", "id": f["id"], "text": f"needs {f['h']} high"}
            if "h" in f
            else {"kind": "text-collision", "id": f["id"], "text": f"over {f['clear']!r}"}
        )
        for f in fixes
        if isinstance(f, dict) and isinstance(f.get("id"), str) and ("h" in f or "clear" in f)
    ]
    glitches = [*answers, *extra.pop("glitches", [])]
    return {"token": store.get(slug).content_token, "fixes": [], "glitches": glitches, **extra}


def test_a_fix_grows_the_box_its_frame_refits_and_the_box_below_is_pushed_clear(store) -> None:
    state = FakeState()
    sid, slug = _board(state, store)
    before = store.get(slug).version
    status, body = _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/tidy",
        OWNER,
        _report(store, slug, fixes=[{"id": "a", "h": 120}]),
    )
    assert status == 200, body
    assert body["version"] > before
    assert any("grew 'a' to 120 tall" in w for w in body["fixed"])
    by = _nodes(store, slug)
    assert by["a"]["height"] == 120
    # 'b' sits clear under the grown 'a', and the frame holds both.
    assert by["b"]["y"] >= by["a"]["y"] + by["a"]["height"]
    f = by["f"]
    assert f["y"] + f["height"] >= by["b"]["y"] + by["b"]["height"]


def test_the_agents_next_write_is_told_what_was_fixed_and_what_is_still_wrong(store) -> None:
    state = FakeState()
    sid, slug = _board(state, store)
    report = _report(
        store,
        slug,
        fixes=[{"id": "a", "h": 120}],
        glitches=[{"kind": "line-through", "id": "far", "text": "the line from 'a' to 'b'"}],
    )
    assert _call(state, "POST", f"/api/surfaces/{sid}/tidy", OWNER, report)[0] == 200
    caller = agent("dashboard:conductor-1")
    status, body = _call(
        state,
        "POST",
        "/api/surface/agent/canvas",
        caller,
        {"steps": [{"op": "text", "id": "far", "text": "Far"}]},
    )
    assert status == 200, body
    assert any("grew 'a'" in w for w in body["measured"]["fixed"])
    assert any("'far': the line from 'a' to 'b'" in w for w in body["measured"]["still"])
    # Told once.
    status, body = _call(
        state,
        "POST",
        "/api/surface/agent/canvas",
        caller,
        {"steps": [{"op": "text", "id": "far", "text": "Far 2"}]},
    )
    assert "measured" not in body


def test_the_summary_ends_with_the_measure(store) -> None:
    state = FakeState()
    sid, slug = _board(state, store)
    report = _report(
        store, slug, glitches=[{"kind": "overset", "id": "b", "text": "needs 96 high"}]
    )
    assert _call(state, "POST", f"/api/surfaces/{sid}/tidy", OWNER, report)[0] == 200
    status, body = _call(
        state, "GET", "/api/surface/agent/canvas/summary", agent("dashboard:conductor-1")
    )
    assert status == 200, body
    assert (
        "Measured on the person's screen" in body["summary"]
        and "'b': needs 96 high" in body["summary"]
    )


def test_a_report_on_a_version_the_board_has_left_changes_nothing(store) -> None:
    state = FakeState()
    sid, slug = _board(state, store)
    stale = _report(store, slug, fixes=[{"id": "a", "h": 120}])
    store.update(slug, content=json.dumps({**BOARD, "nodes": BOARD["nodes"][:3]}))
    content = store.get(slug).content
    status, body = _call(state, "POST", f"/api/surfaces/{sid}/tidy", OWNER, stale)
    assert (status, body["code"]) == (409, "canvas_changed")
    assert store.get(slug).content == content


def test_a_protected_shape_is_not_grown(store) -> None:
    state = FakeState()
    sid, slug = _board(state, store)
    _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/entries",
        OWNER,
        {
            "type": "access/set",
            "data": {"default": "allow", "rules": [{"anchor": {"section": "f"}, "rule": "deny"}]},
        },
    )
    report = _report(store, slug, fixes=[{"id": "a", "h": 120}, {"id": "far", "h": 96}])
    status, body = _call(state, "POST", f"/api/surfaces/{sid}/tidy", OWNER, report)
    assert status == 200, body
    by = _nodes(store, slug)
    assert by["a"]["height"] == 64 and by["far"]["height"] == 96


@pytest.mark.parametrize(
    "bad",
    [
        {"fixes": [{"id": "a", "h": 120, "x": 0}]},
        {"fixes": [{"id": "a", "h": 99999}]},
        {"fixes": [{"id": "a", "h": True}]},
        {"glitches": [{"kind": "anything", "id": "a"}]},
        {"glitches": [{"kind": "overset", "id": "a", "text": "x" * 201}]},
        {"token": ""},
    ],
)
def test_a_report_outside_its_shape_is_refused(store, bad) -> None:
    state = FakeState()
    sid, slug = _board(state, store)
    content = store.get(slug).content
    status, body = _call(
        state, "POST", f"/api/surfaces/{sid}/tidy", OWNER, {**_report(store, slug), **bad}
    )
    assert (status, body["code"]) == (400, "bad_report"), body
    assert store.get(slug).content == content


def test_only_a_diagram_board_is_tidied(store) -> None:
    state = FakeState()
    sid, slug = _board(state, store, {**BOARD, "mode": "thinking"})
    status, body = _call(state, "POST", f"/api/surfaces/{sid}/tidy", OWNER, _report(store, slug))
    assert (status, body["code"]) == (409, "not_a_diagram")


@pytest.mark.parametrize("who", ["internal", "app", ""])
def test_only_the_owner_reaches_it(store, who) -> None:
    state = FakeState()
    sid, slug = _board(state, store)
    content = store.get(slug).content
    status, _ = _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/tidy",
        {"X-Test-Auth": who},
        _report(store, slug, fixes=[{"id": "a", "h": 120}]),
    )
    assert status in (401, 403)
    assert store.get(slug).content == content


def test_an_agent_cannot_report_on_its_own_board(store) -> None:
    state = FakeState()
    sid, slug = _board(state, store)
    status, body = _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/tidy",
        agent("dashboard:conductor-1"),
        _report(store, slug),
    )
    assert (status, body["code"]) == (403, "person_only")


COLLIDING = {
    "mode": "diagram",
    "nodes": [_node("a", 0, 0, text="Alpha service"), _node("b", 120, 16, text="Beta")],
    "edges": [],
}


def test_a_collision_fix_moves_the_later_shape_clear(store) -> None:
    state = FakeState()
    sid, slug = _board(state, store, COLLIDING)
    report = _report(
        store,
        slug,
        fixes=[{"id": "b", "clear": "a"}],
        glitches=[{"kind": "text-collision", "id": "a", "text": "its words run over 'b'"}],
    )
    status, body = _call(state, "POST", f"/api/surfaces/{sid}/tidy", OWNER, report)
    assert status == 200, body
    assert any("moved 'b' clear of 'a'" in w for w in body["fixed"])
    by = _nodes(store, slug)
    assert by["b"]["x"] >= by["a"]["x"] + by["a"]["width"]


def test_a_collision_fix_never_moves_a_protected_shape(store) -> None:
    state = FakeState()
    doc = {
        "mode": "diagram",
        "nodes": [
            {
                "id": "keep",
                "type": "group",
                "shape": "section",
                "label": "Keep",
                "titleInside": True,
                "x": 100,
                "y": -24,
                "width": 208,
                "height": 128,
            },
            _node("a", 0, 0, text="Alpha service"),
            _node("b", 124, 16, text="Beta"),
        ],
        "edges": [],
    }
    sid, slug = _board(state, store, doc)
    _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/entries",
        OWNER,
        {
            "type": "access/set",
            "data": {
                "default": "allow",
                "rules": [{"anchor": {"section": "keep"}, "rule": "deny"}],
            },
        },
    )
    content = store.get(slug).content
    report = _report(store, slug, fixes=[{"id": "b", "clear": "a"}])
    status, body = _call(state, "POST", f"/api/surfaces/{sid}/tidy", OWNER, report)
    assert status == 200, body
    by = _nodes(store, slug)
    # 'b' sits in the protected frame, so it stays; 'a' may go instead, but never 'b'.
    assert (by["b"]["x"], by["b"]["y"]) == (124, 16)
    assert by["keep"]["x"] == 100
    if store.get(slug).content == content:
        assert body["fixed"] == []
