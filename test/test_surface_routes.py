"""The person's and the agent's surface routes, driven in-process.

The person's routes are owner-only and refuse an internal-secret caller. The agent's
routes act on the surface the calling conversation works on, which the surface unit
must confirm; the caller never names it. The auth layer is the guide tests' stand-in
middleware (``guide_route_helpers``), so each refusal here is the surface handler's.
"""

from __future__ import annotations

import pytest
from guide_route_helpers import FakeState, agent, run_guide_app

from kiro_crew.artifacts import ArtifactStore
from kiro_crew.crew_log.schema import KIND_SURFACE
from kiro_crew.crew_log.store import CrewLog
from kiro_crew.dashboard.handlers import surface_agent as agent_routes
from kiro_crew.dashboard.handlers import surfaces as person_routes
from kiro_crew.surfaces import store as surfaces

OWNER = {"X-Test-Auth": "owner"}
INTRO = {"section": "intro"}

ROUTES = [
    ("POST", "/api/surfaces", person_routes.api_surface_create),
    ("GET", "/api/surfaces/{surface_id}", person_routes.api_surface_get),
    ("POST", "/api/surfaces/{surface_id}/entries", person_routes.api_surface_append),
    ("DELETE", "/api/surfaces/{surface_id}", person_routes.api_surface_delete),
    ("GET", "/api/artifacts/{slug}/surfaces", person_routes.api_artifact_surfaces),
    ("GET", "/api/surface/agent/state", agent_routes.api_surface_agent_state),
    ("POST", "/api/surface/agent/status", agent_routes.api_surface_agent_status),
    ("POST", "/api/surface/agent/status/clear", agent_routes.api_surface_agent_status_clear),
    ("POST", "/api/surface/agent/canvas", agent_routes.api_surface_agent_canvas),
    ("GET", "/api/surface/agent/canvas/summary", agent_routes.api_surface_agent_canvas_summary),
]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    store = ArtifactStore(root=tmp_path / "artifacts")
    monkeypatch.setattr(person_routes, "_store", lambda: store)
    surfaces.reset_for_tests()
    agent_routes.reset_for_tests()
    yield store
    surfaces.reset_for_tests()
    agent_routes.reset_for_tests()


@pytest.fixture
def store(_isolated) -> ArtifactStore:
    return _isolated


def _run(state: FakeState, go):
    return run_guide_app(go, state, extra_routes=ROUTES)


def _call(state: FakeState, method: str, path: str, headers: dict, body=None):
    async def go(client):
        resp = await client.request(method, path, json=body, headers=headers)
        return resp.status, await resp.json()

    return _run(state, go)


def _surface_with_conductor(state: FakeState, store: ArtifactStore) -> str:
    slug = store.create(name="Roadmap", content="{}", kind="canvas").slug
    status, body = _call(state, "POST", "/api/surfaces", OWNER, {"artifact": slug, "name": "Q1"})
    assert status == 201, body
    sid = body["surface"]["id"]
    state.open_slot("conductor-1")._surface_tag = {"id": sid}
    entry = {
        "type": "surface/conductor_set",
        "data": {"conversation": "conductor-1", "agent": "kirocrew-surface-conductor"},
    }
    status, body = _call(state, "POST", f"/api/surfaces/{sid}/entries", OWNER, entry)
    assert status == 200, body
    return sid


def test_the_person_creates_reads_and_deletes_a_surface(store) -> None:
    state = FakeState()
    slug = store.create(name="Roadmap", content="{}", kind="canvas").slug
    status, body = _call(state, "POST", "/api/surfaces", OWNER, {"artifact": slug})
    assert status == 201
    sid = body["surface"]["id"]
    assert store.get(slug).surfaces == [sid]
    status, body = _call(state, "GET", f"/api/surfaces/{sid}", OWNER)
    assert (status, body["surface"]["target"]) == (200, {"adapter": "canvas", "artifact": slug})
    status, body = _call(state, "GET", f"/api/artifacts/{slug}/surfaces", OWNER)
    assert [s["id"] for s in body["surfaces"]] == [sid]
    status, _ = _call(state, "DELETE", f"/api/surfaces/{sid}", OWNER)
    assert status == 200
    assert store.get(slug).surfaces == []
    assert not CrewLog.exists(KIND_SURFACE, sid)


@pytest.mark.parametrize("who", ["internal", "app", ""])
def test_only_the_owner_reaches_the_person_routes(store, who) -> None:
    state = FakeState()
    slug = store.create(name="Roadmap", content="{}", kind="canvas").slug
    status, body = _call(state, "POST", "/api/surfaces", {"X-Test-Auth": who}, {"artifact": slug})
    assert status in (401, 403), body
    assert store.get(slug).surfaces == []


