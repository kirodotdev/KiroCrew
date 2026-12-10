"""Adopting an artifact's companion chat as its surface's conductor, and keeping it.

``POST /api/surfaces`` with ``adopt`` tags the companion slot once and names it as the
conductor in the same request. While the surface names it, the chat routes that would
take the board's chat away refuse with ``surface_chat`` (:mod:`kiro_crew.surfaces.ownership`).
"""

from __future__ import annotations

import pytest
from guide_route_helpers import FakeState, run_guide_app

from kiro_crew.artifacts import ArtifactStore
from kiro_crew.crew_log.schema import KIND_SURFACE
from kiro_crew.crew_log.store import CrewLog
from kiro_crew.dashboard.handlers import surfaces as person_routes
from kiro_crew.surfaces import ownership
from kiro_crew.surfaces import store as surfaces

OWNER = {"X-Test-Auth": "owner"}

ROUTES = [
    ("POST", "/api/surfaces", person_routes.api_surface_create),
    ("DELETE", "/api/surfaces/{surface_id}", person_routes.api_surface_delete),
]


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch) -> ArtifactStore:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    artifacts = ArtifactStore(root=tmp_path / "artifacts")
    monkeypatch.setattr(person_routes, "_store", lambda: artifacts)
    surfaces.reset_for_tests()
    yield artifacts
    surfaces.reset_for_tests()


def _call(state: FakeState, method: str, path: str, body=None):
    async def go(client):
        resp = await client.request(method, path, json=body, headers=OWNER)
        return resp.status, await resp.json()

    return run_guide_app(go, state, extra_routes=ROUTES)


def _companion(state: FakeState, slug: str, key: str = "companion-1"):
    slot = state.open_slot(key)
    slot._artifact = slug
    return slot


def test_create_adopts_the_artifacts_companion_chat(store) -> None:
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    slot = _companion(state, slug)
    status, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    assert status == 201, body
    sid = body["surface"]["id"]
    assert slot._surface_tag == {"id": sid}
    assert body["surface"]["conductor"]["conversation"] == "companion-1"
    assert surfaces.surface_for_conversation("companion-1", slot._surface_tag) == sid


@pytest.mark.parametrize(
    "setup, code",
    [
        (lambda slot: setattr(slot, "_artifact", "someone-else"), "adopt_refused"),
        (lambda slot: setattr(slot, "_app", "an-app"), "adopt_refused"),
    ],
)
def test_adopt_refuses_a_chat_that_is_not_this_artifacts_own(store, setup, code) -> None:
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    setup(_companion(state, slug))
    status, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    assert body["code"] == code
    assert status in (400, 409)
    assert store.get(slug).surfaces == []


def test_adopt_is_for_a_canvas_only(store) -> None:
    state = FakeState()
    slug = store.create(name="Notes", content="# hi", kind="markdown").slug
    slot = _companion(state, slug)
    status, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    assert (status, body["code"]) == (400, "adopt_refused")
    assert slot._surface_tag is None
    assert store.get(slug).surfaces == []


def test_the_board_chat_is_refused_until_its_surface_is_deleted(store) -> None:
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    slot = _companion(state, slug)
    plain = _companion(state, slug, "other-chat")
    _, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    sid = body["surface"]["id"]

    refused = ownership.surface_chat_refusal("companion-1", slot)
    assert refused is not None and refused.status == 409
    assert ownership.surface_chat_refusal("other-chat", plain) is None
    assert ownership.slot_key_of(state, slot) == "companion-1"

    status, _ = _call(state, "DELETE", f"/api/surfaces/{sid}")
    assert status == 200
    assert ownership.surface_chat_refusal("companion-1", slot) is None


def test_a_tag_the_unit_does_not_name_back_refuses_nothing(store) -> None:
    state = FakeState()
    slot = state.open_slot("someone")
    slot._surface_tag = {"id": "srf_0123456789abcdef"}
    assert ownership.surface_chat_refusal("someone", slot) is None


def test_an_existing_surface_adopts_the_companion_chat_through_an_entry(store) -> None:
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    slot = _companion(state, slug)
    _, body = _call(state, "POST", "/api/surfaces", {"artifact": slug})
    sid = body["surface"]["id"]
    entry = {
        "type": "surface/conductor_set",
        "data": {"conversation": "companion-1", "agent": "kirocrew"},
        "adopt": True,
    }

    async def go(client):
        resp = await client.post(f"/api/surfaces/{sid}/entries", json=entry, headers=OWNER)
        again = await client.post(f"/api/surfaces/{sid}/entries", json=entry, headers=OWNER)
        return resp.status, await resp.json(), again.status

    status, body, again = run_guide_app(
        go,
        state,
        extra_routes=ROUTES
        + [("POST", "/api/surfaces/{surface_id}/entries", person_routes.api_surface_append)],
    )
    assert status == 200, body
    assert again == 200
    assert slot._surface_tag == {"id": sid}
    assert body["surface"]["conductor"]["conversation"] == "companion-1"


def test_a_chat_already_conducting_this_board_is_not_adopted_twice(store) -> None:
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    _companion(state, slug)
    status, _ = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    assert status == 201
    status, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    assert (status, body["code"]) == (409, "already_on_surface")
    assert len(store.get(slug).surfaces) == 1


def test_a_reused_slug_adopts_the_chat_its_deleted_namesake_left(store) -> None:
    # A chat outlives its artifact, and the next artifact of the same name gets the
    # same slug and takes the chat as its companion. Its old tag names a surface
    # this artifact does not list, so adopting it again tags it for the new one.
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    slot = _companion(state, slug)
    _, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    old = body["surface"]["id"]
    store.delete(slug)
    assert not CrewLog.exists(KIND_SURFACE, old)
    assert store.create(name="Board", content="{}", kind="canvas").slug == slug
    status, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    assert status == 201, body
    assert slot._surface_tag == {"id": body["surface"]["id"]}
    assert body["surface"]["id"] != old


def test_a_stale_tag_from_an_unlisted_surface_does_not_block_adopt(store) -> None:
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    slot = _companion(state, slug)
    _, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    old = body["surface"]["id"]
    store.set_surfaces(slug, [])
    status, body = _call(state, "POST", "/api/surfaces", {"artifact": slug, "adopt": "companion-1"})
    assert status == 201, body
    assert slot._surface_tag == {"id": body["surface"]["id"]}
    assert body["surface"]["id"] != old


def test_repair_drops_a_unit_older_than_its_target(store, monkeypatch) -> None:
    # A unit left by a deleted artifact must not attach itself to the newcomer that
    # reused the slug: the unit is older than the artifact it now points at.
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    _, body = _call(state, "POST", "/api/surfaces", {"artifact": slug})
    sid = body["surface"]["id"]
    store.set_surfaces(slug, [])
    surfaces.read(sid)
    monkeypatch.setattr(surfaces._cache[sid], "created_at", 0)
    monkeypatch.setattr(surfaces, "read", lambda _id: surfaces._cache[_id].record)
    counts = surfaces.repair(store)
    assert counts["removed"] == 1 and counts["relinked"] == 0
    assert not CrewLog.exists(KIND_SURFACE, sid)


def test_repair_still_relinks_a_unit_newer_than_its_target(store) -> None:
    state = FakeState()
    slug = store.create(name="Board", content="{}", kind="canvas").slug
    _, body = _call(state, "POST", "/api/surfaces", {"artifact": slug})
    sid = body["surface"]["id"]
    store.set_surfaces(slug, [])
    counts = surfaces.repair(store)
    assert counts["relinked"] == 1
    assert store.get(slug).surfaces == [sid]
