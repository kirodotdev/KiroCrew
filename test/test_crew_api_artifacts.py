"""``POST /v1/crew/artifacts``, ``GET /v1/crew/artifacts`` and ``GET .../{artifact_id}``.

Two layers, as in ``test_crew_api_bots``. Token auth is driven with the app credential a
real local authorization issued, to show which credentials reach a handler. The
handlers are then called with exactly what token auth published, on a real artifact
store in this test's own directory.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import test_crew_api_app_credential as kit
import yaml
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from jsonschema import Draft202012Validator
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import artifacts as artifacts_mod
from kiro_crew.artifact_store import records
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard import crew_api_artifacts as arts
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
BOTH = "artifacts:read artifacts:write"
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
_PATHS = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))["paths"]
#: A body only its creator should ever be sent back.
SECRET_BODY = "# the app's own notes\n\nnobody else reads this"


@pytest.fixture
def library(tmp_path: Path, monkeypatch) -> SimpleNamespace:
    """A real artifact store, the handler's audit rows, and every body it opened."""
    lib = ArtifactStore(tmp_path / "artifacts")
    seen = SimpleNamespace(store=lib, opened=[], audit=Mock(spec=["log_api_access"]))
    real_get = lib.get

    def _get(slug: str, **kw: Any) -> Any:
        seen.opened.append(slug)
        return real_get(slug, **kw)

    monkeypatch.setattr(lib, "get", _get)
    monkeypatch.setattr(artifacts_mod, "get_default_store", lambda: lib)
    monkeypatch.setattr(arts, "sel", lambda: seen.audit)
    return seen


def _request(
    method: str, path: str, body: Any = None, *, raw: bytes | None = None, length: bool = True
) -> web.Request:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={})
    data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
    headers = {"Content-Length": str(len(data))} if (length and method == "POST") else {}
    match = {}
    if path.startswith(arts.PATH + "/"):
        match = {"artifact_id": path.split("?")[0][len(arts.PATH) + 1 :]}
    request = make_mocked_request(method, path, headers=headers, app=app, match_info=match)
    # The body as aiohttp keeps one it has read.
    request._read_bytes = data
    request["app"] = ""
    request["user"] = OWNER
    return request


def _as_app(request: web.Request, store: la.LocalAuthorization, tokens: dict) -> web.Request:
    """*request* as token auth publishes a verified app credential on it."""
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    request["user"] = f"app:{credential.grant_id}"
    request["app"] = f"local-grant:{credential.grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = credential
    return request


async def _answer(response: web.Response) -> tuple[int, Any]:
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


async def _create(request: web.Request) -> tuple[int, Any]:
    return await _answer(await arts.api_artifact_create(request))


async def _list(request: web.Request) -> tuple[int, Any]:
    return await _answer(await arts.api_artifact_list(request))


async def _read(request: web.Request) -> tuple[int, Any]:
    return await _answer(await arts.api_artifact_read(request))


def _valid(body: Any, schema: str) -> None:
    Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": _COMPONENTS}
    ).validate(body)


def _new(name: str = "Notes", content: str = SECRET_BODY, **more: Any) -> dict[str, Any]:
    return {"name": name, "content": content, **more}


def _stored(library: SimpleNamespace) -> list[str]:
    return sorted(a.slug for a in library.store.list())


async def _app_creates(store, tokens, **fields: Any) -> dict[str, Any]:
    status, body = await _create(
        _as_app(_request("POST", arts.PATH, _new(**fields)), store, tokens)
    )
    assert status == 201, body
    return body


# ── token auth: which credentials reach a handler ────────────────────────────

ROUTE_CASES = [
    ("POST", arts.PATH, "artifacts:write"),
    ("GET", arts.PATH, "artifacts:read"),
    ("GET", f"{arts.PATH}/app-0123456789abcdef", "artifacts:read"),
]


def test_each_route_serves_an_app_under_its_own_row() -> None:
    for key, scope in [
        (arts.CREATE_KEY, "artifacts:write"),
        (arts.LIST_KEY, "artifacts:read"),
        (arts.READ_KEY, "artifacts:read"),
    ]:
        assert key in crew_api_auth.APP_SERVED_ROUTES
        assert ROUTES[key].scopes == frozenset({scope})
        assert ROUTES[key].entitlements == ()
        assert key in route_access.ROUTES


