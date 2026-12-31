"""``GET`` and ``POST /v1/crew/artifacts/{artifact_id}/comments``.

The same two layers and the same real artifact store as ``test_crew_api_artifacts``:
token auth driven with a real local authorization's credential, then the handlers
called with what token auth published.
"""

from __future__ import annotations

import itertools
import json
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_app_credential as kit
import test_crew_api_artifacts as f1
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.artifact_store.model import ArtifactComment
from kiro_crew.dashboard import crew_api_artifact_comments as comments
from kiro_crew.dashboard import crew_api_artifacts as arts
from kiro_crew.dashboard import crew_api_auth, route_access
from kiro_crew.dashboard.crew_api_scopes import ROUTES
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

audit, clock, store, library = kit.audit, kit.clock, kit.store, f1.library
OWNER, BOTH = f1.OWNER, f1.BOTH
_as_app, _answer, _valid = f1._as_app, f1._answer, f1._valid
MISSING = "app-ffffffffffffffff"


def _path(artifact_id: str, query: str = "") -> str:
    return f"{arts.PATH}/{artifact_id}/comments" + (f"?{query}" if query else "")


def _request(method: str, path: str, body: Any = None, *, raw: bytes | None = None) -> web.Request:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={})
    data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
    headers = {"Content-Length": str(len(data))} if method == "POST" else {}
    rest = path.split("?")[0][len(arts.PATH) + 1 :]
    match = {"artifact_id": rest.removesuffix("/comments")}
    request = make_mocked_request(method, path, headers=headers, app=app, match_info=match)
    request._read_bytes = data
    request["app"] = ""
    request["user"] = OWNER
    return request


async def _get(request: web.Request) -> tuple[int, Any]:
    return await _answer(await comments.api_artifact_comments_list(request))


async def _post(request: web.Request) -> tuple[int, Any]:
    return await _answer(await comments.api_artifact_comments_create(request))


def _app_get(artifact_id: str, store, tokens, query: str = "") -> web.Request:
    return _as_app(_request("GET", _path(artifact_id, query)), store, tokens)


def _app_post(artifact_id: str, store, tokens, body: Any) -> web.Request:
    return _as_app(_request("POST", _path(artifact_id), body), store, tokens)


async def _made_by(store, tokens, **fields: Any) -> str:
    return str((await f1._app_creates(store, tokens, **fields))["id"])


def _stored(library, slug: str) -> list[ArtifactComment]:
    return library.store.list_comments(slug)


def _note(library, slug: str, cid: str, **fields: Any) -> None:
    library.store.add_comment(slug, ArtifactComment(id=cid, thread_id=cid, **fields))


# ── token auth: which credentials reach a handler ────────────────────────────

ROUTE_CASES = [
    ("GET", _path("app-0123456789abcdef"), "artifacts:read"),
    ("POST", _path("app-0123456789abcdef"), "artifacts:write"),
]


def test_each_route_serves_an_app_under_its_own_row() -> None:
    for key, scope in [
        (comments.LIST_KEY, "artifacts:read"),
        (comments.CREATE_KEY, "artifacts:write"),
    ]:
        assert key in crew_api_auth.APP_SERVED_ROUTES
        assert ROUTES[key].scopes == frozenset({scope})
        assert key in route_access.ROUTES


def test_the_spec_marks_both_operations_served_to_the_owner_and_apps() -> None:
    for method in ("get", "post"):
        op = f1._PATHS[comments.PATH][method]
        assert op["x-crew-status"] == "available"
        assert op["x-crew-available-to"] == ["owner", "app"]