def test_an_internal_caller_cannot_write_the_persons_entries(store) -> None:
    state = FakeState()
    sid = _surface_with_conductor(state, store)
    status, body = _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/entries",
        agent("dashboard:conductor-1"),
        {"type": "access/set", "data": {"default": "allow"}},
    )
    assert (status, body["code"]) == (403, "person_only")


def test_the_person_cannot_write_agent_status(store) -> None:
    state = FakeState()
    sid = _surface_with_conductor(state, store)
    status, body = _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/entries",
        OWNER,
        {"type": "status/set", "data": {"anchor": INTRO, "state": "running"}},
    )
    assert (status, body["code"]) == (400, "type_not_allowed")


@pytest.mark.parametrize(
    ("tag", "conversation"),
    [
        ("untagged", "loose-1"),
        ("other-surface", "loose-1"),
        ("this-surface", "no-such-slot"),
    ],
)
def test_a_conductor_needs_a_conversation_tagged_for_it(store, tag, conversation) -> None:
    state = FakeState()
    sid = _surface_with_conductor(state, store)
    slot = state.open_slot("loose-1")
    slot._surface_tag = {
        "untagged": None,
        "other-surface": {"id": "srf_0000000000000000"},
        "this-surface": {"id": sid},
    }[tag]
    status, body = _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/entries",
        OWNER,
        {
            "type": "surface/conductor_set",
            "data": {"conversation": conversation, "agent": "kirocrew"},
        },
    )
    assert (status, body["code"]) == (409, "conversation_not_tagged")


def test_a_thread_entry_is_refused(store) -> None:
    state = FakeState()
    sid = _surface_with_conductor(state, store)
    status, body = _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/entries",
        OWNER,
        {
            "type": "thread/opened",
            "data": {"thread": "t1", "anchor": INTRO, "conversation": "conductor-1"},
        },
    )
    assert (status, body["code"]) == (400, "type_not_allowed")


def test_the_conductor_writes_status_into_its_own_surface(store) -> None:
    state = FakeState()
    sid = _surface_with_conductor(state, store)
    status, body = _call(
        state,
        "POST",
        "/api/surface/agent/status",
        agent("dashboard:conductor-1"),
        {"anchor": INTRO, "state": "running", "label": "Reading", "conversation": "forged"},
    )
    assert status == 200, body
    assert body["role"] == "conductor"
    assert body["surface"]["status"] == [
        {"anchor": INTRO, "state": "running", "label": "Reading", "conversation": "conductor-1"}
    ]
    entries = list(CrewLog.open(KIND_SURFACE, sid).iter_from(1))
    assert (entries[-1].type, entries[-1].src) == ("status/set", "gateway")


def test_the_conductor_reads_and_clears_status(store) -> None:
    state = FakeState()
    _surface_with_conductor(state, store)
    caller = agent("dashboard:conductor-1")
    _call(state, "POST", "/api/surface/agent/status", caller, {"anchor": INTRO, "state": "done"})
    status, body = _call(
        state, "POST", "/api/surface/agent/status/clear", caller, {"anchor": INTRO}
    )
    assert (status, body["surface"]["status"]) == (200, [])
    status, body = _call(state, "GET", "/api/surface/agent/state", caller)
    assert (status, body["role"], body["surface"]["name"]) == (200, "conductor", "Q1")


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        (agent("dashboard:loose-1"), "not_on_surface"),
        (agent("dashboard:forged-1"), "not_on_surface"),
        (agent("dashboard:nobody"), "no_live_slot"),
        (agent("subagent:abc"), "subagent_caller"),
        (agent("dashboard:conductor-1", auth="internal-unattested"), "unattested_caller"),
        (agent("dashboard:conductor-1", auth="internal-app"), "app_caller"),
        (OWNER, "internal_secret_required"),
    ],
)
def test_a_caller_not_working_on_the_surface_writes_nothing(store, headers, code) -> None:
    state = FakeState()
    sid = _surface_with_conductor(state, store)
    state.open_slot("loose-1")
    # A tag the unit does not confirm: this slot is not the surface's conductor.
    state.open_slot("forged-1")._surface_tag = {"id": sid}
    before = CrewLog.open(KIND_SURFACE, sid).last_seq
    status, body = _call(
        state, "POST", "/api/surface/agent/status", headers, {"anchor": INTRO, "state": "running"}
    )
    assert body["code"] == code, (status, body)
    assert CrewLog.open(KIND_SURFACE, sid).last_seq == before


def test_a_conversation_is_held_to_its_append_quota(store, monkeypatch) -> None:
    monkeypatch.setattr(agent_routes, "APPENDS_PER_MINUTE", 2)
    state = FakeState()
    _surface_with_conductor(state, store)
    caller = agent("dashboard:conductor-1")
    codes = []
    for _ in range(3):
        status, body = _call(
            state,
            "POST",
            "/api/surface/agent/status",
            caller,
            {"anchor": INTRO, "state": "running"},
        )
        codes.append(body.get("code", status))
    assert codes == [200, 200, "quota_exceeded"]