def test_the_spec_marks_the_three_operations_served_to_the_owner_and_apps() -> None:
    for method, path in [("post", arts.PATH), ("get", arts.PATH), ("get", arts.ITEM_PATH)]:
        op = _PATHS[path][method]
        assert op["x-crew-status"] == "available"
        assert op["x-crew-available-to"] == ["owner", "app"]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,scope", ROUTE_CASES)
async def test_token_auth_admits_an_app_that_holds_the_routes_scope(
    store, clock, audit, method, path, scope
) -> None:
    tokens = kit._grant(store, clock, scope=scope)
    resp, request, ran = await kit._send(
        method=method, path=path, headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (200, True)
    row = audit.log_api_access.call_args.kwargs
    assert (row["caller"], row["outcome"]) == (f"app:{tokens['grant_id']}", "allowed")


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,scope", ROUTE_CASES)
async def test_an_app_without_the_routes_scope_is_403_before_the_handler(
    store, clock, method, path, scope
) -> None:
    other = "artifacts:read" if scope == "artifacts:write" else "artifacts:write"
    tokens = kit._grant(store, clock, scope=f"responses:write {other}")
    resp, _, ran = await kit._send(
        method=method, path=path, headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "insufficient_scope")


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,scope", ROUTE_CASES)
async def test_no_credential_and_a_forwarded_one_are_401(store, clock, method, path, scope) -> None:
    resp, _, ran = await kit._send(method=method, path=path)
    kit._assert_401(resp, ran)
    tokens = kit._grant(store, clock, scope=BOTH)
    headers = {**kit._bearer(tokens["access_token"]), "X-Forwarded-For": "203.0.113.7"}
    resp, _, ran = await kit._send(method=method, path=path, headers=headers)
    kit._assert_401(resp, ran)


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,scope", ROUTE_CASES)
async def test_a_revoked_or_expired_grants_token_is_401_before_the_handler(
    store, clock, method, path, scope
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    assert store.revoke_grant(tokens["grant_id"], caller=OWNER) is True
    resp, _, ran = await kit._send(
        method=method, path=path, headers=kit._bearer(tokens["access_token"])
    )
    kit._assert_refused(resp, ran, "token_revoked", "The grant was revoked.")
    tokens = kit._grant(store, clock, scope=BOTH)
    clock.now += la.ACCESS_TTL_SECS + 1
    resp, _, ran = await kit._send(
        method=method, path=path, headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran, kit._error(resp)["code"]) == (401, False, "invalid_token")


@pytest.mark.asyncio
async def test_the_handler_judges_the_scope_itself(library, store, clock) -> None:
    """A credential that reached the handler without its row's scope is still refused."""
    tokens = kit._grant(store, clock, scope="artifacts:read")
    status, body = await _create(_as_app(_request("POST", arts.PATH, _new()), store, tokens))
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    tokens = kit._grant(store, clock, scope="artifacts:write")
    for request in (_request("GET", arts.PATH), _request("GET", f"{arts.PATH}/app-00")):
        status, body = await _answer(
            await (
                arts.api_artifact_list if "app-" not in request.path else arts.api_artifact_read
            )(_as_app(request, store, tokens))
        )
        assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    assert _stored(library) == []


# ── an app: what it creates, and only that ───────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_creates_an_artifact_its_grant_owns_under_a_random_id(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    body = await _app_creates(store, tokens, tags=["weekly"], description="draft")
    _valid(body, "Artifact")
    assert "content" not in body
    assert body["id"].startswith(arts.APP_ID_PREFIX) and len(body["id"]) == 20
    assert (body["name"], body["kind"], body["tags"], body["version"]) == (
        "Notes",
        "text",
        ["weekly"],
        1,
    )
    art = library.store.get_meta(body["id"])
    assert art.created_by_grant == tokens["grant_id"]
    assert library.store.get(body["id"]).content == SECRET_BODY


@pytest.mark.asyncio
async def test_an_apps_id_never_shows_a_name_the_user_already_used(library, store, clock) -> None:
    library.store.create(name="Notes", content="the user's", kind="text")
    tokens = kit._grant(store, clock, scope=BOTH)
    first = await _app_creates(store, tokens)
    second = await _app_creates(store, tokens)
    assert first["id"] != second["id"]
    for row in (first, second):
        assert "notes" not in row["id"]


@pytest.mark.asyncio
async def test_a_grant_that_keeps_the_most_artifacts_is_403_until_a_delete(
    library, store, clock, monkeypatch
) -> None:
    """Without the limit the third create is 201 and the library keeps growing."""
    monkeypatch.setattr(arts, "GRANT_ARTIFACTS_MAX", 2, raising=False)
    tokens = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, client_id="another-app", scope=BOTH)
    made = [(await _app_creates(store, tokens, name=f"n{i}"))["id"] for i in range(2)]
    before = _stored(library)
    status, body = await _create(_as_app(_request("POST", arts.PATH, _new()), store, tokens))
    assert (status, body["error"]["type"], body["error"]["code"]) == (
        403,
        "permission_error",
        "artifact_limit_reached",
    )
    assert _stored(library) == before
    row = library.audit.log_api_access.call_args.kwargs
    assert (row["outcome"], row["error"]) == ("denied", "artifact_limit_reached")
    # Another grant and the machine owner are not held by this grant's count.
    await _app_creates(store, other)
    status, _ = await _create(_request("POST", arts.PATH, _new()))
    assert status == 201
    # A delete makes room.
    library.store.delete(made[0])
    await _app_creates(store, tokens)


@pytest.mark.asyncio
async def test_the_content_is_stored_as_sent_and_its_kind_is_never_sniffed(
    library, store, clock
) -> None:
    looks_like_a_page = "<html><body><script>alert(1)</script></body></html>"
    tokens = kit._grant(store, clock, scope=BOTH)
    body = await _app_creates(store, tokens, content=looks_like_a_page)
    art = library.store.get(body["id"])
    assert (art.kind, art.content) == ("text", looks_like_a_page)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["text", "json"])