def test_the_text_limit_is_the_contracts() -> None:
    schema = f1._COMPONENTS["schemas"]["CreateCommentRequest"]
    assert schema["properties"]["text"]["maxLength"] == comments.TEXT_MAX
    assert set(schema["properties"]) == comments.CREATE_FIELDS


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,scope", ROUTE_CASES)
async def test_token_auth_admits_an_app_that_holds_the_routes_scope(
    store, clock, audit, method, path, scope
) -> None:
    tokens = kit._grant(store, clock, scope=scope)
    resp, _, ran = await kit._send(
        method=method, path=path, headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (200, True)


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
async def test_no_credential_a_forwarded_one_and_a_revoked_grant_are_401(
    store, clock, method, path, scope
) -> None:
    resp, _, ran = await kit._send(method=method, path=path)
    kit._assert_401(resp, ran)
    tokens = kit._grant(store, clock, scope=BOTH)
    headers = {**kit._bearer(tokens["access_token"]), "X-Forwarded-For": "203.0.113.7"}
    resp, _, ran = await kit._send(method=method, path=path, headers=headers)
    kit._assert_401(resp, ran)
    assert store.revoke_grant(tokens["grant_id"], caller=OWNER) is True
    resp, _, ran = await kit._send(
        method=method, path=path, headers=kit._bearer(tokens["access_token"])
    )
    kit._assert_refused(resp, ran, "token_revoked", "The grant was revoked.")


@pytest.mark.asyncio
async def test_the_handlers_judge_the_scope_themselves(library, store, clock) -> None:
    reader = kit._grant(store, clock, scope="artifacts:read")
    writer = kit._grant(store, clock, client_id="writer-app", scope="artifacts:write")
    status, body = await _post(_app_post(MISSING, store, reader, {"text": "x"}))
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    status, body = await _get(_app_get(MISSING, store, writer))
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")


# ── 404 for anything an app did not create, before every other check ─────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [{"text": "hello"}, {"text": ""}, {"text": "x", "status": "resolved"}]
)
async def test_another_grants_the_owners_and_a_missing_artifact_are_one_404(
    library, store, clock, body
) -> None:
    owners = library.store.create(name="Mine", content="the owner's", kind="text")
    _note(library, owners.slug, "c-owner", author="me", body="the owner's note")
    mine = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, client_id="another-app", scope=BOTH)
    theirs = await _made_by(store, other)
    # An installed app's own artifact (created_by_app) is not the grant's either.
    installed = library.store.create(
        name="App's", content="x", kind="text", created_by_app="some-app"
    )
    answers = set()
    for artifact_id in (theirs, owners.slug, installed.slug, MISSING, "UPPER"):
        for call in (
            _get(_app_get(artifact_id, store, mine)),
            _post(_app_post(artifact_id, store, mine, body)),
        ):
            status, answer = await call
            answers.add((status, answer["error"]["code"], answer["error"]["message"]))
    # The body is never judged first: a bad one is the same 404.
    assert answers == {(404, "not_found", "no such artifact")}
    assert _stored(library, theirs) == []
    assert [c.id for c in _stored(library, owners.slug)] == ["c-owner"]
    assert library.opened == []