def _canvas_surface(state: FakeState, store: ArtifactStore, monkeypatch, content: str = "{}"):
    import kiro_crew.artifacts as artifacts

    monkeypatch.setattr(artifacts, "get_default_store", lambda: store)
    sid = _surface_with_conductor(state, store)
    slug = surfaces.read(sid).target["artifact"]
    if content != "{}":
        store.update(slug, content=content)
    return sid, slug


def test_the_conductor_edits_its_canvas_by_steps(store, monkeypatch) -> None:
    import json

    state = FakeState()
    _sid, slug = _canvas_surface(state, store, monkeypatch)
    before = store.get(slug).version
    status, body = _call(
        state,
        "POST",
        "/api/surface/agent/canvas",
        agent("dashboard:conductor-1"),
        {
            "steps": [
                {"op": "add", "id": "todo", "kind": "section", "x": 0, "y": 0, "text": "To do"},
                {"op": "add", "id": "c1", "kind": "sticky", "x": 24, "y": 48, "text": "Card"},
            ]
        },
    )
    assert status == 200, body
    assert (body["created"], body["slug"]) == (["todo", "c1"], slug)
    saved = store.get(slug)
    assert saved.version > before
    assert [n["id"] for n in json.loads(saved.content)["nodes"]] == ["todo", "c1"]


def test_a_bad_step_or_a_protected_section_writes_nothing(store, monkeypatch) -> None:
    state = FakeState()
    sid, slug = _canvas_surface(
        state,
        store,
        monkeypatch,
        content='{"nodes": [{"id": "intro", "type": "group", "shape": "section", "x": 0, "y": 0, '
        '"width": 300, "height": 300, "label": "Intro"}], "edges": []}',
    )
    _call(
        state,
        "POST",
        f"/api/surfaces/{sid}/entries",
        OWNER,
        {
            "type": "access/set",
            "data": {"default": "allow", "rules": [{"anchor": INTRO, "rule": "deny"}]},
        },
    )
    content = store.get(slug).content
    caller = agent("dashboard:conductor-1")
    for steps in (
        [{"op": "add", "kind": "sticky", "x": 40, "y": 40}],
        [
            {"op": "add", "kind": "sticky", "x": 900, "y": 0},
            {"op": "move", "id": "missing", "x": 0},
        ],
    ):
        status, body = _call(state, "POST", "/api/surface/agent/canvas", caller, {"steps": steps})
        assert (status, body["code"]) == (400, "bad_step"), body
    assert store.get(slug).content == content


def test_a_caller_not_on_the_surface_cannot_edit_its_canvas(store, monkeypatch) -> None:
    state = FakeState()
    _sid, slug = _canvas_surface(state, store, monkeypatch)
    state.open_slot("loose-1")
    content = store.get(slug).content
    status, body = _call(
        state,
        "POST",
        "/api/surface/agent/canvas",
        agent("dashboard:loose-1"),
        {"steps": [{"op": "add", "kind": "sticky", "x": 0, "y": 0}]},
    )
    assert body["code"] == "not_on_surface", (status, body)
    assert store.get(slug).content == content


def test_the_conductor_reads_its_canvas_as_a_summary(store, monkeypatch) -> None:
    state = FakeState()
    _sid, slug = _canvas_surface(state, store, monkeypatch)
    caller = agent("dashboard:conductor-1")
    status, body = _call(
        state,
        "POST",
        "/api/surface/agent/canvas",
        caller,
        {"steps": [{"op": "container", "id": "todo", "title": "To do", "children": ["Card"]}]},
    )
    assert status == 200, body
    status, body = _call(state, "GET", "/api/surface/agent/canvas/summary", caller)
    assert status == 200, body
    assert 'group todo "To do"' in body["summary"] and "fits layout" in body["summary"]
    status, body = _call(state, "GET", "/api/surface/agent/canvas/summary?ids=todo-1", caller)
    assert [s["id"] for s in body["shapes"]] == ["todo-1"]
    state.open_slot("loose-1")
    status, body = _call(
        state, "GET", "/api/surface/agent/canvas/summary", agent("dashboard:loose-1")
    )
    assert body["code"] == "not_on_surface"


def test_the_conductor_can_show_status_on_one_box(store) -> None:
    state = FakeState()
    sid = _surface_with_conductor(state, store)
    caller = agent("dashboard:conductor-1")
    for label in ("reading providers.mjs", "writing the client"):
        status, body = _call(
            state,
            "POST",
            "/api/surface/agent/status",
            caller,
            {"anchor": {"shape": "kp"}, "state": "running", "label": label},
        )
        assert status == 200, body
    shown = surfaces.read(sid).to_dict()["status"]
    # One status on the box, the newest label.
    assert [(s["anchor"], s["label"]) for s in shown] == [({"shape": "kp"}, "writing the client")]
