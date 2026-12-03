"""An app deletes the artifacts its own token created, and nothing else.

Pinned here: ``POST /api/artifacts`` records ``created_by_app`` from the app claim of a
verified app token alone (never the body, the internal secret, a dashboard user or a
Crew API grant), only on a genuine create, and the mark survives later writes; a
damaged mark loads as no app's. ``DELETE /api/apps/{name}/artifacts/{slug}`` admits
only that app's own token while its owner's enable stands, deletes an artifact it
marked through the library's delete, and refuses another app's artifact, the person's,
an unmarked one, one with a damaged mark or an unreadable record, writing one denial
row for each and touching nothing. The delete is held to the generation the mark was
read from. The app's token reaches the route with no ``permissions.api`` entry, while
``=/api/artifacts`` still admits no delete of any artifact.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from artifacts_handlers_helpers import (  # noqa: F401 -- fixtures are requested by name
    _json_body,
    _request,
    isolated_store_fixture,
    patch_restricted_fixture,
)

from conftest import cap_project_root_walk
from kiro_crew.apps import own_artifacts_routes
from kiro_crew.apps.manifest import CORE_APP_ROUTE_SEGMENTS, app_endpoint_allowed
from kiro_crew.artifacts import ArtifactNotFoundError, ArtifactStore
from kiro_crew.dashboard import token_auth
from kiro_crew.dashboard.handlers import artifacts as art_handlers
from kiro_crew.dashboard.handlers.artifacts import (
    api_artifacts_create,
    creating_app,
    delete_artifact,
)

APP = "report-maker"
OTHER = "other-app"


class _Sel:
    """Every SEL row the code under test writes, by kind."""

    def __init__(self) -> None:
        self.api: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.api.append(kwargs)

    def log_tool_invocation(self, **kwargs: Any) -> None:
        self.tools.append(kwargs)

    def own_rows(self) -> list[dict[str, Any]]:
        return [r for r in self.api if r.get("operation") == own_artifacts_routes.OPERATION]


@pytest.fixture()
def rows(monkeypatch: pytest.MonkeyPatch) -> _Sel:
    sink = _Sel()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink


@pytest.fixture()
def linkable_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project folder whose files a promote links (``test_artifacts_handlers.py``'s)."""
    from kiro_crew import artifact_source

    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(artifact_source, "_tempdir", lambda: str(tmp_path / "tmp"))
    cap_project_root_walk(monkeypatch, tmp_path)
    proj = tmp_path / "project"
    (proj / ".git").mkdir(parents=True)
    return proj


def _claims(req: Any, **claims: Any) -> Any:
    """Give a MagicMock request the claims token auth would have written."""
    req.get = lambda key, default=None: claims.get(key, default)
    return req


# --- whose token is saving --------------------------------------------------------------


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        ({"app": APP, "auth_token": "signed-app-token"}, APP),
        # The internal secret is no app's, even with an app derived from its session.
        ({"app": APP, "auth_token": "t", "internal_auth": True}, ""),
        ({"app": APP, "internal_auth": True}, ""),
        # A claim with no verified token behind it.
        ({"app": APP}, ""),
        ({"app": APP, "auth_token": ""}, ""),
        # A dashboard user's empty claim, a Crew API grant's claim, and junk.
        ({"app": "", "auth_token": "signed-dashboard-token"}, ""),
        ({"app": "local-grant:g1", "auth_token": "t"}, ""),
        ({"app": "Not An App", "auth_token": "t"}, ""),
        ({"app": ["report-maker"], "auth_token": "t"}, ""),
        ({}, ""),
    ],
)
def test_only_a_verified_app_token_names_a_creating_app(
    claims: dict[str, Any], expected: str
) -> None:
    assert creating_app(claims) == expected  # type: ignore[arg-type]


# --- the mark at create -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_app_tokens_create_is_marked_with_its_app(
    isolated_store: ArtifactStore, patch_restricted: None
) -> None:
    req = _claims(
        _request(body={"name": "Report", "content": "<p>x</p>", "kind": "html"}),
        app=APP,
        auth_token="signed-app-token",
    )
    resp = await api_artifacts_create(req)
    assert resp.status == 201
    body = _json_body(resp)
    # The answer says so, which is how an app knows this host marks what it makes.
    assert body["created_by_app"] == APP
    assert isolated_store.get_meta(body["slug"]).created_by_app == APP
    meta = json.loads((isolated_store.root / body["slug"] / "meta.json").read_text("utf-8"))
    assert meta["created_by_app"] == APP