# ── POST ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_apps_comment_is_stamped_with_its_grant_and_the_fixed_author(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    status, body = await _post(_app_post(made, store, tokens, {"text": "  a note  "}))
    assert status == 201
    _valid(body, "Comment")
    assert (body["text"], body["author"], body["status"], body["parent_id"]) == (
        "a note",
        {"kind": "app"},
        "open",
        None,
    )
    (saved,) = _stored(library, made)
    assert saved.id == body["id"]
    assert (saved.author, saved.is_agent, saved.created_by_grant) == (
        comments.APP_AUTHOR,
        False,
        tokens["grant_id"],
    )
    assert (saved.origin, saved.scope, saved.sync_state) == ("local", "private", "local_only")
    assert saved.target_provider is None and saved.target_external_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"text": ""},
        {"text": "   "},
        {"text": 3},
        {"text": "x" * (comments.TEXT_MAX + 1)},
        {"text": "x", "parent_id": ""},
        {"text": "x", "parent_id": 7},
        {"text": "x", "author": "rayrayxu"},
        {"text": "x", "is_agent": True},
        {"text": "x", "created_by_grant": "grt_other"},
        {"text": "x", "status": "resolved"},
        {"text": "x", "anchor": {"quote": "q"}},
        {"text": "x", "scope": "shared"},
        [],
    ],
)
async def test_a_request_the_contract_does_not_allow_is_400_and_writes_nothing(
    library, store, clock, bad
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    status, body = await _post(_app_post(made, store, tokens, bad))
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(library, made) == []


@pytest.mark.asyncio
async def test_a_body_that_is_not_json_or_lacks_a_length_is_400(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    request = _as_app(_request("POST", _path(made), raw=b"{not json"), store, tokens)
    status, body = await _post(request)
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    request = _app_post(made, store, tokens, {"text": "x"})
    request._headers = request.headers.copy()
    del request._headers["Content-Length"]
    status, body = await _post(request)
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert _stored(library, made) == []


@pytest.mark.asyncio
async def test_a_body_over_the_limit_is_413_before_it_is_read(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    request = _app_post(made, store, tokens, {"text": "x"})
    request._headers = request.headers.copy()
    request._headers["Content-Length"] = str(arts.body_max() + 1)

    async def _never() -> bytes:
        raise AssertionError("an oversized body must not be read")

    request.read = _never  # type: ignore[method-assign]
    status, body = await _post(request)
    assert (status, body["error"]["code"]) == (413, "payload_too_large")


@pytest.mark.asyncio
async def test_a_credential_in_the_text_is_redacted_before_it_is_stored(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    status, body = await _post(
        _app_post(made, store, tokens, {"text": f"token {SAMPLE_SLACK_BOT_TOKEN}"})
    )
    assert status == 201
    assert SAMPLE_SLACK_BOT_TOKEN not in body["text"]
    assert SAMPLE_SLACK_BOT_TOKEN not in _stored(library, made)[0].body


@pytest.mark.asyncio
async def test_an_app_replies_in_a_thread_and_the_reply_takes_its_status(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "root", author="me", body="the user's note", status="review")
    status, body = await _post(
        _app_post(made, store, tokens, {"text": "an answer", "parent_id": "root"})
    )
    assert (status, body["parent_id"], body["status"]) == (201, "root", "review")
    reply = next(c for c in _stored(library, made) if c.id == body["id"])
    assert (reply.thread_id, reply.parent_id) == ("root", "root")


@pytest.mark.asyncio
async def test_a_reply_to_a_reply_hangs_on_the_threads_root(library, store, clock) -> None:
    """The sidebar shows a root's direct replies only, as threads are one level deep."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "root", author="me", body="the user's note")
    first = (await _post(_app_post(made, store, tokens, {"text": "a", "parent_id": "root"})))[1]
    status, body = await _post(
        _app_post(made, store, tokens, {"text": "b", "parent_id": first["id"]})
    )
    assert (status, body["parent_id"]) == (201, "root")
    saved = next(c for c in _stored(library, made) if c.id == body["id"])
    assert (saved.parent_id, saved.thread_id) == ("root", "root")


@pytest.mark.asyncio
async def test_a_reply_whose_thread_root_the_app_cannot_read_is_404(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "mirrored", origin="provider:r1", author="someone", body="x")
    library.store.add_comment(
        made,
        ArtifactComment(id="local-reply", thread_id="mirrored", parent_id="mirrored", body="y"),
    )
    status, body = await _post(
        _app_post(made, store, tokens, {"text": "x", "parent_id": "local-reply"})
    )
    assert (status, body["error"]["message"]) == (404, "no such comment")
    assert [c.id for c in _stored(library, made)] == ["mirrored", "local-reply"]


@pytest.mark.asyncio
async def test_a_parent_the_app_cannot_read_or_that_is_missing_is_404(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "mirrored", origin="provider:r1", author="someone", body="x")
    for parent in ("mirrored", "nope"):
        status, body = await _post(
            _app_post(made, store, tokens, {"text": "x", "parent_id": parent})
        )
        assert (status, body["error"]["code"], body["error"]["message"]) == (
            404,
            "not_found",
            "no such comment",
        )
    assert [c.id for c in _stored(library, made)] == ["mirrored"]


@pytest.mark.asyncio
async def test_a_parent_deleted_after_the_check_is_404_and_no_reply_is_written(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "root", author="me", body="x")
    real_list = library.store.list_comments

    def _listed_then_deleted(slug: str, **kw: Any) -> Any:
        listed = real_list(slug, **kw)
        library.store.delete_comment(slug, "root")
        return listed

    monkeypatch.setattr(library.store, "list_comments", _listed_then_deleted)
    status, body = await _post(_app_post(made, store, tokens, {"text": "x", "parent_id": "root"}))
    assert (status, body["error"]["code"]) == (404, "not_found")
    monkeypatch.setattr(library.store, "list_comments", real_list)
    assert _stored(library, made) == []


def _replace_after_each_judgement(library, monkeypatch) -> None:
    """Every record read is followed by a remake of the artifact under its id."""
    real_get_meta = library.store.get_meta
    stamps = itertools.count()

    def _judged_then_replaced(slug: str) -> Any:
        meta = real_get_meta(slug)
        record = library.store.root / slug / "meta.json"
        raw = json.loads(record.read_text())
        raw["created_at"] = f"2099-01-01T00:00:{next(stamps) % 60:02d}+00:00"
        record.write_text(json.dumps(raw))
        return meta

    monkeypatch.setattr(library.store, "get_meta", _judged_then_replaced)


@pytest.mark.asyncio
async def test_an_artifact_made_again_under_the_id_gets_no_comment(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _replace_after_each_judgement(library, monkeypatch)
    status, body = await _post(_app_post(made, store, tokens, {"text": "x"}))
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert _stored(library, made) == []


@pytest.mark.asyncio
async def test_the_comments_of_an_artifact_made_again_under_the_id_are_not_listed(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "c1", author="me", body="the user's note")
    _replace_after_each_judgement(library, monkeypatch)
    status, body = await _get(_app_get(made, store, tokens))
    assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.asyncio
async def test_the_owner_adds_a_comment_under_their_login_unstamped(library, monkeypatch) -> None:
    monkeypatch.setattr(comments, "_owner_login", lambda: "owner-login")
    owners = library.store.create(name="Mine", content="<p>x</p>", kind="html")
    status, body = await _post(_request("POST", _path(owners.slug), {"text": "mine"}))
    assert (status, body["author"]) == (201, {"kind": "user", "name": "owner-login"})
    (saved,) = _stored(library, owners.slug)
    assert (saved.author, saved.created_by_grant) == ("owner-login", "")


# ── a full artifact: an app pushes out only its own comments ─────────────────

CAP = 5


@pytest.fixture
def small_cap(monkeypatch) -> int:
    from kiro_crew import artifacts

    # Through the facade, which reaches every module of the family that binds it.
    monkeypatch.setattr(artifacts, "MAX_COMMENTS_PER_ARTIFACT", CAP)
    return CAP


@pytest.mark.asyncio
async def test_an_artifact_full_of_the_owners_comments_refuses_the_app(
    library, store, clock, small_cap
) -> None:
    """Without the guard the store's cap drops the owner's oldest, and this is 201."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    for n in range(CAP - 1):
        _note(library, made, f"u{n}", author="me", body=f"the user's {n}")
    _note(library, made, "a0", author="agent", is_agent=True, body="the agent's")
    before = [(c.id, c.body) for c in _stored(library, made)]
    resp = await comments.api_artifact_comments_create(
        _app_post(made, store, tokens, {"text": "one more"})
    )
    resp_headers = resp.headers
    status, body = await _answer(resp)
    assert (status, body["error"]["type"], body["error"]["code"]) == (
        403,
        "permission_error",
        "comment_limit_reached",
    )
    assert "Retry-After" not in resp_headers
    assert not any(ch.isdigit() for ch in body["error"]["message"])
    assert [(c.id, c.body) for c in _stored(library, made)] == before


@pytest.mark.asyncio
async def test_a_full_artifact_loses_the_apps_oldest_own_comment_only(
    library, store, clock, small_cap
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "u0", author="me", body="the user's first")
    first = (await _post(_app_post(made, store, tokens, {"text": "app 1"})))[1]["id"]
    _note(library, made, "u1", author="me", body="the user's second")
    second = (await _post(_app_post(made, store, tokens, {"text": "app 2"})))[1]["id"]
    _note(library, made, "u2", author="me", body="the user's third")
    status, body = await _post(_app_post(made, store, tokens, {"text": "app 3"}))
    assert status == 201
    assert [c.id for c in _stored(library, made)] == ["u0", "u1", second, "u2", body["id"]]
    assert first not in [c.id for c in _stored(library, made)]


@pytest.mark.asyncio
async def test_an_apps_comment_the_user_replied_to_is_not_pushed_out(
    library, store, clock, small_cap
) -> None:
    """Removing a root removes its thread, so one holding the user's reply stays."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    root = (await _post(_app_post(made, store, tokens, {"text": "app root"})))[1]["id"]
    library.store.add_comment(
        made, ArtifactComment(id="r-user", thread_id=root, parent_id=root, body="the user's reply")
    )
    for n in range(CAP - 2):
        _note(library, made, f"u{n}", author="me", body=f"the user's {n}")
    before = [c.id for c in _stored(library, made)]
    status, body = await _post(_app_post(made, store, tokens, {"text": "one more"}))
    assert (status, body["error"]["code"]) == (403, "comment_limit_reached")
    assert [c.id for c in _stored(library, made)] == before


@pytest.mark.asyncio
async def test_a_full_artifact_of_another_is_still_404(library, store, clock, small_cap) -> None:
    mine = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, client_id="another-app", scope=BOTH)
    theirs = await _made_by(store, other)
    owners = library.store.create(name="Mine", content="x", kind="text")
    for slug in (theirs, owners.slug):
        for n in range(CAP):
            _note(library, slug, f"u{n}", author="me", body="x")
        status, body = await _post(_app_post(slug, store, mine, {"text": "x"}))
        assert (status, body["error"]["code"]) == (404, "not_found")


def test_the_owners_comment_keeps_the_stores_own_cap(library, small_cap) -> None:
    """Only a stamped comment is held to its own; the owner's path is unchanged."""
    art = library.store.create(name="n", content="c", kind="text")
    for n in range(CAP):
        _note(library, art.slug, f"u{n}", author="me", body="x")
    _note(library, art.slug, "u-new", author="me", body="x")
    assert [c.id for c in _stored(library, art.slug)] == ["u1", "u2", "u3", "u4", "u-new"]


# ── GET ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_reads_its_own_the_users_and_agents_comments_oldest_first(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "u1", author="rayrayxu", body="the user's note")
    _note(library, made, "a1", author="agent", is_agent=True, body="the agent's note")
    _note(library, made, "p1", origin="provider:r1", author="someone", body="on the copy")
    status, posted = await _post(_app_post(made, store, tokens, {"text": "the app's note"}))
    assert status == 201
    status, body = await _get(_app_get(made, store, tokens))
    assert status == 200
    _valid(body, "CommentList")
    assert [(c["id"], c["text"], c["author"]) for c in body["data"]] == [
        ("u1", "the user's note", {"kind": "user"}),
        ("a1", "the agent's note", {"kind": "agent"}),
        (posted["id"], "the app's note", {"kind": "app"}),
    ]
    # No login reaches the app.
    assert "rayrayxu" not in json.dumps(body)


@pytest.mark.asyncio
async def test_a_reply_under_a_root_the_app_cannot_read_is_not_listed(
    library, store, clock
) -> None:
    """Otherwise the app reads a parent_id that names a comment it cannot read."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "mirrored", origin="provider:r1", author="someone", body="x")
    library.store.add_comment(
        made,
        ArtifactComment(id="local-reply", thread_id="mirrored", parent_id="mirrored", body="y"),
    )
    _note(library, made, "u1", author="me", body="mine")
    status, body = await _get(_app_get(made, store, tokens))
    assert (status, [c["id"] for c in body["data"]]) == (200, ["u1"])


@pytest.mark.asyncio
@pytest.mark.parametrize("replies", [1, 5])
@pytest.mark.parametrize("status", ["resolved", "review"])
async def test_every_reply_reads_its_threads_status_once_the_root_changes(
    library, store, clock, replies, status
) -> None:
    """The sidebar resolves or reviews a thread on its root."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "root", author="me", body="the user's note")
    _note(library, made, "other", author="me", body="another thread")
    for n in range(replies):
        await _post(_app_post(made, store, tokens, {"text": f"r{n}", "parent_id": "root"}))
    library.store.update_comment(made, "root", status=status)
    for request in (_app_get(made, store, tokens), _request("GET", _path(made))):
        code, body = await _get(request)
        assert code == 200
        read = {c["id"]: c["status"] for c in body["data"]}
        assert read.pop("other") == "open"
        assert len(read) == replies + 1
        assert set(read.values()) == {status}


@pytest.mark.asyncio
async def test_a_reply_written_while_resolved_reads_open_once_the_thread_reopens(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "root", author="me", body="the user's note", status="resolved")
    reply = (await _post(_app_post(made, store, tokens, {"text": "late", "parent_id": "root"})))[1]
    assert reply["status"] == "resolved"
    library.store.update_comment(made, "root", status="open")
    status, body = await _get(_app_get(made, store, tokens))
    assert (status, [(c["id"], c["status"]) for c in body["data"]]) == (
        200,
        [("root", "open"), (reply["id"], "open")],
    )


@pytest.mark.asyncio
async def test_the_owner_reads_every_comment_with_who_wrote_it(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "u1", author="rayrayxu", body="mine")
    _note(library, made, "p1", origin="provider:r1", author="someone", body="on the copy")
    await _post(_app_post(made, store, tokens, {"text": "the app's"}))
    status, body = await _get(_request("GET", _path(made)))
    assert status == 200
    assert [c["author"] for c in body["data"]] == [
        {"kind": "user", "name": "rayrayxu"},
        {"kind": "user", "name": "someone"},
        {"kind": "app", "name": comments.APP_AUTHOR},
    ]


@pytest.mark.asyncio
async def test_comments_page_with_after_and_limit(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    for cid in ("c1", "c2", "c3"):
        _note(library, made, cid, author="me", body=cid)
    status, first = await _get(_app_get(made, store, tokens, "limit=2"))
    assert ([c["id"] for c in first["data"]], first["has_more"]) == (["c1", "c2"], True)
    status, rest = await _get(_app_get(made, store, tokens, f"limit=2&after={first['last_id']}"))
    assert ([c["id"] for c in rest["data"]], rest["has_more"]) == (["c3"], False)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["limit=0", "limit=x", "after=nope"])
async def test_a_query_the_contract_does_not_allow_is_400(library, store, clock, query) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    _note(library, made, "mirrored", origin="provider:r1", body="x")
    status, body = await _get(_app_get(made, store, tokens, query))
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    # A cursor the app cannot read is outside its list too.
    status, body = await _get(_app_get(made, store, tokens, "after=mirrored"))
    assert (status, body["error"]["code"]) == (400, "invalid_request")


# ── who else is refused, and what is written down ────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_person_the_owner_let_in_is_refused_and_nothing_is_read(monkeypatch, who) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    f1._nothing_read(monkeypatch)
    for call, request in (
        (_get, _request("GET", _path("x"))),
        (_post, _request("POST", _path("x"), {"text": "y"})),
    ):
        _publish(request, who)
        status, body = await call(request)
        assert (status, body["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_each_answer_and_refusal_is_audited_without_the_text(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    library.audit.log_api_access.reset_mock()
    status, posted = await _post(_app_post(made, store, tokens, {"text": "secret comment text"}))
    await _post(_app_post(MISSING, store, tokens, {"text": "x"}))
    await _post(_app_post(made, store, tokens, {"text": "x", "status": "resolved"}))
    await _get(_app_get(made, store, tokens))
    rows = [c.kwargs for c in library.audit.log_api_access.call_args_list]
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("crew_api.artifacts.comments.create", "allowed", ""),
        ("crew_api.artifacts.comments.create", "denied", "not_found"),
        ("crew_api.artifacts.comments.create", "denied", "invalid_request"),
        ("crew_api.artifacts.comments.list", "allowed", ""),
    ]
    assert rows[0]["resources"] == f"artifact={made} comment={posted['id']}"
    assert rows[0]["caller"] == f"app:{tokens['grant_id']}"
    assert "secret comment text" not in json.dumps(rows)


@pytest.mark.asyncio
async def test_a_library_that_cannot_be_read_is_503(library, store, clock, monkeypatch) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)

    def _broken(_slug: str, **_kw: Any) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(library.store, "list_comments", _broken)
    monkeypatch.setattr(library.store, "add_comment", _broken)
    status, body = await _get(_app_get(made, store, tokens))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    status, body = await _post(_app_post(made, store, tokens, {"text": "x"}))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")


# ── the store: the generation and the parent are judged under its lock ──────


def test_the_store_refuses_a_comment_for_another_generation(library) -> None:
    from kiro_crew.artifact_store.model import (
        ArtifactNotFoundError,
        ArtifactReplacedError,
        CommentParentNotFoundError,
    )

    art = library.store.create(name="n", content="c", kind="text")
    with pytest.raises(ArtifactReplacedError):
        library.store.add_comment(
            art.slug, ArtifactComment(id="c", thread_id="c"), expect_created_at="other"
        )
    with pytest.raises(ArtifactReplacedError):
        library.store.list_comments(art.slug, expect_created_at="other")
    with pytest.raises(CommentParentNotFoundError):
        library.store.add_comment(
            art.slug,
            ArtifactComment(id="r", thread_id="r", parent_id="gone"),
            expect_created_at=art.created_at,
        )
    with pytest.raises(ArtifactNotFoundError):
        library.store.add_comment(
            "missing", ArtifactComment(id="c", thread_id="c"), expect_created_at="x"
        )
    assert library.store.list_comments(art.slug) == []
    assert not (library.store.root / "missing").exists()


def test_the_grant_stamp_survives_the_sidecar(library) -> None:
    art = library.store.create(name="n", content="c", kind="text")
    _note(library, art.slug, "c1", created_by_grant="grt_1", author="app")
    _note(library, art.slug, "c2", author="me")
    stamps = [c.created_by_grant for c in _stored(library, art.slug)]
    assert stamps == ["grt_1", ""]
    raw = json.loads((library.store.root / art.slug / "comments.json").read_text())
    assert [("created_by_grant" in row) for row in raw] == [True, False]
