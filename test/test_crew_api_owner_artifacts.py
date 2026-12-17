"""The Owner reads of the artifact library: the list, an artifact's versions, its comments.

``GET /v1/crew/owner/artifacts``, ``GET /v1/crew/owner/artifacts/{artifact_id}/versions``
and ``GET /v1/crew/owner/artifacts/{artifact_id}/comments`` each wrap their ``/api/*``
twin's handler. These tests seed one real artifact store and one dashboard state, read
the twin and the Owner route with the same query, and hold the two bodies equal, for
artifacts of every kind. They also pin who is refused: an app credential, and a Shared
Crew teammate, whom the dashboard's own owner gate lets through, and that a refused call
reads nothing.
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
from kiro_crew.artifacts import ArtifactComment, ArtifactStore
from kiro_crew.dashboard import crew_api_owner_artifacts as owner_arts
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_scopes import OWNER, ROUTES
from kiro_crew.dashboard.handlers.artifacts import (
    api_artifact_comments,
    api_artifact_versions,
    api_artifacts_list,
)

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER_ID = "U_HOST_OWNER"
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

#: Each Owner read: its handler, its twin's handler, and the paths both answer on.
READS = {
    "list": (owner_arts.api_owner_artifacts_list, api_artifacts_list, "/artifacts"),
    "versions": (
        owner_arts.api_owner_artifact_versions,
        api_artifact_versions,
        "/artifacts/{slug}/versions",
    ),
    "comments": (
        owner_arts.api_owner_artifact_comments,
        api_artifact_comments,
        "/artifacts/{slug}/comments",
    ),
}


def _comment(cid: str, body: str, **fields: Any) -> ArtifactComment:
    return ArtifactComment(**{"id": cid, "author": "me", "body": body, "thread_id": cid, **fields})


@pytest.fixture
def library(tmp_path, monkeypatch) -> dict[str, Any]:
    """One seeded store, made the process default, and the dashboard state beside it."""
    lib = ArtifactStore(tmp_path / "artifacts")
    monkeypatch.setattr(artifacts_mod, "_default_store", lib)
    slugs = {
        kind: lib.create(name=f"A {kind} one", content=content, kind=kind, tags=[kind]).slug
        for kind, content in KINDS.items()
    }
    md = slugs["markdown"]
    lib.update(md, content="# notes v2", snapshot=True)
    lib.update(md, content="# notes v3", snapshot=True)
    lib.set_pinned(slugs["canvas"], True)
    lib.add_comment(md, _comment("c1", "Is this the title?", anchor_quote="notes"))
    lib.add_comment(md, _comment("c2", "Yes.", parent_id="c1", thread_id="c1"))
    lib.add_comment(md, _comment("c3", "Done", status="resolved"))
    lib.add_comment(md, _comment("c4", "From an app", created_by_grant="grt_1"))
    lib.add_comment(md, _comment("c5", "Gone", anchor_quote="not in the page"))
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


async def _both(state: Any, read: str, slug: str = "", query: str = "") -> tuple[Any, Any]:
    """The twin's body and the Owner route's body, read on one state with one query."""
    owner_handler, twin_handler, path = READS[read]
    tail = path.format(slug=slug) + query
    s1, legacy = await _body(
        await twin_handler(_request(state, f"/api{tail}", {"slug": slug} if slug else {}))
    )
    response = await owner_handler(
        _request(state, f"/v1/crew/owner{tail}", {"artifact_id": slug} if slug else {})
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
        legacy, served = await _both(library["state"], "versions", slug)
        assert served == legacy, kind
    _, md = await _both(library["state"], "versions", library["slugs"]["markdown"])
    assert md == {"slug": library["slugs"]["markdown"], "versions": [1, 2, 3]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "",
        "?kind=canvas",
        "?tag=webapp",
        "?q=markdown",
        "?q=notes&content=1&snippet=1",
        "?source=chat",
        "?pinned=1",
        "?pinned=0",
        "?folder=",
        "?session=",
        "?touched_by=some-chat",
        "?chat_folder=no-such-folder",
    ],
)
async def test_the_library_is_the_twins_body_for_each_filter(library, query) -> None:
    legacy, served = await _both(library["state"], "list", query=query)
    assert served == legacy
    if not query:
        assert {row["kind"] for row in served["artifacts"]} == set(KINDS)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?include_app_comments=1", "?exclude_resolved=1"])
async def test_the_comments_are_the_twins_body(library, query) -> None:
    md = library["slugs"]["markdown"]
    legacy, served = await _both(library["state"], "comments", md, query)
    assert served == legacy
    ids = {c["id"] for c in served["comments"]}
    assert ("c4" in ids) is (query == "?include_app_comments=1")
    assert ("c3" in ids) is (query != "?exclude_resolved=1")
    assert any(c.get("anchor") for c in served["comments"])


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["versions", "comments"])
async def test_an_id_no_artifact_has_is_404_not_found_in_the_contract_body(library, read) -> None:
    handler, _twin, path = READS[read]
    request = _request(
        library["state"], "/v1/crew/owner" + path.format(slug="nope"), {"artifact_id": "nope"}
    )
    status, body = await _body(await handler(request))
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


def _refused_request(tmp_path, read: str) -> web.Request:
    state = _make_state(tmp_path)
    state.owner_id = OWNER_ID
    path = "/v1/crew/owner" + READS[read][2].format(slug="x")
    return _request(state, path, {"artifact_id": "x"} if "{slug}" in READS[read][2] else {})


@pytest.mark.asyncio
@pytest.mark.parametrize("read", sorted(READS))
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_shared_crew_teammate_is_refused_and_nothing_is_read(
    tmp_path, monkeypatch, nothing_read, who, read
) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    request = _refused_request(tmp_path, read)
    _publish(request, who)
    status, body = await _body(await READS[read][0](request))
    assert (status, body["error"]["code"]) == (403, "owner_only")
    assert nothing_read == []


@pytest.mark.asyncio
@pytest.mark.parametrize("read", sorted(READS))
async def test_an_app_credential_is_refused_and_nothing_is_read(
    tmp_path, store, clock, audit, nothing_read, read
) -> None:
    tokens = kit._grant(store, clock, scope="artifacts:read artifacts:write")
    request = f1._as_app(_refused_request(tmp_path, read), store, tokens)
    status, body = await _body(await READS[read][0](request))
    assert (status, body["error"]["code"]) == (403, "owner_only")
    assert nothing_read == []


@pytest.mark.asyncio
@pytest.mark.parametrize("read", sorted(READS))
async def test_token_auth_refuses_an_app_bearer_before_the_handler(
    store, clock, audit, read
) -> None:
    tokens = kit._grant(store, clock, scope="artifacts:read artifacts:write")
    resp, _, ran = await kit._send(
        method="GET",
        path="/v1/crew/owner" + READS[read][2].format(slug="x"),
        headers=kit._bearer(tokens["access_token"]),
    )
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "owner_only")


@pytest.mark.parametrize(
    "path", [owner_arts.LIST_PATH, owner_arts.VERSIONS_PATH, owner_arts.COMMENTS_PATH]
)
def test_each_route_is_an_owner_row_with_a_label(path) -> None:
    assert ROUTES[("GET", path)].api_tier == OWNER
    assert ("GET", path) in route_access.ROUTES