@pytest.mark.asyncio
async def test_the_body_cannot_choose_the_mark(
    isolated_store: ArtifactStore, patch_restricted: None
) -> None:
    payload = {"name": "Mine", "content": "x", "kind": "text", "created_by_app": APP}
    internal = _claims(_request(body=payload), internal_auth=True, app=APP)
    resp = await api_artifacts_create(internal)
    assert resp.status == 201
    body = _json_body(resp)
    assert "created_by_app" not in body
    assert isolated_store.get_meta(body["slug"]).created_by_app == ""
    # Another app's token naming this app in the body is marked as itself.
    other = _claims(_request(body=payload), app=OTHER, auth_token="signed-app-token")
    resp = await api_artifacts_create(other)
    assert _json_body(resp)["created_by_app"] == OTHER


@pytest.mark.asyncio
async def test_a_source_path_dedup_leaves_the_existing_artifact_unmarked(
    isolated_store: ArtifactStore, patch_restricted: None, linkable_project: Path
) -> None:
    src = linkable_project / "brd.md"
    src.write_text("# v1", encoding="utf-8")
    payload = {"name": "brd", "content": "# v1", "kind": "markdown", "source_path": str(src)}
    first = await api_artifacts_create(_claims(_request(body=payload), internal_auth=True))
    assert first.status == 201
    slug = _json_body(first)["slug"]
    src.write_text("# v2", encoding="utf-8")
    bumped = await api_artifacts_create(
        _claims(_request(body=payload), app=APP, auth_token="signed-app-token")
    )
    assert bumped.status == 200 and _json_body(bumped)["slug"] == slug
    # Landing on the person's artifact does not make it the app's.
    assert isolated_store.get_meta(slug).created_by_app == ""


def test_the_mark_survives_later_writes(isolated_store: ArtifactStore) -> None:
    art = isolated_store.create(name="r", content="a", kind="text", created_by_app=APP)
    isolated_store.update(art.slug, content="b", snapshot=True)
    isolated_store.set_pinned(art.slug, True)
    reread = ArtifactStore(root=isolated_store.root)
    assert reread.get_meta(art.slug).created_by_app == APP
    assert reread.get(art.slug).to_dict()["created_by_app"] == APP


@pytest.mark.parametrize("damaged", [7, None, ["report-maker"], {"app": "report-maker"}])
def test_a_damaged_mark_loads_as_no_apps(isolated_store: ArtifactStore, damaged: Any) -> None:
    art = isolated_store.create(name="r", content="a", kind="text", created_by_app=APP)
    meta_path = isolated_store.root / art.slug / "meta.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["created_by_app"] = damaged
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    loaded = isolated_store.get_meta(art.slug)
    assert loaded.created_by_app == ""
    assert "created_by_app" not in loaded.to_dict()


def test_an_unmarked_record_keeps_its_shape(isolated_store: ArtifactStore) -> None:
    art = isolated_store.create(name="r", content="a", kind="text")
    assert "created_by_app" not in art.to_dict()
    meta = json.loads((isolated_store.root / art.slug / "meta.json").read_text("utf-8"))
    assert "created_by_app" not in meta


# --- the delete route -------------------------------------------------------------------


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    kind = request.headers.get("X-Test-Caller", "")
    if kind == "app":
        request["app"] = request.headers["X-Test-App"]
        request["user"] = "app"
        request["auth_token"] = "signed-app-token"
    elif kind == "internal":
        request["internal_auth"] = True
        request["app"] = request.headers["X-Test-App"]
        request["auth_token"] = "signed-app-token"
    elif kind == "owner":
        request["app"] = ""
        request["user"] = "U_OWNER"
        request["auth_token"] = "signed-dashboard-token"
    return await handler(request)


class _State:
    def __init__(self) -> None:
        self.pushed: list[tuple[str, int, bool]] = []

    def push_artifact_update(self, slug: str, version: int, *, deleted: bool = False) -> None:
        self.pushed.append((slug, version, deleted))