async def test_an_app_creates_each_kind_it_is_given(library, store, clock, kind) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    body = await _app_creates(store, tokens, kind=kind, content="{}")
    assert body["kind"] == kind


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", ["markdown", "svg", "html", "widget", "webapp", "dashboard", "image", "canvas"]
)
async def test_a_kind_an_app_may_not_create_is_400_and_nothing_is_stored(
    library, store, clock, kind
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    request = _as_app(_request("POST", arts.PATH, _new(kind=kind)), store, tokens)
    status, body = await _create(request)
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(library) == []
    assert not any((library.store.root).glob("*"))


@pytest.mark.asyncio
async def test_markdown_holding_a_widget_block_is_refused_to_an_app(library, store, clock) -> None:
    """The markdown renderer runs a ``<mcwidget>`` block in a frame that runs scripts."""
    widget = "# Report\n\n<mcwidget>\n<script>document.title='ran'</script>\n</mcwidget>\n"
    tokens = kit._grant(store, clock, scope=BOTH)
    request = _as_app(
        _request("POST", arts.PATH, _new(kind="markdown", content=widget)), store, tokens
    )
    status, body = await _create(request)
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(library) == []


@pytest.mark.asyncio
async def test_the_owners_kind_left_out_is_markdown(library) -> None:
    status, body = await _create(_request("POST", arts.PATH, _new()))
    assert (status, body["kind"]) == (201, "markdown")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["html", "widget", "svg"])
async def test_the_owner_creates_every_contract_kind(library, kind) -> None:
    status, body = await _create(_request("POST", arts.PATH, _new(kind=kind, content="<p>x</p>")))
    assert (status, body["kind"]) == (201, kind)
    assert library.store.get_meta(body["id"]).created_by_grant == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["webapp", "dashboard"])
