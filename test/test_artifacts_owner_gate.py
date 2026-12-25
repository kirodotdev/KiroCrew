"""Owner gate on the state-changing artifact routes.

A signed-in dashboard subject who is not the owner (``app == ""``, ``user !=
owner_id``) gets the shared 403 ``owner_only`` from every artifact write route,
before the body is read or the store is touched. The owner, the loopback
internal-secret transport the agent ``artifact_*`` tools use (``internal_auth``
set, ``app`` absent) and app tokens keep working as before.

The three remote-artifact reads (browse, detail, comments) take the same gate:
they answer with the host's provider sign-in, so the refusal comes before the
registry, the comment cache or the provider is asked.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew import publish_provider
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers import artifacts as handlers
from kiro_crew.dashboard.handlers.artifacts_parts import remote_artifacts
from kiro_crew.dashboard.handlers.source_providers import STALE_OWNER_SESSION_CODE
from kiro_crew.publish_provider import Capability, RemoteComment
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    SSM_GUEST_REQUEST_KEY,
    SSM_REQUEST_KEY,
    ActorContext,
    SsmGuest,
    Transport,
)
from kiro_crew.shared_crew.identity import ssm_principal

OWNER = "U_OWNER_0001"
NON_OWNER = "U_ALLOWLISTED_CHANNEL_USER"
INVITE = "b0ae764d1587"

#: Every artifact route that changes state. Each one must refuse a non-owner.
WRITE_ROUTES = [
    "api_artifacts_create",
    "api_artifact_update",
    "api_artifact_delete",
    "api_artifact_settle_blank",
    "api_artifact_record_event",
    "api_artifact_publish",
    "api_artifact_unpublish",
    "api_artifact_refresh_sharing",
    "api_artifact_reprobe_notice",
    "api_artifact_update_sharing",
    "api_artifact_relocate",
    "api_artifact_pull_latest",
    "api_artifact_overwrite_remote",
    "api_artifact_materialize",
    "api_artifact_folder_create",
    "api_artifact_folder_update",
    "api_artifact_folder_delete",
    "api_artifact_set_folder",
    "api_artifact_set_pinned",
    "api_artifact_post_comment",
    "api_artifact_edit_comment",
    "api_artifact_reply_comment",
    "api_artifact_mark_review",
    "api_artifact_resolve_comment",
    "api_artifact_reopen_comment",
    "api_artifact_delete_comment",
    "api_remote_artifacts_clone",
    "api_remote_artifacts_fork",
    "api_remote_artifact_post_comment",
    "api_remote_artifact_reply_comment",
    "api_remote_artifact_mark_review",
    "api_remote_artifact_delete_comment",
]

#: The remote-artifact reads. Each one answers with the host's provider sign-in.
READ_ROUTES = [
    "api_remote_artifacts_browse",
    "api_remote_artifact_get",
    "api_remote_artifact_comments",
]
REMOTE_MATCH = {"provider": "fakedocs", "external_id": "doc1"}


class _Req(dict):
    """aiohttp-request stand-in: dict items carry the auth middleware's claims."""


def _request(claims: dict, *, body: dict | None = None, match: dict | None = None) -> _Req:
    req = _Req(claims)
    req.headers = {}  # no X-Session-Key: not an incognito/guest session
    req.match_info = match or {}
    req.query = {}
    req.rel_url = SimpleNamespace(query={})
    attach_json_body(req, json.dumps(body or {}).encode())
    req.json = AsyncMock(return_value=body or {})
    req.remote = "127.0.0.1"
    state = MagicMock()
    state.owner_id = OWNER
    state.get_slot.return_value = None
    req.app = {"state": state}
    return req


def _owner(**kw) -> _Req:
    return _request({"user": OWNER, "app": ""}, **kw)


def _non_owner(**kw) -> _Req:
    return _request({"user": NON_OWNER, "app": ""}, **kw)


def _agent_tool(**kw) -> _Req:
    """The internal-secret transport: ``internal_auth`` set, ``app`` left absent."""
    return _request({"user": "kiro-cli", "internal_auth": True}, **kw)


def _app_token(**kw) -> _Req:
    return _request({"user": "app:helper", "app": "helper"}, **kw)


