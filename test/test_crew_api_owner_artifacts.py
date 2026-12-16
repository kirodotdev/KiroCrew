"""``GET /v1/crew/owner/artifacts/{artifact_id}/versions``.

The Owner route wraps its ``/api/*`` twin's handler. These tests seed one real artifact
store and one dashboard state, read the twin and the Owner route, and hold the two
bodies equal for an artifact of every kind. They also pin who is refused: an app
credential, and a Shared Crew teammate, whom the dashboard's own owner gate lets
through, and that a refused call reads nothing.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import test_crew_api_app_credential as kit
import test_crew_api_artifacts as f1
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import artifacts as artifacts_mod
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard import crew_api_owner_artifacts as owner_arts
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_scopes import OWNER, ROUTES
from kiro_crew.dashboard.handlers.artifacts import api_artifact_versions

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER_ID = "U_HOST_OWNER"
PATH = "/v1/crew/owner/artifacts/{slug}/versions"
#: Every kind a person or an agent can save; the Public routes serve only six.
KINDS = {
    "widget": "<div>w</div>",
    "markdown": "# notes",
    "html": "<p>h</p>",
    "svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
    "json": '{"a": 1}',
    "text": "plain",
    "webapp": "An app that is not deployed yet",
    "canvas": '{"nodes": [], "edges": []}',
}


@pytest.fixture
def library(tmp_path, monkeypatch) -> dict[str, Any]:
    """One seeded store, made the process default, and the dashboard state beside it."""
    lib = ArtifactStore(tmp_path / "artifacts")
    monkeypatch.setattr(artifacts_mod, "_default_store", lib)
    slugs = {
        kind: lib.create(name=f"A {kind} one", content=content, kind=kind).slug
        for kind, content in KINDS.items()
    }
    md = slugs["markdown"]
    lib.update(md, content="# notes v2", snapshot=True)
    lib.update(md, content="# notes v3", snapshot=True)
    state = _make_state(tmp_path)
    state.owner_id = OWNER_ID
    return {"store": lib, "state": state, "slugs": slugs}


def _request(state: Any, path: str, match: dict[str, str]) -> web.Request:
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("GET", path, app=app, match_info=match)
    request["app"] = ""
    request["user"] = OWNER_ID
    return request


async def _body(response: web.StreamResponse) -> tuple[int, Any]:
    assert isinstance(response, web.Response)
    return response.status, json.loads(response.body)


async def _both(state: Any, slug: str) -> tuple[Any, Any]:
    """The twin's body and the Owner route's body, read on one state."""
    s1, legacy = await _body(
        await api_artifact_versions(
            _request(state, f"/api/artifacts/{slug}/versions", {"slug": slug})
        )
    )
    response = await owner_arts.api_owner_artifact_versions(
        _request(state, PATH.format(slug=slug), {"artifact_id": slug})
    )
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    s2, served = await _body(response)
    assert (s1, s2) == (200, 200), (legacy, served)
    return legacy, served


# ── the same body as the twin ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_versions_are_the_twins_body_for_every_kind(library) -> None:
    for kind, slug in library["slugs"].items():
        legacy, served = await _both(library["state"], slug)
        assert served == legacy, kind
    _, md = await _both(library["state"], library["slugs"]["markdown"])
    assert md == {"slug": library["slugs"]["markdown"], "versions": [1, 2, 3]}


@pytest.mark.asyncio
async def test_an_id_no_artifact_has_is_404_not_found_in_the_contract_body(library) -> None:
    request = _request(library["state"], PATH.format(slug="nope"), {"artifact_id": "nope"})
    status, body = await _body(await owner_arts.api_owner_artifact_versions(request))
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert body["error"]["request_id"].startswith("req_")


# ── who is refused ────────────────────────────────────────────────────────────


@pytest.fixture
def nothing_read(monkeypatch) -> list[str]:
    """Every store read a handler starts; a refused call must start none."""
    reads: list[str] = []

    class _Store:
        def __getattr__(self, name: str) -> Any:
            reads.append(name)
            raise AssertionError(f"a refused call read the store: {name}")

    monkeypatch.setattr(artifacts_mod, "_default_store", _Store())
    return reads


def _refused_request(tmp_path) -> web.Request:
    state = _make_state(tmp_path)
    state.owner_id = OWNER_ID
    return _request(state, PATH.format(slug="x"), {"artifact_id": "x"})


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_shared_crew_teammate_is_refused_and_nothing_is_read(
    tmp_path, monkeypatch, nothing_read, who
) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    request = _refused_request(tmp_path)
    _publish(request, who)
    status, body = await _body(await owner_arts.api_owner_artifact_versions(request))
    assert (status, body["error"]["code"]) == (403, "owner_only")
    assert nothing_read == []


@pytest.mark.asyncio
async def test_an_app_credential_is_refused_and_nothing_is_read(
    tmp_path, store, clock, audit, nothing_read
) -> None:
    tokens = kit._grant(store, clock, scope="artifacts:read artifacts:write")
    request = f1._as_app(_refused_request(tmp_path), store, tokens)
    status, body = await _body(await owner_arts.api_owner_artifact_versions(request))
    assert (status, body["error"]["code"]) == (403, "owner_only")
    assert nothing_read == []


@pytest.mark.asyncio
async def test_token_auth_refuses_an_app_bearer_before_the_handler(store, clock, audit) -> None:
    tokens = kit._grant(store, clock, scope="artifacts:read artifacts:write")
    resp, _, ran = await kit._send(
        method="GET", path=PATH.format(slug="x"), headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "owner_only")


def test_the_route_is_an_owner_row_with_a_label() -> None:
    assert ROUTES[("GET", owner_arts.VERSIONS_PATH)].api_tier == OWNER
    assert ("GET", owner_arts.VERSIONS_PATH) in route_access.ROUTES
