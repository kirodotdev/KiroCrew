"""``PATCH`` and ``DELETE /v1/crew/artifacts/{artifact_id}`` and ``GET .../versions``.

The same two layers and the same real artifact store as ``test_crew_api_artifacts``:
token auth driven with a real local authorization's credential, then the handlers
called with what token auth published.
"""

from __future__ import annotations

import asyncio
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

from kiro_crew import publish_sync
from kiro_crew.artifact_store.model import ArtifactPublication
from kiro_crew.dashboard import crew_api_artifact_changes as changes
from kiro_crew.dashboard import crew_api_artifacts as arts
from kiro_crew.dashboard import crew_api_auth, route_access
from kiro_crew.dashboard.crew_api_errors import contract_error
from kiro_crew.dashboard.crew_api_scopes import ROUTES

audit, clock, store, library = kit.audit, kit.clock, kit.store, f1.library
OWNER, BOTH, SECRET_BODY = f1.OWNER, f1.BOTH, f1.SECRET_BODY
_as_app, _answer, _valid, _new, _stored = f1._as_app, f1._answer, f1._valid, f1._new, f1._stored
MISSING = "app-ffffffffffffffff"


def _request(method: str, path: str, body: Any = None, *, raw: bytes | None = None) -> web.Request:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={})
    data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
    headers = {"Content-Length": str(len(data))} if method in ("POST", "PATCH") else {}
    rest = path.split("?")[0][len(arts.PATH) + 1 :]
    match = {"artifact_id": rest.removesuffix("/versions")}
    request = make_mocked_request(method, path, headers=headers, app=app, match_info=match)
    request._read_bytes = data
    request["app"] = ""
    request["user"] = OWNER
    return request


def _item(artifact_id: str) -> str:
    return f"{arts.PATH}/{artifact_id}"


async def _patch(request: web.Request) -> tuple[int, Any]:
    return await _answer(await changes.api_artifact_update(request))


async def _delete(request: web.Request) -> tuple[int, Any]:
    return await _answer(await changes.api_artifact_delete(request))


async def _versions(request: web.Request) -> tuple[int, Any]:
    return await _answer(await changes.api_artifact_versions(request))


def _app_call(method: str, artifact_id: str, store, tokens, body: Any = None) -> web.Request:
    path = _item(artifact_id) + ("/versions" if method == "VERSIONS" else "")
    real = "GET" if method == "VERSIONS" else method
    return _as_app(_request(real, path, body), store, tokens)


async def _call(method: str, request: web.Request) -> tuple[int, Any]:
    return await {"PATCH": _patch, "DELETE": _delete, "VERSIONS": _versions}[method](request)


async def _made_by(store, tokens, **fields: Any) -> str:
    return str((await f1._app_creates(store, tokens, **fields))["id"])


# ── token auth: which credentials reach a handler ────────────────────────────

ROUTE_CASES = [
    ("PATCH", f"{arts.PATH}/app-0123456789abcdef", "artifacts:write"),
    ("DELETE", f"{arts.PATH}/app-0123456789abcdef", "artifacts:write"),
    ("GET", f"{arts.PATH}/app-0123456789abcdef/versions", "artifacts:read"),
]


def test_each_route_serves_an_app_under_its_own_row() -> None:
    for key, scope in [
        (changes.UPDATE_KEY, "artifacts:write"),
        (changes.DELETE_KEY, "artifacts:write"),
        (changes.VERSIONS_KEY, "artifacts:read"),
    ]:
        assert key in crew_api_auth.APP_SERVED_ROUTES
        assert ROUTES[key].scopes == frozenset({scope})
        assert key in route_access.ROUTES