def _stale_owner(**kw) -> _Req:
    """The owner on a session signed before an owner id was configured."""
    return _request({"user": "local-app", "app": ""}, **kw)


def _teammate(**kw) -> _Req:
    """A Shared Crew teammate: the claims the SSM gate publishes for an invite."""
    actor = ActorContext(
        principal=ssm_principal(INVITE, "Sam"), request_id="req", transport=Transport.HTTP
    )
    claims = {
        "user": f"ssm:{INVITE}",
        "app": "",
        "is_dashboard_user": True,
        SSM_REQUEST_KEY: True,
        SSM_GUEST_REQUEST_KEY: SsmGuest(invite_id=INVITE, alias="Sam"),
        ACTOR_REQUEST_KEY: actor,
    }
    return _request(claims, **kw)


#: Every caller the gate admits, by the name the test ids show.
ADMITTED = {
    "owner": _owner,
    "teammate": _teammate,
    "agent_tool": _agent_tool,
    "app_token": _app_token,
}


class _OwnerDocs:
    """A publish provider holding one document of the owner's; records each call."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def capabilities(self) -> set[Capability]:
        return {Capability.CONTENT_PULL, Capability.COMMENTS_READ}

    async def list_remote(self, **_kw) -> dict:
        self.calls.append("list_remote")
        rows = [{"external_id": "doc1", "title": "Owner private plan"}]
        return {"artifacts": rows, "next_page_token": None}

    async def fetch_content(self, **_kw) -> dict:
        self.calls.append("fetch_content")
        return {"content": "OWNER-ONLY BODY TEXT", "content_type": "text/markdown"}

    async def fetch_comments(self, **_kw) -> list[RemoteComment]:
        self.calls.append("fetch_comments")
        return [RemoteComment(remote_id="c1", thread_id="c1", author="owner", body="OWNER NOTE")]


@pytest.fixture
def no_provider():
    """The public build's registry: empty, with a cold remote comment cache."""
    factories = dict(publish_provider._FACTORIES)
    instances = dict(publish_provider._INSTANCES)
    publish_provider._FACTORIES.clear()
    publish_provider._INSTANCES.clear()
    remote_artifacts._remote_comment_cache.clear()
    yield
    publish_provider._FACTORIES.clear()
    publish_provider._FACTORIES.update(factories)
    publish_provider._INSTANCES.clear()
    publish_provider._INSTANCES.update(instances)
    remote_artifacts._remote_comment_cache.clear()


@pytest.fixture
def owner_docs(no_provider) -> _OwnerDocs:
    """A build that registers a provider the owner is signed in to."""
    docs = _OwnerDocs()
    publish_provider.register_provider(REMOTE_MATCH["provider"], lambda: docs)
    return docs


@pytest.fixture
def shared_crew_on(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")


def _tree(root: Path) -> dict[str, tuple[int, int]]:
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> ArtifactStore:
    s = ArtifactStore(root=tmp_path / "artifacts")
    monkeypatch.setattr(art_mod, "_default_store", s)
    return s


@pytest.mark.asyncio
@pytest.mark.parametrize("route", WRITE_ROUTES)
async def test_non_owner_is_refused_before_any_effect(route: str, store, tmp_path) -> None:
    art = store.create(name="owner doc", content="owner content", kind="markdown")
    before = _tree(tmp_path)
    req = _non_owner(
        body={"name": "x", "content": "y", "folder": "f", "pinned": True},
        match={
            "slug": art.slug,
            "id": "f1",
            "comment_id": "c1",
            "provider": "p",
            "external_id": "e1",
        },
    )
    resp = await getattr(handlers, route)(req)
    assert resp.status == 403
    assert json.loads(resp.body)["code"] == "owner_only"
    req.read.assert_not_awaited()
    req.json.assert_not_awaited()
    assert _tree(tmp_path) == before


@pytest.mark.asyncio
async def test_owner_create_and_delete_still_work(store) -> None:
    resp = await handlers.api_artifacts_create(
        _owner(body={"name": "mine", "content": "hello", "kind": "markdown"})
    )
    assert resp.status == 201
    slug = json.loads(resp.body)["slug"]
    resp = await handlers.api_artifact_update(
        _owner(body={"name": "renamed"}, match={"slug": slug})
    )
    assert resp.status == 200
    resp = await handlers.api_artifact_delete(_owner(match={"slug": slug}))
    assert resp.status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [_agent_tool, _app_token], ids=["agent_tool", "app_token"])
