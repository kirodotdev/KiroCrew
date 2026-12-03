"""``PATCH`` and ``DELETE /v1/crew/artifacts/{id}`` and ``GET .../versions``.

The handlers are called with exactly what token auth publishes for a verified app
credential, on a real artifact store in this test's own directory (the fixtures of
``test_crew_api_artifacts``). Which credentials reach a handler at all is held there,
with the other three artifact routes.
"""

from __future__ import annotations

import itertools
import json
from contextlib import asynccontextmanager
from typing import Any

import pytest
import test_crew_api_app_credential as kit
import test_crew_api_artifacts as artifacts_kit
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_crew_api_artifacts import _app_creates, _as_app, _request

from kiro_crew import artifacts as artifacts_mod
from kiro_crew.artifacts import ArtifactPublication
from kiro_crew.dashboard import crew_api_artifact_changes as changes
from kiro_crew.dashboard.handlers import artifacts as dashboard_artifacts

audit, clock, store = kit.audit, kit.clock, kit.store
library = artifacts_kit.library
BOTH = "artifacts:read artifacts:write"
ITEM = "/v1/crew/artifacts/{}"


def _call(
    method: str,
    artifact_id: str,
    body: Any = None,
    *,
    raw: bytes | None = None,
    query: str = "",
    length: bool = True,
) -> web.Request:
    """The request for *method* on *artifact_id*, as the owner would send it."""
    request = _request("GET", "/v1/crew/artifacts")
    data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
    path = ITEM.format(artifact_id) + ("/versions" if method == "VERSIONS" else "") + query
    sent = "GET" if method == "VERSIONS" else method
    headers = {"Content-Length": str(len(data))} if sent == "PATCH" and length else {}
    made = make_mocked_request(
        sent,
        path,
        headers=headers,
        app=request.app,
        match_info={"artifact_id": artifact_id},
    )
    made._read_bytes = data
    made["app"], made["user"] = "", request["user"]
    return made


HANDLERS = {
    "PATCH": changes.api_artifact_update,
    "DELETE": changes.api_artifact_delete,
    "VERSIONS": changes.api_artifact_versions,
}


async def _send(request: web.Request, method: str) -> tuple[int, Any]:
    response = await HANDLERS[method](request)
    assert response.headers["X-Request-Id"].startswith("req_")
    return response.status, json.loads(response.body)


async def _patch(request_id: str, body: Any, who=None, **kw: Any) -> tuple[int, Any]:
    request = _call("PATCH", request_id, body, **kw)
    return await _send(who(request) if who else request, "PATCH")


def _app(store, tokens):
    return lambda request: _as_app(request, store, tokens)


def _tick(scoped: pytest.MonkeyPatch) -> None:
    """Every store timestamp is one microsecond after the last: no two generations tie."""
    ticks = itertools.count(1)
    scoped.setattr(
        artifacts_mod, "_now_iso", lambda: f"2026-01-01T00:00:00.{next(ticks):06d}+00:00"
    )


def _denials(library) -> list[str]:
    rows = [c.kwargs for c in library.audit.log_api_access.call_args_list]
    return [r["error"] for r in rows if r["outcome"] == "denied"]


# ── PATCH ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_changes_its_own_artifact_and_content_is_a_new_version(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    app = _app(store, tokens)
    status, body = await _patch(made["id"], {"content": "second", "name": "Renamed"}, app)
    assert (status, body["name"], body["version"], body["kind"]) == (
        200,
        "Renamed",
        2,
        "text",
    )
    assert "content" not in body
    assert library.store.get(made["id"]).content == "second"
    assert library.store.list_versions(made["id"]) == [1, 2]
    # A change of name, description or tags alone is not a version.
    status, body = await _patch(made["id"], {"description": "d", "tags": ["a"]}, app)
    assert (status, body["version"], body["tags"]) == (200, 2, ["a"])
    assert library.store.list_versions(made["id"]) == [1, 2]


@pytest.mark.asyncio
async def test_a_change_never_moves_an_apps_artifact_to_another_kind(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens, content="")
    page = "<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>"
    status, body = await _patch(made["id"], {"content": page}, _app(store, tokens))
    assert (status, body["kind"]) == (200, "text")
    assert library.store.get_meta(made["id"]).kind == "text"


@pytest.mark.asyncio
async def test_the_owner_changes_any_artifact_of_the_contracts_kinds(library) -> None:
    mine = library.store.create(name="Mine", content="a", kind="markdown")
    theirs = library.store.create(name="Theirs", content="a", kind="text", created_by_grant="g1")
    for art in (mine, theirs):
        status, body = await _patch(art.slug, {"content": "b"})
        assert (status, body["version"]) == (200, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["webapp", "dashboard", "image"])