@pytest.fixture()
def enabled(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    on = {APP, OTHER}
    monkeypatch.setattr(own_artifacts_routes, "host_exec_granted", lambda name: name in on)
    return on


@pytest.fixture()
def restricted(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    flag = [False]
    monkeypatch.setattr(art_handlers, "_is_restricted_session", lambda _state, _req: flag[0])
    return flag


@pytest_asyncio.fixture
async def gateway(
    isolated_store: ArtifactStore, enabled: set[str], restricted: list[bool], rows: _Sel
) -> AsyncIterator[tuple[TestClient, _State]]:
    app = web.Application(middlewares=[_identity])
    state = _State()
    app["state"] = state
    own_artifacts_routes.register_own_artifact_routes(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        yield client, state
    finally:
        await client.close()


def _as(app: str) -> dict[str, str]:
    return {"X-Test-Caller": "app", "X-Test-App": app}


@pytest.mark.asyncio
async def test_an_app_deletes_an_artifact_it_created(
    gateway: tuple[TestClient, _State], isolated_store: ArtifactStore, rows: _Sel
) -> None:
    client, state = gateway
    art = isolated_store.create(name="r", content="a", kind="text", created_by_app=APP)
    resp = await client.delete(f"/api/apps/{APP}/artifacts/{art.slug}", headers=_as(APP))
    assert resp.status == 200, await resp.text()
    assert await resp.json() == {"ok": True}
    with pytest.raises(ArtifactNotFoundError):
        isolated_store.get_meta(art.slug)
    assert state.pushed == [(art.slug, 1, True)]
    own = rows.own_rows()
    assert [(r["caller"], r["outcome"], r["error"]) for r in own] == [(f"app:{APP}", "allowed", "")]
    assert own[0]["resources"] == f"slug={art.slug}"
    # The library delete writes its own row too, as it does for every delete.
    assert [(r["tool_name"], r["outcome"]) for r in rows.tools] == [("artifact_delete", "success")]


@pytest.mark.parametrize(
    ("mark", "reason"),
    [
        (OTHER, "not_owned"),  # another app's
        ("", "not_owned"),  # the person's, or one made before the mark existed
    ],
)
@pytest.mark.asyncio
async def test_an_artifact_the_app_did_not_create_is_refused(
    gateway: tuple[TestClient, _State],
    isolated_store: ArtifactStore,
    rows: _Sel,
    mark: str,
    reason: str,
) -> None:
    client, state = gateway
    art = isolated_store.create(name="r", content="a", kind="text", created_by_app=mark)
    resp = await client.delete(f"/api/apps/{APP}/artifacts/{art.slug}", headers=_as(APP))
    assert resp.status == 404
    assert (await resp.json())["code"] == "not_found"
    assert isolated_store.get_meta(art.slug).created_by_app == mark
    assert state.pushed == [] and rows.tools == []
    assert [(r["outcome"], r["error"]) for r in rows.own_rows()] == [("denied", reason)]


@pytest.mark.asyncio
async def test_a_damaged_mark_or_record_is_refused(
    gateway: tuple[TestClient, _State], isolated_store: ArtifactStore, rows: _Sel
) -> None:
    client, _state = gateway
    damaged = isolated_store.create(name="d", content="a", kind="text", created_by_app=APP)
    meta_path = isolated_store.root / damaged.slug / "meta.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["created_by_app"] = 7
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    corrupt = isolated_store.create(name="c", content="a", kind="text", created_by_app=APP)
    corrupt_meta = isolated_store.root / corrupt.slug / "meta.json"
    corrupt_meta.write_text("{not json", encoding="utf-8")
    # Valid JSON whose fields do not decode: `int(None)` raises TypeError, not ValueError.
    mistyped = isolated_store.create(name="t", content="a", kind="text", created_by_app=APP)
    mistyped_meta = isolated_store.root / mistyped.slug / "meta.json"
    fields = json.loads(mistyped_meta.read_text("utf-8"))
    fields["version"] = None
    mistyped_meta.write_text(json.dumps(fields), encoding="utf-8")

    for slug in (damaged.slug, corrupt.slug, mistyped.slug):
        resp = await client.delete(f"/api/apps/{APP}/artifacts/{slug}", headers=_as(APP))
        assert resp.status == 404, slug
        assert (await resp.json())["code"] == "not_found", slug
        assert (isolated_store.root / slug).is_dir(), slug
    assert corrupt_meta.read_text("utf-8") == "{not json"
    assert json.loads(mistyped_meta.read_text("utf-8"))["version"] is None
    assert rows.tools == []
    assert [(r["outcome"], r["error"]) for r in rows.own_rows()] == [
        ("denied", "not_owned"),
        ("denied", "unreadable"),
        ("denied", "unreadable"),
    ]


@pytest.mark.asyncio
async def test_a_missing_or_malformed_slug_is_refused(
    gateway: tuple[TestClient, _State], rows: _Sel
) -> None:
    client, _state = gateway
    missing = await client.delete(f"/api/apps/{APP}/artifacts/no-such-thing", headers=_as(APP))
    assert missing.status == 404
    malformed = await client.delete(f"/api/apps/{APP}/artifacts/Bad_Slug", headers=_as(APP))
    assert malformed.status == 400
    assert (await malformed.json())["code"] == "invalid_slug"
    assert [(r["outcome"], r["error"], r["resources"]) for r in rows.own_rows()] == [
        ("not_found", "", "slug=no-such-thing"),
        ("denied", "invalid_slug", "slug=<invalid>"),
    ]


@pytest.mark.parametrize(
    ("headers", "caller"),
    [
        (_as(OTHER), f"app:{OTHER}"),  # another app's token, on this app's path
        ({"X-Test-Caller": "internal", "X-Test-App": APP}, "internal"),
        ({"X-Test-Caller": "owner"}, "U_OWNER"),
        ({}, "unknown"),
    ],
)
@pytest.mark.asyncio
async def test_only_the_apps_own_token_may_call(
    gateway: tuple[TestClient, _State],
    isolated_store: ArtifactStore,
    rows: _Sel,
    headers: dict[str, str],
    caller: str,
) -> None:
    client, _state = gateway
    art = isolated_store.create(name="r", content="a", kind="text", created_by_app=APP)
    resp = await client.delete(f"/api/apps/{APP}/artifacts/{art.slug}", headers=headers)
    assert resp.status == 403
    assert (await resp.json())["code"] == "forbidden"
    assert isolated_store.get_meta(art.slug).created_by_app == APP
    assert [(r["caller"], r["outcome"], r["error"]) for r in rows.own_rows()] == [
        (caller, "denied", "forbidden")
    ]


@pytest.mark.asyncio
async def test_a_disabled_app_or_a_restricted_session_is_refused(
    gateway: tuple[TestClient, _State],
    isolated_store: ArtifactStore,
    rows: _Sel,
    enabled: set[str],
    restricted: list[bool],
) -> None:
    client, _state = gateway
    art = isolated_store.create(name="r", content="a", kind="text", created_by_app=APP)
    enabled.discard(APP)
    off = await client.delete(f"/api/apps/{APP}/artifacts/{art.slug}", headers=_as(APP))
    assert off.status == 403 and (await off.json())["code"] == "not_enabled"
    enabled.add(APP)
    restricted[0] = True
    held = await client.delete(f"/api/apps/{APP}/artifacts/{art.slug}", headers=_as(APP))
    assert held.status == 403 and (await held.json())["code"] == "restricted_session"
    assert isolated_store.get_meta(art.slug).created_by_app == APP
    assert [r["error"] for r in rows.own_rows()] == ["not_enabled", "restricted_session"]


@pytest.mark.asyncio
async def test_the_delete_is_held_to_the_generation_the_mark_was_read_from(
    isolated_store: ArtifactStore, patch_restricted: None, rows: _Sel
) -> None:
    """A slug re-made between the check and the delete is a different artifact."""
    art = isolated_store.create(name="r", content="a", kind="text")
    req = _claims(_request(match={"slug": art.slug}), app=APP, auth_token="signed-app-token")
    state = _State()
    resp = await delete_artifact(req, state, art.slug, judged_created_at="2001-01-01T00:00:00Z")
    assert resp.status == 409
    assert isolated_store.get_meta(art.slug).created_at == art.created_at
    assert state.pushed == []
    assert [(r["tool_name"], r["outcome"]) for r in rows.tools] == [("artifact_delete", "denied")]


# --- reach ------------------------------------------------------------------------------


def test_the_route_needs_no_grant_and_the_create_grant_deletes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(token_auth, "_app_api_allowlist", lambda _name: ("=/api/artifacts",))
    assert token_auth.app_token_path_allowed(APP, f"/api/apps/{APP}/artifacts/r-1")
    assert not token_auth.app_token_path_allowed(OTHER, f"/api/apps/{APP}/artifacts/r-1")
    assert token_auth.app_token_path_allowed(APP, "/api/artifacts")
    assert not token_auth.app_token_path_allowed(APP, "/api/artifacts/r-1")


def test_artifacts_is_a_core_segment_of_the_apps_namespace() -> None:
    assert "artifacts" in CORE_APP_ROUTE_SEGMENTS
    assert not app_endpoint_allowed(APP, f"/api/apps/{APP}/artifacts/r-1")