def test_the_spec_marks_the_three_operations_served_to_the_owner_and_apps() -> None:
    for method, path in [
        ("patch", arts.ITEM_PATH),
        ("delete", arts.ITEM_PATH),
        ("get", changes.VERSIONS_PATH),
    ]:
        op = f1._PATHS[path][method]
        assert op["x-crew-status"] == "available"
        assert op["x-crew-available-to"] == ["owner", "app"]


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
    for method, tokens in (("PATCH", reader), ("DELETE", reader), ("VERSIONS", writer)):
        status, body = await _call(method, _app_call(method, MISSING, store, tokens, {"name": "x"}))
        assert (status, body["error"]["code"]) == (403, "insufficient_scope"), method


# ── 404 for anything an app did not create, before every other check ─────────


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PATCH", "DELETE", "VERSIONS"])
async def test_another_grants_the_owners_and_a_missing_artifact_are_one_404(
    library, store, clock, method
) -> None:
    owners = library.store.create(name="Mine", content="the owner's", kind="text")
    mine = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, client_id="another-app", scope=BOTH)
    theirs = await _made_by(store, other)
    answers = set()
    for artifact_id in (theirs, owners.slug, MISSING, "UPPER"):
        status, body = await _call(
            method, _app_call(method, artifact_id, store, mine, {"name": "renamed"})
        )
        answers.add((status, body["error"]["code"], body["error"]["message"]))
    assert answers == {(404, "not_found", "no such artifact")}
    # Nothing of the two was changed or removed.
    assert library.store.get_meta(theirs).name == "Notes"
    assert library.store.get_meta(owners.slug).name == "Mine"
    assert library.opened == []


@pytest.mark.asyncio
async def test_a_published_artifact_of_another_is_404_not_409(library, store, clock) -> None:
    """Ownership is judged before publication, so a 409 never shows another's artifact."""
    mine = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, client_id="another-app", scope=BOTH)
    theirs = await _made_by(store, other)
    owners = library.store.create(name="Mine", content="x", kind="text")
    for slug in (theirs, owners.slug):
        library.store.set_publication(slug, ArtifactPublication(artifact_id="p", view_url="u"))
        status, body = await _delete(_app_call("DELETE", slug, store, mine))
        assert (status, body["error"]["code"]) == (404, "not_found")
    assert theirs in _stored(library) and owners.slug in _stored(library)


# ── PATCH ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_changes_its_own_artifact_and_content_is_a_new_version(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    status, body = await _patch(
        _app_call("PATCH", made, store, tokens, {"name": "Renamed", "tags": ["t"]})
    )
    assert (status, body["name"], body["tags"], body["version"]) == (200, "Renamed", ["t"], 1)
    _valid(body, "Artifact")
    assert "content" not in body
    status, body = await _patch(_app_call("PATCH", made, store, tokens, {"content": "second"}))
    assert (status, body["version"]) == (200, 2)
    art = library.store.get(made)
    assert (art.content, art.kind, art.created_by_grant) == ("second", "text", tokens["grant_id"])
    assert library.store.get(made, version=1).content == SECRET_BODY


async def _read_token(store, tokens, artifact_id: str) -> str:
    request = _app_call("GET", artifact_id, store, tokens)
    status, body = await _answer(await arts.api_artifact_read(request))
    assert status == 200
    _valid(body, "Artifact")
    assert "content_token" in body
    return str(body["content_token"])


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", [False, True], ids=["save", "snapshot"])
@pytest.mark.parametrize("source", ["create", "read", "change"])
async def test_a_change_from_an_earlier_read_is_409_and_keeps_the_owners_edit(
    library, store, clock, source, snapshot
) -> None:
    """The token of a create, a read or a change of content names the content it answered."""
    tokens = kit._grant(store, clock, scope=BOTH)
    body = await f1._app_creates(store, tokens)
    made = str(body["id"])
    if source == "read":
        token = await _read_token(store, tokens, made)
    else:
        if source == "change":
            request = _app_call("PATCH", made, store, tokens, {"content": "second"})
            _, body = await _patch(request)
            _valid(body, "Artifact")
        assert "content_token" in body
        token = body["content_token"]
    library.store.update(made, content="the owner's line", snapshot=snapshot)
    version = library.store.get(made).version
    change = {"content": "from the app's copy", "name": "New", "expected_token": token}
    status, refused = await _patch(_app_call("PATCH", made, store, tokens, change))
    assert (status, refused["error"]["code"]) == (409, "artifact_conflict")
    art = library.store.get(made)
    assert (art.content, art.name, art.version) == ("the owner's line", "Notes", version)
    # Made again on what a new read gives, the change lands.
    change["expected_token"] = await _read_token(store, tokens, made)
    status, body = await _patch(_app_call("PATCH", made, store, tokens, change))
    assert (status, body["version"]) == (200, version + 1)
    assert library.store.get(made).content == "from the app's copy"