async def test_a_kind_outside_the_contract_is_not_changed_even_for_the_owner(library, kind) -> None:
    art = library.store.create(name="Other", content="a", kind="markdown")
    meta = library.store.get_meta(art.slug)
    meta.kind = kind
    library.store._write_meta(meta)
    status, body = await _patch(art.slug, {"name": "x"})
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert library.store.get_meta(art.slug).name == "Other"


@pytest.mark.asyncio
async def test_a_change_never_re_detects_the_kind_of_the_owners_blank_artifact(library) -> None:
    art = library.store.create(name="Blank", content="")
    assert library.store.get_meta(art.slug).kind_auto is True
    status, body = await _patch(art.slug, {"content": '{"a": 1}'})
    assert (status, body["kind"]) == (200, art.kind)
    assert library.store.get_meta(art.slug).kind == art.kind


@pytest.mark.asyncio
async def test_a_slug_made_again_since_it_was_judged_is_not_changed(library, monkeypatch) -> None:
    _tick(monkeypatch)
    art = library.store.create(name="Notes", content="first", kind="markdown")
    real = library.store.get_meta

    def judged_then_replaced(slug: str):
        meta = real(slug)
        library.store.delete(slug)
        library.store.create(name="Notes", content="newcomer", kind="markdown")
        return meta

    with monkeypatch.context() as scoped:
        scoped.setattr(library.store, "get_meta", judged_then_replaced)
        status, body = await _patch(art.slug, {"content": "overwritten"})
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert library.store.get(art.slug).content == "newcomer"
    assert library.store.get_meta(art.slug).version == 1


@pytest.mark.asyncio
async def test_an_app_cannot_change_what_its_grant_did_not_create(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, scope=BOTH)
    owners = library.store.create(name="Owner", content="keep", kind="markdown")
    theirs = await _app_creates(store, other)
    answers = []
    for target in (owners.slug, theirs["id"], "app-ffffffffffffffff", "../x", "A B"):
        status, body = await _patch(target, {"content": "x"}, _app(store, tokens))
        answers.append((status, body["error"]["code"], body["error"]["message"]))
    assert set(answers) == {(404, "not_found", "no such artifact")}
    assert library.store.get(owners.slug).content == "keep"
    assert library.store.get(theirs["id"]).content != "x"
    assert library.store.list_versions(owners.slug) == [1]
    assert _denials(library) == ["not_found"] * 5