async def test_agent_tools_and_app_tokens_are_unchanged(caller, store) -> None:
    resp = await handlers.api_artifacts_create(
        caller(body={"name": "made", "content": "hello", "kind": "markdown"})
    )
    assert resp.status == 201
    slug = json.loads(resp.body)["slug"]
    resp = await handlers.api_artifact_delete(caller(match={"slug": slug}))
    assert resp.status == 200
    with pytest.raises(art_mod.ArtifactNotFoundError):
        store.get(slug)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", READ_ROUTES)
async def test_non_owner_remote_read_is_refused_before_the_provider(
    route: str, owner_docs: _OwnerDocs, store
) -> None:
    resp = await getattr(handlers, route)(_non_owner(match=dict(REMOTE_MATCH)))
    assert resp.status == 403
    assert json.loads(resp.body)["code"] == "owner_only"
    assert owner_docs.calls == []


@pytest.mark.asyncio
async def test_non_owner_is_refused_the_cached_remote_comments(owner_docs: _OwnerDocs) -> None:
    """The comment cache is filled by the owner's read and is not a way round the gate."""
    resp = await handlers.api_remote_artifact_comments(_owner(match=dict(REMOTE_MATCH)))
    assert "OWNER NOTE" in resp.body.decode()
    assert remote_artifacts._remote_comment_cache

    resp = await handlers.api_remote_artifact_comments(_non_owner(match=dict(REMOTE_MATCH)))
    assert resp.status == 403
    assert json.loads(resp.body)["code"] == "owner_only"
    assert owner_docs.calls == ["fetch_comments"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", READ_ROUTES)
async def test_stale_owner_session_is_told_to_sign_in_again(
    route: str, owner_docs: _OwnerDocs
) -> None:
    resp = await getattr(handlers, route)(_stale_owner(match=dict(REMOTE_MATCH)))
    assert resp.status == 401
    assert json.loads(resp.body)["code"] == STALE_OWNER_SESSION_CODE
    assert owner_docs.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ADMITTED)
@pytest.mark.parametrize(
    ("route", "call", "shown"),
    [
        ("api_remote_artifacts_browse", "list_remote", "Owner private plan"),
        ("api_remote_artifact_get", "fetch_content", "OWNER-ONLY BODY TEXT"),
        ("api_remote_artifact_comments", "fetch_comments", "OWNER NOTE"),
    ],
)
async def test_admitted_callers_still_read_the_provider(
    route: str, call: str, shown: str, caller: str, owner_docs: _OwnerDocs, store, shared_crew_on
) -> None:
    resp = await getattr(handlers, route)(ADMITTED[caller](match=dict(REMOTE_MATCH)))
    assert resp.status == 200
    assert shown in resp.body.decode()
    assert owner_docs.calls == [call]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ADMITTED)
async def test_admitted_callers_get_the_public_build_answers(
    caller: str, no_provider, shared_crew_on
) -> None:
    """No provider is registered on the public build: 404, and comments degrade as before."""
    make = ADMITTED[caller]
    resp = await handlers.api_remote_artifacts_browse(make(match=dict(REMOTE_MATCH)))
    assert resp.status == 404
    resp = await handlers.api_remote_artifact_get(make(match=dict(REMOTE_MATCH)))
    assert resp.status == 404
    resp = await handlers.api_remote_artifact_comments(make(match=dict(REMOTE_MATCH)))
    assert resp.status == 200
    assert json.loads(resp.body)["comments"] == []
    assert json.loads(resp.body)["remote_sync_error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", READ_ROUTES)
async def test_non_owner_remote_read_is_refused_on_the_public_build(
    route: str, no_provider
) -> None:
    resp = await getattr(handlers, route)(_non_owner(match=dict(REMOTE_MATCH)))
    assert resp.status == 403
    assert json.loads(resp.body)["code"] == "owner_only"