@pytest.mark.asyncio
async def test_a_change_without_a_token_replaces_the_content_whatever_it_is(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    library.store.update(made, content="the owner's line")
    status, _ = await _patch(_app_call("PATCH", made, store, tokens, {"content": "second"}))
    assert (status, library.store.get(made).content) == (200, "second")


@pytest.mark.asyncio
async def test_no_token_is_given_for_content_the_answer_does_not_stand_for(
    library, store, clock
) -> None:
    """A rename, a list and an old version must not hand a stale copy the current token."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    status, renamed = await _patch(_app_call("PATCH", made, store, tokens, {"name": "New"}))
    assert status == 200
    listing = _as_app(_request("GET", arts.PATH), store, tokens)
    _, listed = await _answer(await arts.api_artifact_list(listing))
    versioned = _as_app(_request("GET", _item(made) + "?version=1"), store, tokens)
    status, old = await _answer(await arts.api_artifact_read(versioned))
    assert (status, len(listed["data"])) == (200, 1)
    assert all("content_token" not in row for row in (renamed, listed["data"][0], old))


@pytest.mark.asyncio
async def test_a_token_from_before_the_artifact_was_linked_to_a_file_is_409(
    library, store, clock, tmp_path
) -> None:
    """The store compares no token for a linked artifact, so it refuses the app's write."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    token = await _read_token(store, tokens, made)
    linked = tmp_path / "linked.txt"
    linked.write_text("the owner's file", encoding="utf-8")
    library.store.relocate(made, str(linked), str(tmp_path))
    change = {"content": "second", "expected_token": token}
    status, body = await _patch(_app_call("PATCH", made, store, tokens, change))
    assert (status, body["error"]["code"]) == (409, "artifact_conflict")
    assert linked.read_text(encoding="utf-8") == "the owner's file"


@pytest.mark.asyncio
async def test_a_link_to_a_file_landing_after_the_judgement_is_409_and_the_file_is_kept(
    library, store, clock, tmp_path, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    token = await _read_token(store, tokens, made)
    linked = tmp_path / "linked.txt"
    linked.write_text("the owner's file", encoding="utf-8")
    real_judged = changes.judged

    def _judged_then_linked(*args: Any) -> Any:
        meta = real_judged(*args)
        library.store.relocate(made, str(linked), str(tmp_path))
        return meta

    monkeypatch.setattr(changes, "judged", _judged_then_linked)
    change = {"content": "second", "name": "New", "expected_token": token}
    status, body = await _patch(_app_call("PATCH", made, store, tokens, change))
    assert linked.read_text(encoding="utf-8") == "the owner's file"
    assert (status, body["error"]["code"]) == (409, "artifact_conflict")
    art = library.store.get_meta(made)
    assert (art.name, art.version) == ("Notes", 1)


@pytest.mark.asyncio
async def test_a_token_from_before_a_link_stays_stale_once_a_snapshot_took_the_files_text(
    library, store, clock, tmp_path
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    token = await _read_token(store, tokens, made)
    linked = tmp_path / "linked.txt"
    linked.write_text("the owner's file", encoding="utf-8")
    library.store.relocate(made, str(linked), str(tmp_path))
    library.store.update(made, snapshot=True)
    library.store.relocate(made, "")
    change = {"content": "second", "expected_token": token}
    status, body = await _patch(_app_call("PATCH", made, store, tokens, change))
    assert library.store.get(made).content == "the owner's file"
    assert (status, body["error"]["code"]) == (409, "artifact_conflict")
    change["expected_token"] = await _read_token(store, tokens, made)
    status, _ = await _patch(_app_call("PATCH", made, store, tokens, change))
    assert (status, library.store.get(made).content) == (200, "second")


@pytest.mark.asyncio
async def test_a_link_cleared_without_a_snapshot_keeps_the_token_of_the_unchanged_text(
    library, store, clock, tmp_path
) -> None:
    """The stored text never changed, so an editor or app that holds it has no conflict."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    token = await _read_token(store, tokens, made)
    linked = tmp_path / "linked.txt"
    linked.write_text("the owner's file", encoding="utf-8")
    library.store.relocate(made, str(linked), str(tmp_path))
    library.store.relocate(made, "")
    change = {"content": "second", "expected_token": token}
    status, _ = await _patch(_app_call("PATCH", made, store, tokens, change))
    assert (status, library.store.get(made).content) == (200, "second")
    assert linked.read_text(encoding="utf-8") == "the owner's file"


@pytest.mark.asyncio
async def test_a_record_from_before_tokens_gets_one_on_its_read(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    record = library.store.get_meta(made)
    record.content_token = None
    library.store._write_meta(record)
    token = await _read_token(store, tokens, made)
    change = {"content": "second", "expected_token": token}
    status, _ = await _patch(_app_call("PATCH", made, store, tokens, change))
    assert status == 200


@pytest.mark.asyncio
async def test_an_apps_change_is_recorded_under_the_app_never_the_user(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    await _patch(_app_call("PATCH", made, store, tokens, {"content": "second"}))
    events = library.store.get_meta(made).events
    assert [e.get("by") for e in events if e.get("version") == 2] == [changes.APP_ACTOR]
    assert all(e.get("by") != "user" for e in events)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["markdown", "svg", "html", "widget"])
async def test_an_app_cannot_write_into_an_artifact_whose_kind_the_owner_changed(
    library, store, clock, kind
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    library.store.update(made, kind=kind)
    status, body = await _patch(_app_call("PATCH", made, store, tokens, {"content": "<b>x</b>"}))
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    art = library.store.get(made)
    assert (art.content, art.version) == (SECRET_BODY, 1)


@pytest.mark.asyncio
async def test_a_kind_change_landing_after_the_judgement_is_put_back(
    library, store, clock, monkeypatch
) -> None:
    """The app's write names the kind it judged, so its content never lands as markdown."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    real_get_meta = library.store.get_meta

    def _judged_then_flipped(slug: str) -> Any:
        meta = real_get_meta(slug)
        library.store.update(slug, kind="markdown")
        return meta

    monkeypatch.setattr(library.store, "get_meta", _judged_then_flipped)
    status, _ = await _patch(_app_call("PATCH", made, store, tokens, {"content": "second"}))
    assert status == 200
    monkeypatch.setattr(library.store, "get_meta", real_get_meta)
    art = library.store.get(made)
    assert (art.kind, art.content) == ("text", "second")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"kind": "markdown"},
        {"kind": "text"},
        {"content": "x", "slug": "elsewhere"},
        {"created_by_grant": "grt_other"},
        {"name": ""},
        {"content": 3},
        {"tags": "a"},
        {"description": 1},
        {"name": "n" * 201},
        {"expected_token": "0" * 64},
        {"name": "x", "expected_token": "0" * 64},
        {"content": "x", "expected_token": None},
        {"content": "x", "expected_token": "not a token"},
    ],
)
async def test_a_change_the_contract_does_not_allow_is_400_and_changes_nothing(
    library, store, clock, bad
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    status, body = await _patch(_app_call("PATCH", made, store, tokens, bad))
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    art = library.store.get(made)
    assert (art.name, art.kind, art.content, art.version) == ("Notes", "text", SECRET_BODY, 1)
    assert art.created_by_grant == tokens["grant_id"]


@pytest.mark.asyncio
async def test_content_over_the_limit_is_413_and_changes_nothing(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    monkeypatch.setattr(changes, "_content_max", lambda: 8)
    status, body = await _patch(_app_call("PATCH", made, store, tokens, {"content": "é" * 5}))
    assert (status, body["error"]["code"]) == (413, "payload_too_large")
    assert library.store.get(made).version == 1


@pytest.mark.asyncio
async def test_a_body_over_the_limit_is_413_before_it_is_read(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    request = _app_call("PATCH", MISSING, store, tokens, {"name": "x"})
    request._headers = request.headers.copy()
    request._headers["Content-Length"] = str(arts.body_max() + 1)

    async def _never() -> bytes:
        raise AssertionError("an oversized body must not be read")

    request.read = _never  # type: ignore[method-assign]
    status, body = await _patch(request)
    assert (status, body["error"]["code"]) == (413, "payload_too_large")


@pytest.mark.asyncio
async def test_the_owner_changes_any_artifact_of_a_contract_kind(library) -> None:
    owners = library.store.create(name="Mine", content="<p>x</p>", kind="html")
    status, body = await _patch(_request("PATCH", _item(owners.slug), {"content": "<p>y</p>"}))
    assert (status, body["kind"], body["version"]) == (200, "html", 2)


# ── DELETE ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_deletes_its_own_artifact_with_its_versions(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    await _patch(_app_call("PATCH", made, store, tokens, {"content": "second"}))
    status, body = await _delete(_app_call("DELETE", made, store, tokens))
    assert (status, body) == (200, {"id": made, "object": "artifact.deleted", "deleted": True})
    _valid(body, "Deleted")
    assert made not in _stored(library)
    assert not (library.store.root / made).exists()
    status, _ = await _delete(_app_call("DELETE", made, store, tokens))
    assert status == 404


@pytest.mark.asyncio
async def test_an_apps_published_artifact_is_409_and_stays(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    library.store.set_publication(made, ArtifactPublication(artifact_id="p", view_url="u"))
    status, body = await _delete(_app_call("DELETE", made, store, tokens))
    assert (status, body["error"]["type"], body["error"]["code"]) == (
        409,
        "conflict_error",
        "artifact_published",
    )
    assert made in _stored(library)


@pytest.mark.asyncio
async def test_a_delete_waits_for_a_publish_in_flight_and_then_is_409(
    library, store, clock
) -> None:
    """A first publish holds the guard before its record exists; the delete must wait."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)

    async def _queued_on_the_guard() -> None:
        # The guard counts a waiter before it acquires: two users means the delete waits.
        while publish_sync._publish_lock_users.get(made, 0) < 2:
            assert not deleting.done(), "the delete finished without waiting for the guard"
            await asyncio.sleep(0)

    async with publish_sync.publication_guard(made):
        deleting = asyncio.ensure_future(_delete(_app_call("DELETE", made, store, tokens)))
        await asyncio.wait_for(_queued_on_the_guard(), timeout=30)
        library.store.set_publication(made, ArtifactPublication(artifact_id="p", view_url="u"))
    status, body = await asyncio.wait_for(deleting, timeout=30)
    assert (status, body["error"]["code"]) == (409, "artifact_published")
    assert made in _stored(library)


@pytest.mark.asyncio
async def test_a_delete_that_waited_for_a_publish_is_judged_again(
    library, store, clock, monkeypatch
) -> None:
    """The owner took the scope away while the delete waited: nothing is deleted."""
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    asked = []

    async def _taken(_request, key):
        asked.append((key, publish_sync._publish_lock_users.get(made, 0)))
        return contract_error(403, "insufficient_scope", "gone", "req_1")

    monkeypatch.setattr(changes, "route_refusal_now", _taken)
    status, body = await _delete(_app_call("DELETE", made, store, tokens))
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    # Asked once, while this delete held the guard.
    assert asked == [(changes.DELETE_KEY, 1)]
    assert made in _stored(library)


@pytest.mark.asyncio
async def test_an_artifact_made_again_under_the_id_is_not_deleted(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    real_get_meta = library.store.get_meta

    def _judged_then_replaced(slug: str) -> Any:
        meta = real_get_meta(slug)
        record = library.store.root / slug / "meta.json"
        raw = json.loads(record.read_text())
        raw["created_at"] = "2099-01-01T00:00:00+00:00"
        record.write_text(json.dumps(raw))
        return meta

    monkeypatch.setattr(library.store, "get_meta", _judged_then_replaced)
    status, body = await _delete(_app_call("DELETE", made, store, tokens))
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert made in _stored(library)


@pytest.mark.asyncio
async def test_an_artifact_made_again_under_the_id_is_not_changed(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    real_get_meta = library.store.get_meta

    def _judged_then_replaced(slug: str) -> Any:
        meta = real_get_meta(slug)
        record = library.store.root / slug / "meta.json"
        raw = json.loads(record.read_text())
        raw["created_at"] = "2099-01-01T00:00:00+00:00"
        record.write_text(json.dumps(raw))
        return meta

    monkeypatch.setattr(library.store, "get_meta", _judged_then_replaced)
    status, body = await _patch(_app_call("PATCH", made, store, tokens, {"content": "second"}))
    assert (status, body["error"]["code"]) == (404, "not_found")
    monkeypatch.setattr(library.store, "get_meta", real_get_meta)
    art = library.store.get(made)
    assert (art.content, art.version) == (SECRET_BODY, 1)


@pytest.mark.asyncio
async def test_the_versions_of_an_artifact_made_again_under_the_id_are_not_listed(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    real_list = library.store.list_versions

    def _listed_then_replaced(slug: str) -> Any:
        kept = real_list(slug)
        record = library.store.root / slug / "meta.json"
        raw = json.loads(record.read_text())
        raw["created_at"] = "2099-01-01T00:00:00+00:00"
        raw.pop("created_by_grant", None)
        record.write_text(json.dumps(raw))
        return kept

    monkeypatch.setattr(library.store, "list_versions", _listed_then_replaced)
    status, body = await _versions(_app_call("VERSIONS", made, store, tokens))
    assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.asyncio
async def test_a_version_added_during_listing_uses_its_refreshed_metadata(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    real_list = library.store.list_versions

    def _listed_then_updated(slug: str) -> list[int]:
        real_list(slug)
        library.store.update(slug, content="late", snapshot=True, actor="app", kind="text")
        return real_list(slug)

    monkeypatch.setattr(library.store, "list_versions", _listed_then_updated)
    status, body = await _versions(_app_call("VERSIONS", made, store, tokens))
    assert status == 200
    assert [row["version"] for row in body["data"]] == [1, 2]
    assert body["data"][-1]["created_at"] > 0
    assert body["data"][-1]["source"] == "app"


@pytest.mark.asyncio
async def test_open_views_hear_of_each_create_change_and_delete_and_no_refusal(
    library, store, clock, monkeypatch
) -> None:
    heard: list[tuple[str, int, bool]] = []

    def _heard(state: Any, slug: str, version: int, *, deleted: bool = False) -> None:
        heard.append((slug, version, deleted))

    monkeypatch.setattr(arts, "_notify_artifact_update", _heard)
    monkeypatch.setattr(changes, "_notify_artifact_update", _heard)
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    await _patch(_app_call("PATCH", made, store, tokens, {"content": "second"}))
    await _patch(_app_call("PATCH", made, store, tokens, {"name": "Renamed"}))
    await _patch(_app_call("PATCH", MISSING, store, tokens, {"content": "x"}))
    await _delete(_app_call("DELETE", MISSING, store, tokens))
    await _delete(_app_call("DELETE", made, store, tokens))
    assert heard == [(made, 1, False), (made, 2, False), (made, 2, True)]


@pytest.mark.asyncio
async def test_the_owner_deletes_an_apps_artifact(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    status, _ = await _delete(_request("DELETE", _item(made)))
    assert status == 200
    assert made not in _stored(library)


# ── /versions ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_lists_its_artifacts_versions_oldest_first(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    for text in ("two", "three"):
        await _patch(_app_call("PATCH", made, store, tokens, {"content": text}))
    status, body = await _versions(_app_call("VERSIONS", made, store, tokens))
    assert status == 200
    _valid(body, "ArtifactVersionList")
    assert [row["version"] for row in body["data"]] == [1, 2, 3]
    assert [row.get("source") for row in body["data"]] == ["unknown", "app", "app"]
    assert all(row["created_at"] > 0 for row in body["data"])
    request = _as_app(_request("GET", f"{_item(made)}/versions?limit=2"), store, tokens)
    status, first = await _versions(request)
    assert ([r["version"] for r in first["data"]], first["has_more"]) == ([1, 2], True)
    request = _as_app(
        _request("GET", f"{_item(made)}/versions?limit=2&after={first['last_id']}"), store, tokens
    )
    status, rest = await _versions(request)
    assert ([r["version"] for r in rest["data"]], rest["has_more"]) == ([3], False)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["limit=0", "limit=x", "after=9"])
async def test_a_versions_query_the_contract_does_not_allow_is_400(
    library, store, clock, query
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)
    request = _as_app(_request("GET", f"{_item(made)}/versions?{query}"), store, tokens)
    status, body = await _versions(request)
    assert (status, body["error"]["code"]) == (400, "invalid_request")


# ── who else is refused, and what is written down ────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_person_the_owner_let_in_is_refused_and_nothing_is_read(monkeypatch, who) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    f1._nothing_read(monkeypatch)
    for method, path in (
        ("PATCH", _item("x")),
        ("DELETE", _item("x")),
        ("GET", f"{_item('x')}/versions"),
    ):
        request = _request(method, path, {"name": "y"} if method == "PATCH" else None)
        _publish(request, who)
        handler = {
            "PATCH": changes.api_artifact_update,
            "DELETE": changes.api_artifact_delete,
            "GET": changes.api_artifact_versions,
        }[method]
        status, body = await _answer(await handler(request))
        assert (status, body["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_each_answer_and_refusal_is_audited_without_content(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens, name="Secret Name")
    library.audit.log_api_access.reset_mock()
    await _patch(_app_call("PATCH", made, store, tokens, {"content": "secret second body"}))
    await _patch(_app_call("PATCH", MISSING, store, tokens, {"name": "x"}))
    await _versions(_app_call("VERSIONS", made, store, tokens))
    library.store.set_publication(made, ArtifactPublication(artifact_id="p", view_url="u"))
    await _delete(_app_call("DELETE", made, store, tokens))
    library.store.clear_publication(made)
    await _delete(_app_call("DELETE", made, store, tokens))
    rows = [c.kwargs for c in library.audit.log_api_access.call_args_list]
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("crew_api.artifacts.update", "allowed", ""),
        ("crew_api.artifacts.update", "denied", "not_found"),
        ("crew_api.artifacts.versions.list", "allowed", ""),
        ("crew_api.artifacts.delete", "denied", "artifact_published"),
        ("crew_api.artifacts.delete", "allowed", ""),
    ]
    assert rows[-1]["resources"] == f"artifact={made}"
    assert rows[-1]["caller"] == f"app:{tokens['grant_id']}"
    text = json.dumps(rows)
    for private in ("Secret Name", "secret second body", SECRET_BODY):
        assert private not in text


@pytest.mark.asyncio
async def test_a_library_that_cannot_be_read_is_503(library, store, clock, monkeypatch) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _made_by(store, tokens)

    def _broken(_slug: str) -> Any:
        raise OSError("disk")

    monkeypatch.setattr(library.store, "list_versions", _broken)
    status, body = await _versions(_app_call("VERSIONS", made, store, tokens))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