@pytest.mark.asyncio
async def test_an_app_without_artifacts_write_is_refused_by_the_handler(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope="artifacts:read")
    made = library.store.create(name="Mine", content="keep", kind="text", created_by_grant="x")
    status, body = await _patch(made.slug, {"content": "x"}, _app(store, tokens))
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    status, body = await _send(_app(store, tokens)(_call("DELETE", made.slug)), "DELETE")
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    assert library.store.get(made.slug).content == "keep"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {},
        [],
        {"kind": "html"},
        {"slug": "other"},
        {"name": ""},
        {"name": 3},
        {"content": 3},
        {"description": None},
        {"tags": "a"},
        {"tags": [1]},
        {"name": "x" * 201},
        {"tags": ["t"] * 17},
    ],
)
async def test_a_body_the_contract_does_not_allow_is_400_and_changes_nothing(
    library, store, clock, body
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    status, answer = await _patch(made["id"], body, _app(store, tokens))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    meta = library.store.get_meta(made["id"])
    assert (meta.name, meta.version, meta.kind) == ("Notes", 1, "text")


@pytest.mark.asyncio
async def test_a_body_that_is_not_json_or_has_no_length_is_400(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    status, answer = await _patch(made["id"], None, _app(store, tokens), raw=b"{nope")
    assert (status, answer["error"]["code"]) == (400, "invalid_request")
    request = _app(store, tokens)(_call("PATCH", made["id"], {"name": "x"}, length=False))
    status, answer = await _send(request, "PATCH")
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_content_over_the_limit_is_413_and_changes_nothing(
    library, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    monkeypatch.setattr(changes, "_content_max", lambda: 8)
    status, answer = await _patch(made["id"], {"content": "123456789"}, _app(store, tokens))
    assert (status, answer["error"]["code"]) == (413, "payload_too_large")
    assert library.store.get_meta(made["id"]).version == 1


# ── DELETE ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_deletes_its_own_artifact_with_its_versions(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    await _patch(made["id"], {"content": "two"}, _app(store, tokens))
    status, body = await _send(_app(store, tokens)(_call("DELETE", made["id"])), "DELETE")
    assert (status, body) == (
        200,
        {"id": made["id"], "object": "artifact.deleted", "deleted": True},
    )
    assert not (library.store.root / made["id"]).exists()
    row = library.audit.log_api_access.call_args.kwargs
    assert (row["operation"], row["outcome"]) == (changes.DELETE_OPERATION, "allowed")
    status, body = await _send(_app(store, tokens)(_call("DELETE", made["id"])), "DELETE")
    assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.asyncio
async def test_an_app_cannot_delete_what_its_grant_did_not_create(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    other = kit._grant(store, clock, scope=BOTH)
    owners = library.store.create(name="Owner", content="keep", kind="markdown")
    theirs = await _app_creates(store, other)
    for target in (owners.slug, theirs["id"], "app-ffffffffffffffff", "../x"):
        status, body = await _send(_app(store, tokens)(_call("DELETE", target)), "DELETE")
        assert (status, body["error"]["code"]) == (404, "not_found")
    assert sorted(a.slug for a in library.store.list()) == sorted([owners.slug, theirs["id"]])
    assert _denials(library) == ["not_found"] * 4


@pytest.mark.asyncio
async def test_a_published_artifact_is_not_deleted(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    library.store.set_publication(
        made["id"],
        ArtifactPublication(artifact_id="EXT1", view_url="https://x/1", provider="p"),
    )
    for who in (_app(store, tokens), None):
        request = _call("DELETE", made["id"])
        status, body = await _send(who(request) if who else request, "DELETE")
        assert (status, body["error"]["code"]) == (409, "artifact_published")
        assert body["error"]["type"] == "conflict_error"
    assert library.store.get_meta(made["id"]).publication is not None
    assert _denials(library) == ["artifact_published"] * 2


@pytest.mark.asyncio
async def test_a_slug_made_again_since_it_was_judged_is_not_deleted(library, monkeypatch) -> None:
    _tick(monkeypatch)
    art = library.store.create(name="Notes", content="first", kind="markdown")
    real = library.store.get_meta

    def judged_then_replaced(slug: str):
        meta = real(slug)
        library.store.delete(slug)
        library.store.create(name="Notes", content="newcomer", kind="markdown")
        return meta

    with monkeypatch.context() as scoped:
        scoped.setattr(library.store, "get_meta", judged_then_replaced)
        status, body = await _send(_call("DELETE", art.slug), "DELETE")
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert library.store.get(art.slug).content == "newcomer"


@pytest.mark.asyncio
async def test_the_owner_deletes_an_artifact_of_the_contracts_kinds(library) -> None:
    art = library.store.create(name="Mine", content="a", kind="markdown")
    status, body = await _send(_call("DELETE", art.slug), "DELETE")
    assert (status, body["deleted"]) == (200, True)
    assert library.store.list() == []


# ── versions ─────────────────────────────────────────────────────────────────


async def _three_versions(library, store, clock) -> tuple[Any, str]:
    tokens = kit._grant(store, clock, scope=BOTH)
    made = await _app_creates(store, tokens)
    for text in ("two", "three"):
        await _patch(made["id"], {"content": text}, _app(store, tokens))
    return tokens, made["id"]


@pytest.mark.asyncio
async def test_an_app_lists_the_versions_of_its_own_artifact_newest_first(
    library, store, clock
) -> None:
    tokens, art_id = await _three_versions(library, store, clock)
    status, body = await _send(_app(store, tokens)(_call("VERSIONS", art_id)), "VERSIONS")
    assert status == 200
    assert [row["version"] for row in body["data"]] == [3, 2, 1]
    assert all(isinstance(row["created_at"], int) and row["created_at"] > 0 for row in body["data"])
    assert all("content" not in row for row in body["data"])
    assert (body["object"], body["first_id"], body["last_id"], body["has_more"]) == (
        "list",
        "3",
        "1",
        False,
    )


@pytest.mark.asyncio
async def test_the_versions_are_paged_with_after_and_limit(library, store, clock) -> None:
    tokens, art_id = await _three_versions(library, store, clock)
    app = _app(store, tokens)
    status, body = await _send(app(_call("VERSIONS", art_id, query="?limit=2")), "VERSIONS")
    assert ([r["version"] for r in body["data"]], body["has_more"]) == ([3, 2], True)
    status, body = await _send(app(_call("VERSIONS", art_id, query="?after=2")), "VERSIONS")
    assert ([r["version"] for r in body["data"]], body["has_more"]) == ([1], False)
    for query in ("?after=9", "?after=x", "?limit=0"):
        status, body = await _send(app(_call("VERSIONS", art_id, query=query)), "VERSIONS")
        assert (status, body["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_an_app_lists_no_versions_of_what_its_grant_did_not_create(
    library, store, clock
) -> None:
    tokens = kit._grant(store, clock, scope=BOTH)
    owners = library.store.create(name="Owner", content="keep", kind="markdown")
    for target in (owners.slug, "app-ffffffffffffffff", "../x"):
        status, body = await _send(_app(store, tokens)(_call("VERSIONS", target)), "VERSIONS")
        assert (status, body["error"]["code"]) == (404, "not_found")
    # The owner lists the versions of the same artifact.
    status, body = await _send(_call("VERSIONS", owners.slug), "VERSIONS")
    assert (status, [r["version"] for r in body["data"]]) == (200, [1])


@pytest.mark.asyncio
async def test_an_app_without_artifacts_read_lists_no_versions(library, store, clock) -> None:
    tokens = kit._grant(store, clock, scope="artifacts:write")
    made = await _app_creates(store, tokens)
    status, body = await _send(_app(store, tokens)(_call("VERSIONS", made["id"])), "VERSIONS")
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")


@pytest.mark.asyncio
async def test_a_later_comment_or_impression_does_not_redate_a_version(
    library, store, clock
) -> None:
    tokens, art_id = await _three_versions(library, store, clock)
    before = await _send(_app(store, tokens)(_call("VERSIONS", art_id)), "VERSIONS")
    meta = library.store.get_meta(art_id)
    for kind in ("referenced", "comment"):
        library.store._append_event(meta, type=kind, by="user", version=2)
    meta.events[-1]["ts"] = meta.events[-2]["ts"] = "2999-01-01T00:00:00+00:00"
    library.store._write_meta(meta)
    after = await _send(_app(store, tokens)(_call("VERSIONS", art_id)), "VERSIONS")
    assert after == before


@pytest.mark.asyncio
async def test_a_delete_holds_the_publication_guard_of_its_artifact(library, monkeypatch) -> None:
    held: list[str] = []
    real = changes.publish_sync.publication_guard

    @asynccontextmanager
    async def watching(slug: str):
        async with real(slug):
            held.append(slug)
            yield

    art = library.store.create(name="Mine", content="a", kind="markdown")
    with monkeypatch.context() as scoped:
        scoped.setattr(changes.publish_sync, "publication_guard", watching)
        status, _ = await _send(_call("DELETE", art.slug), "DELETE")
    assert (status, held) == (200, [art.slug])


def _watched(request: web.Request) -> list[tuple]:
    sent: list[tuple] = []
    request.app["state"].push_artifact_update = lambda *a, **kw: sent.append((a, kw))
    return sent


@pytest.mark.asyncio
async def test_open_views_are_told_of_a_content_change_and_of_a_delete(library) -> None:
    art = library.store.create(name="Mine", content="a", kind="markdown")
    request = _call("PATCH", art.slug, {"name": "Renamed"})
    sent = _watched(request)
    assert (await _send(request, "PATCH"))[0] == 200
    assert sent == []  # a rename moves no content
    request = _call("PATCH", art.slug, {"content": "b"})
    sent = _watched(request)
    assert (await _send(request, "PATCH"))[0] == 200
    assert sent == [((art.slug, 2), {"deleted": False})]
    request = _call("DELETE", art.slug)
    sent = _watched(request)
    assert (await _send(request, "DELETE"))[0] == 200
    assert sent == [((art.slug, 2), {"deleted": True})]


@pytest.mark.asyncio
@pytest.mark.parametrize("denied", [None, "governance"])
async def test_a_published_copy_that_syncs_gets_the_new_version_unless_governance_denies(
    library, monkeypatch, denied
) -> None:
    art = library.store.create(name="Mine", content="a", kind="markdown")
    library.store.set_publication(
        art.slug,
        ArtifactPublication(
            artifact_id="EXT1", view_url="https://x/1", provider="p", auto_sync=True
        ),
    )
    pushed: list[str] = []

    async def push(slug: str) -> None:
        pushed.append(slug)

    with monkeypatch.context() as scoped:
        scoped.setattr(changes.publish_sync, "push_version_by_slug", push)
        scoped.setattr(dashboard_artifacts, "_publish_governance_denied", lambda r, p: denied)
        assert (await _patch(art.slug, {"name": "Renamed"}))[0] == 200
        assert pushed == []
        assert (await _patch(art.slug, {"content": "b"}))[0] == 200
    assert pushed == ([art.slug] if denied is None else [])