async def test_a_kind_outside_the_contract_is_400_for_the_owner(library, kind) -> None:
    status, body = await _create(_request("POST", arts.PATH, _new(kind=kind)))
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(library) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"slug": "the-users-notes"},
        {"created_by_grant": "grt_someone_else"},
        {"source_path": "/etc/passwd"},
        {"folder_id": "f1"},
        {"session_key": "chat-1"},
    ],
)
async def test_a_field_that_would_choose_where_or_whose_is_400(
    library, store, clock, extra
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    status, body = await _create(
        _as_app(_request("POST", arts.PATH, {**_new(), **extra}), store, tokens)
    )
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(library) == []


@pytest.mark.asyncio
async def test_a_name_shaped_like_a_path_names_nothing_on_disk(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    body = await _app_creates(store, tokens, name="../../escape")
    assert [p.name for p in library.store.root.iterdir()] == [body["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        b"not json",
        b"[]",
        json.dumps({"content": "x"}).encode(),
        json.dumps({"name": "", "content": "x"}).encode(),
        json.dumps({"name": "n", "content": 3}).encode(),
        json.dumps({"name": "n", "content": "x", "tags": "a"}).encode(),
        json.dumps({"name": "n", "content": "x", "description": 1}).encode(),
        json.dumps({"name": "n" * 201, "content": "x"}).encode(),
        json.dumps({"name": "n", "content": "x", "tags": ["a"] * 17}).encode(),
    ],
)
async def test_a_body_the_contract_does_not_allow_is_400(library, store, clock, bad) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    status, body = await _create(_as_app(_request("POST", arts.PATH, raw=bad), store, tokens))
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(library) == []


@pytest.mark.asyncio
async def test_content_over_the_stores_limit_is_413_and_nothing_is_stored(
    library, store, clock, monkeypatch
) -> None:
    monkeypatch.setattr(arts, "_content_max", lambda: 8)
    tokens = kit._grant(store, clock, scope=BOTH)
    status, body = await _create(
        _as_app(_request("POST", arts.PATH, _new(content="é" * 5)), store, tokens)
    )
    assert (status, body["error"]["code"]) == (413, "payload_too_large")
    assert _stored(library) == []


def test_the_content_limit_is_the_artifact_stores_own() -> None:
    from kiro_crew.artifacts_disk import MAX_CONTENT_BYTES

    assert arts._content_max() == MAX_CONTENT_BYTES
    assert arts.body_max() == MAX_CONTENT_BYTES + arts.BODY_OVERHEAD


@pytest.mark.asyncio
async def test_a_body_over_the_limit_is_413_before_it_is_read(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    request = _as_app(_request("POST", arts.PATH, _new()), store, tokens)
    request._headers = request.headers.copy()
    request._headers["Content-Length"] = str(arts.body_max() + 1)

    async def _never() -> bytes:
        raise AssertionError("an oversized body must not be read")

    request.read = _never  # type: ignore[method-assign]
    status, body = await _create(request)
    assert (status, body["error"]["code"]) == (413, "payload_too_large")


@pytest.mark.asyncio
async def test_a_body_without_its_length_is_400(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    request = _as_app(_request("POST", arts.PATH, _new(), length=False), store, tokens)
    status, body = await _create(request)
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(library) == []


@pytest.mark.asyncio
async def test_an_app_lists_only_what_its_grant_created(library, store, clock) -> None:
    library.store.create(name="Mine", content="the owner's", kind="markdown")
    mine = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, client_id="another-app", scope=BOTH)
    made = {(await _app_creates(store, mine, name=f"n{i}"))["id"] for i in range(3)}
    theirs = await _app_creates(store, other)
    status, body = await _list(_as_app(_request("GET", arts.PATH), store, mine))
    assert status == 200
    _valid(body, "ArtifactList")
    assert {row["id"] for row in body["data"]} == made
    assert theirs["id"] not in json.dumps(body)
    assert all("content" not in row for row in body["data"])


@pytest.mark.asyncio
async def test_the_owner_lists_every_artifact_of_a_contract_kind(library, store, clock) -> None:
    library.store.create(name="Text", content="t", kind="text")
    library.store.create(name="Page", content="<p>x</p>", kind="html")
    library.store.create(name="App", content="{}", kind="webapp")
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    status, body = await _list(_request("GET", arts.PATH))
    assert status == 200
    assert {row["name"] for row in body["data"]} == {"Text", "Page", made["name"]}


@pytest.mark.asyncio
async def test_limit_after_and_order_page_through_the_callers_own_list(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    ids = []
    for i in range(3):
        row = await _app_creates(store, tokens, name=f"n{i}")
        ids.append(row["id"])
        meta = library.store.root / row["id"] / "meta.json"
        record = json.loads(meta.read_text())
        record["created_at"] = f"2026-01-0{i + 1}T00:00:00+00:00"
        meta.write_text(json.dumps(record))
    newest_first = list(reversed(ids))

    async def page(query: str) -> Any:
        status, body = await _list(_as_app(_request("GET", f"{arts.PATH}?{query}"), store, tokens))
        assert status == 200, body
        return body

    first = await page("limit=2")
    assert ([r["id"] for r in first["data"]], first["has_more"]) == (newest_first[:2], True)
    rest = await page(f"limit=2&after={first['last_id']}")
    assert ([r["id"] for r in rest["data"]], rest["has_more"]) == (newest_first[2:], False)
    assert [r["id"] for r in (await page("order=asc"))["data"]] == ids


@pytest.mark.asyncio
async def test_an_ascending_walk_returns_an_artifact_made_after_the_clock_steps_back(
    library, store, clock, monkeypatch
) -> None:
    """The list sorts by ``created_at`` and pages after an id, so a row stamped before
    the cursor would never be returned. A backward clock step must not do that."""
    now = ""
    monkeypatch.setattr(artifacts_mod, "_now_iso", lambda: now)
    tokens = kit._grant(store, clock, scope=BOTH)
    for i in range(4):
        now = f"2026-01-01T00:00:0{i}.000000+00:00"
        await _app_creates(store, tokens, name=f"n{i}")

    async def page(query: str) -> Any:
        status, body = await _list(_as_app(_request("GET", f"{arts.PATH}?{query}"), store, tokens))
        assert status == 200, body
        return body

    first = await page("order=asc&limit=2")
    seen = [r["id"] for r in first["data"]]
    now = "1999-01-01T00:00:00.000000+00:00"
    stepped = (await _app_creates(store, tokens, name="stepped"))["id"]
    more, after = first["has_more"], first["last_id"]
    while more:
        body = await page(f"order=asc&limit=2&after={after}")
        seen += [r["id"] for r in body["data"]]
        more, after = body["has_more"], body["last_id"]

    assert stepped in seen
    assert sorted(seen) == sorted(_stored(library))


def test_a_backward_clock_step_never_stamps_a_create_behind_an_earlier_one(
    tmp_path: Path, monkeypatch
) -> None:
    """``created_at`` orders the list a cursor walks, so a create never stamps it back.

    The mark is dropped before the step, as a restarted process holds none, so the
    newest stamp is read from the records on disk.
    """
    from kiro_crew import artifacts_writes

    lib = ArtifactStore(tmp_path / "artifacts")
    now = "2026-01-01T00:00:00.000005+00:00"
    monkeypatch.setattr(artifacts_mod, "_now_iso", lambda: now)
    lib.create(name="before", content="a")
    monkeypatch.setattr(artifacts_writes, "_created_high_water", {}, raising=False)
    now = "1999-01-01T00:00:00.000000+00:00"
    first = lib.create(name="stepped", content="b")
    second = lib.create_image(name="pic", image_bytes=b"GIF89a", mime="image/gif")

    assert first.created_at == first.updated_at == "2026-01-01T00:00:00.000006+00:00"
    assert second.created_at == "2026-01-01T00:00:00.000007+00:00"
    now = "2026-01-01T00:00:01.000000+00:00"
    assert lib.create(name="after", content="c").created_at == now
    # A tie would sort a lower slug behind a cursor on the earlier row, too.
    assert lib.create(name="again", content="d").created_at == "2026-01-01T00:00:01.000001+00:00"


def test_a_record_the_first_scan_could_not_read_is_scanned_again(
    tmp_path: Path, monkeypatch
) -> None:
    """A record held open on the first create's scan may be the newest, so that scan
    sets no mark and the next create reads the records again."""
    lib = ArtifactStore(tmp_path / "artifacts")
    now = "2026-01-01T00:00:00.000005+00:00"
    monkeypatch.setattr(artifacts_mod, "_now_iso", lambda: now)
    lib.create(name="newest", content="a")
    from kiro_crew import artifacts_writes

    monkeypatch.setattr(artifacts_writes, "_created_high_water", {}, raising=False)
    real_read = lib._read_meta_file

    def held(path: Path) -> Any:
        raise PermissionError(13, "held open", str(path))

    monkeypatch.setattr(lib, "_read_meta_file", held)
    now = "1999-01-01T00:00:00.000000+00:00"
    lib.create(name="blind", content="b")
    monkeypatch.setattr(lib, "_read_meta_file", real_read)

    assert lib.create(name="seen", content="c").created_at == "2026-01-01T00:00:00.000006+00:00"


def test_a_folder_the_scan_may_not_enter_leaves_no_mark(tmp_path: Path, monkeypatch) -> None:
    """A folder the scan may not enter may hold the newest record, so that scan sets no
    mark even when a probe of the folder reports no record in it, and the first create
    after access returns reads it.

    Simulated, not taken from a Python version: the listing a probe answers leaves the
    folder out, and reading its record raises ``PermissionError``.
    """
    lib = ArtifactStore(tmp_path / "artifacts")
    now = "2026-01-01T00:00:00.000005+00:00"
    monkeypatch.setattr(artifacts_mod, "_now_iso", lambda: now)
    hidden = lib.create(name="newest", content="a").slug
    from kiro_crew import artifacts_writes

    monkeypatch.setattr(artifacts_writes, "_created_high_water", {}, raising=False)
    real_iter, real_read = lib._iter_meta_paths, lib._read_meta_file

    def probed() -> Any:
        return (p for p in real_iter() if p.parent.name != hidden)

    def read(path: Path) -> Any:
        if path.parent.name == hidden:
            raise PermissionError(13, "Permission denied", str(path))
        return real_read(path)

    monkeypatch.setattr(lib, "_iter_meta_paths", probed)
    monkeypatch.setattr(lib, "_read_meta_file", read)
    now = "1999-01-01T00:00:00.000000+00:00"
    lib.create(name="blind", content="b")
    monkeypatch.setattr(lib, "_iter_meta_paths", real_iter)
    monkeypatch.setattr(lib, "_read_meta_file", real_read)

    assert lib.create(name="seen", content="c").created_at == "2026-01-01T00:00:00.000006+00:00"


def test_a_root_the_scan_cannot_list_still_takes_a_create(tmp_path: Path, monkeypatch) -> None:
    """A root the scan may not list costs the stamp its floor, never the save: the
    create keeps the clock and the next one scans again."""
    lib = ArtifactStore(tmp_path / "artifacts")
    now = "2026-01-01T00:00:00.000005+00:00"
    monkeypatch.setattr(artifacts_mod, "_now_iso", lambda: now)
    lib.create(name="newest", content="a")
    from kiro_crew import artifacts_writes

    monkeypatch.setattr(artifacts_writes, "_created_high_water", {}, raising=False)
    real_iterdir = Path.iterdir
    denied = {"on": True}

    def iterdir(self: Path) -> Any:
        if denied["on"] and self == lib.root:
            raise PermissionError(13, "Permission denied", str(self))
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    now = "1999-01-01T00:00:00.000000+00:00"
    assert lib.create(name="saved", content="b").created_at == now
    denied["on"] = False

    assert lib.create(name="seen", content="c").created_at == "2026-01-01T00:00:00.000006+00:00"


def test_a_record_at_the_last_instant_never_stops_a_save(tmp_path: Path, monkeypatch) -> None:
    """A stamp of ``9999-12-31T23:59:59.999999`` has no later microsecond, so a create
    behind it keeps the clock instead of failing, on the first scan and after it."""
    lib = ArtifactStore(tmp_path / "artifacts")
    now = "9999-12-31T23:59:59.999999+00:00"
    monkeypatch.setattr(artifacts_mod, "_now_iso", lambda: now)
    lib.create(name="last", content="a")
    from kiro_crew import artifacts_writes

    monkeypatch.setattr(artifacts_writes, "_created_high_water", {}, raising=False)
    now = "2026-01-01T00:00:00.000000+00:00"

    assert lib.create(name="after-restart", content="b").created_at == now
    assert lib.create(name="cached", content="c").created_at == now
    assert {a.slug for a in lib.list()} == {"last", "after-restart", "cached"}


def test_a_create_that_failed_to_write_moves_no_mark(tmp_path: Path, monkeypatch) -> None:
    """Only a written record moves the mark, so a failed create stamped by a clock set
    ahead does not push the next create's stamp past the corrected clock."""
    lib = ArtifactStore(tmp_path / "artifacts")
    now = "2026-01-01T00:00:00.000000+00:00"
    monkeypatch.setattr(artifacts_mod, "_now_iso", lambda: now)
    lib.create(name="first", content="a")

    def disk_full(*_args: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(lib, "_write_image_artifact", disk_full)
    now = "2099-01-01T00:00:00.000000+00:00"
    with pytest.raises(OSError):
        lib.create_image(name="pic", image_bytes=b"GIF89a", mime="image/gif")
    now = "2026-01-01T00:00:01.000000+00:00"

    assert lib.create(name="retry", content="b").created_at == now


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["order=up", "limit=0", "limit=101", "limit=x", "after=nope"])
async def test_a_list_query_the_contract_does_not_allow_is_400(
    library, store, clock, query
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    status, body = await _list(_as_app(_request("GET", f"{arts.PATH}?{query}"), store, tokens))
    assert (status, body["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_cursor_on_someone_elses_artifact_is_answered_as_one_that_does_not_exist(
    library, store, clock
) -> None:
    owners = library.store.create(name="Mine", content="x", kind="text")
    tokens = kit._grant(store, clock, scope=BOTH)
    answers = []
    for cursor in (owners.slug, "app-ffffffffffffffff"):
        status, body = await _list(
            _as_app(_request("GET", f"{arts.PATH}?after={cursor}"), store, tokens)
        )
        answers.append((status, body["error"]["code"], body["error"]["message"]))
    assert answers[0] == answers[1]


@pytest.mark.asyncio
async def test_an_app_reads_its_own_artifact_with_its_body(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    status, body = await _read(_as_app(_request("GET", f"{arts.PATH}/{made['id']}"), store, tokens))
    assert status == 200
    _valid(body, "Artifact")
    assert body["content"] == SECRET_BODY


@pytest.mark.asyncio
async def test_another_grants_the_owners_a_missing_and_a_malformed_id_are_the_same_404(
    library, store, clock
) -> None:
    owners = library.store.create(name="Mine", content="the owner's", kind="markdown")
    mine = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, client_id="another-app", scope=BOTH)
    theirs = await _app_creates(store, other)
    library.opened.clear()
    answers = set()
    for artifact_id in (theirs["id"], owners.slug, "app-ffffffffffffffff", "..%2Fx", "UPPER"):
        status, body = await _read(
            _as_app(_request("GET", f"{arts.PATH}/{artifact_id}"), store, mine)
        )
        answers.add((status, body["error"]["code"], body["error"]["message"]))
    assert answers == {(404, "not_found", "no such artifact")}
    # Neither body was opened: the record decided first.
    assert library.opened == []


@pytest.mark.asyncio
async def test_the_owner_reads_an_apps_artifact_and_its_own(library, store, clock) -> None:
    owners = library.store.create(name="Mine", content="the owner's", kind="markdown")
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    for artifact_id, content in ((owners.slug, "the owner's"), (made["id"], SECRET_BODY)):
        status, body = await _read(_request("GET", f"{arts.PATH}/{artifact_id}"))
        assert (status, body["content"]) == (200, content)


@pytest.mark.asyncio
async def test_the_owner_does_not_read_a_kind_outside_the_contract(library) -> None:
    app = library.store.create(name="App", content="{}", kind="webapp")
    status, body = await _read(_request("GET", f"{arts.PATH}/{app.slug}"))
    assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.asyncio
async def test_version_reads_a_kept_version_and_refuses_the_rest(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    path = f"{arts.PATH}/{made['id']}"
    status, body = await _read(_as_app(_request("GET", f"{path}?version=1"), store, tokens))
    assert (status, body["version"]) == (200, 1)
    status, body = await _read(_as_app(_request("GET", f"{path}?version=2"), store, tokens))
    assert (status, body["error"]["code"]) == (404, "not_found")
    for bad in ("0", "x", "1" * 10):
        status, body = await _read(_as_app(_request("GET", f"{path}?version={bad}"), store, tokens))
        assert (status, body["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_an_older_version_is_answered_with_its_own_number_and_body(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    library.store.update(made["id"], content="the second version", snapshot=True)
    path = f"{arts.PATH}/{made['id']}"
    status, old = await _read(_as_app(_request("GET", f"{path}?version=1"), store, tokens))
    assert (status, old["version"], old["content"]) == (200, 1, SECRET_BODY)
    status, now = await _read(_as_app(_request("GET", path), store, tokens))
    assert (status, now["version"], now["content"]) == (200, 2, "the second version")


@pytest.mark.asyncio
async def test_a_record_that_cannot_be_read_is_the_404_of_an_id_no_artifact_has(
    library, store, clock
) -> None:
    owners = library.store.create(name="Mine", content="x", kind="text")
    (library.store.root / owners.slug / "meta.json").write_text("{not json")
    tokens = kit._grant(store, clock, scope=BOTH)
    answers = set()
    for artifact_id in (owners.slug, "app-ffffffffffffffff"):
        status, body = await _read(
            _as_app(_request("GET", f"{arts.PATH}/{artifact_id}"), store, tokens)
        )
        answers.add((status, body["error"]["code"], body["error"]["message"]))
    assert answers == {(404, "not_found", "no such artifact")}


@pytest.mark.asyncio
async def test_an_artifact_outlives_its_grant_and_no_new_grant_reads_it(
    library, store, clock
) -> None:
    first = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, first)
    assert store.revoke_grant(first["grant_id"], caller=OWNER) is True
    again = kit._grant(store, clock, scope=BOTH)
    status, _ = await _read(_as_app(_request("GET", f"{arts.PATH}/{made['id']}"), store, again))
    assert status == 404
    assert made["id"] in _stored(library)


# ── who else is refused, and what is written down ────────────────────────────


def _nothing_read(monkeypatch) -> None:
    def _no_store() -> Any:
        raise AssertionError("a refused caller must not reach the artifacts")

    monkeypatch.setattr(artifacts_mod, "get_default_store", _no_store)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_person_the_owner_let_in_is_refused_and_nothing_is_read(monkeypatch, who) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _nothing_read(monkeypatch)
    for call, request in (
        (_create, _request("POST", arts.PATH, _new())),
        (_list, _request("GET", arts.PATH)),
        (_read, _request("GET", f"{arts.PATH}/x")),
    ):
        _publish(request, who)
        status, body = await call(request)
        assert (status, body["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", ["someapp", "local-grant:grt_made_up"])
async def test_a_request_that_only_names_an_app_is_refused(monkeypatch, claim) -> None:
    _nothing_read(monkeypatch)
    request = _request("POST", arts.PATH, _new())
    request["app"] = claim
    request["user"] = "app:grt_made_up"
    request["is_dashboard_user"] = False
    status, body = await _create(request)
    assert (status, body["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_each_answer_is_audited_without_the_name_content_or_tags(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens, name="Secret Name", tags=["secret-tag"])
    await _create(_as_app(_request("POST", arts.PATH, _new(kind="html")), store, tokens))
    await _read(_as_app(_request("GET", f"{arts.PATH}/app-ffffffffffffffff"), store, tokens))
    rows = [c.kwargs for c in library.audit.log_api_access.call_args_list]
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("crew_api.artifacts.create", "allowed", ""),
        ("crew_api.artifacts.create", "denied", "invalid_request"),
        ("crew_api.artifacts.resolve", "denied", "not_found"),
    ]
    assert rows[0]["resources"] == f"artifact={made['id']}"
    text = json.dumps(rows)
    for private in ("Secret Name", "secret-tag", SECRET_BODY, "nobody else"):
        assert private not in text


@pytest.mark.asyncio
async def test_a_library_that_cannot_be_read_is_503(library, store, clock, monkeypatch) -> None:
    def _broken(**_kw: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(library.store, "list", _broken)
    tokens = kit._grant(store, clock, scope=BOTH)
    status, body = await _list(_as_app(_request("GET", arts.PATH), store, tokens))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")


def test_a_record_whose_grant_is_not_text_reads_as_no_grant(tmp_path: Path) -> None:
    meta = {"slug": "a", "name": "a", "kind": "text", "created_by_grant": ["grt_x"]}
    assert records.decode_meta(meta, tmp_path / "meta.json").created_by_grant == ""
    meta["created_by_grant"] = "grt_x"
    assert records.decode_meta(meta, tmp_path / "meta.json").created_by_grant == "grt_x"


def test_the_grant_survives_a_later_write(tmp_path: Path) -> None:
    lib = ArtifactStore(tmp_path / "artifacts")
    art = lib.create(name="n", content="x", kind="text", created_by_grant="grt_1")
    lib.update(art.slug, content="y")
    assert lib.get_meta(art.slug).created_by_grant == "grt_1"
