"""Tests for the LOCAL artifact comment HTTP handlers.

Covers post / reply / mark-review / resolve / reopen / delete and the GET list
for artifacts WITHOUT a publication (so the provider fetch-on-view path is
skipped and the tests stay hermetic — provider sync is covered separately in
test_remote_artifact_comments.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers import artifacts as h
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> ArtifactStore:
    s = ArtifactStore(root=tmp_path / "artifacts")
    s.create(name="Doc", content="# Hello\n\nsome body text", slug="doc", kind="markdown")
    monkeypatch.setattr(art_mod, "_default_store", s)
    return s


@pytest.fixture(autouse=True)
def not_restricted(monkeypatch):
    monkeypatch.setattr(
        h,
        "_is_restricted_session",
        lambda state, request: bool(getattr(request, "_restricted", False)),
    )


def _req(
    *, body: dict | None = None, match: dict | None = None, restricted: bool = False
) -> MagicMock:
    r = MagicMock()
    r.headers = {"X-Session-Key": "dashboard:test"}
    r.match_info = match or {}
    r.query = {}
    r._restricted = restricted
    attach_json_body(r, json.dumps(body).encode() if isinstance(body, dict) else b"")
    r.app = {"state": MagicMock()}
    return r


def _j(resp) -> dict:
    return json.loads(resp.body)


async def _post(slug: str, **body) -> dict:
    resp = await h.api_artifact_post_comment(_req(body=body, match={"slug": slug}))
    assert resp.status == 201, _j(resp)
    return _j(resp)["comment"]


class TestPostComment:
    @pytest.mark.asyncio
    async def test_restricted_session_403(self, store):
        resp = await h.api_artifact_post_comment(
            _req(body={"text": "hi"}, match={"slug": "doc"}, restricted=True)
        )
        assert resp.status == 403

    @pytest.mark.asyncio
    async def test_empty_text_400(self, store):
        resp = await h.api_artifact_post_comment(_req(body={"text": "   "}, match={"slug": "doc"}))
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_unknown_artifact_404(self, store):
        resp = await h.api_artifact_post_comment(_req(body={"text": "hi"}, match={"slug": "nope"}))
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_post_anchored_persists(self, store):
        cmt = await _post(
            "doc",
            text="needs work",
            scope="private",
            anchor={"quote": "some body text", "start_offset": 9, "end_offset": 23},
        )
        stored = store.list_comments("doc")
        assert len(stored) == 1
        assert stored[0].id == cmt["id"]
        assert stored[0].body == "needs work"
        assert stored[0].anchor_quote == "some body text"
        assert stored[0].author  # defaulted to the dashboard user alias


_BAD_ANCHOR_INTS = [
    {"start_offset": "9", "end_offset": 23},
    {"start_offset": 9.0, "end_offset": 23},
    {"start_offset": True, "end_offset": 23},
    {"start_offset": -1, "end_offset": 23},
    {"start_offset": 9, "end_offset": 2**31},
    {"start_offset": 23, "end_offset": 9},
    {"start_offset": 9, "end_offset": 23, "version_number": 0},
    {"start_offset": 9, "end_offset": 23, "version_number": "2"},
    {"start_offset": 9, "end_offset": 23, "version_number": False},
    {"start_offset": 9, "end_offset": [23]},
]


class TestPostCommentAnchorInts:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("ints", _BAD_ANCHOR_INTS)
    async def test_bad_anchor_int_400_and_nothing_stored(self, store, ints):
        anchor = {"quote": "some body text", **ints}
        resp = await h.api_artifact_post_comment(
            _req(body={"text": "x", "anchor": anchor}, match={"slug": "doc"})
        )
        assert resp.status == 400
        assert _j(resp)["error"].startswith("anchor.")
        assert store.list_comments("doc") == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "ints",
        [
            {},
            {"start_offset": None, "end_offset": None, "version_number": None},
            {"start_offset": 0, "end_offset": 0, "version_number": 1},
            {"start_offset": 9, "end_offset": 23, "version_number": 2**31 - 1},
        ],
    )
    async def test_valid_anchor_ints_stored_as_given(self, store, ints):
        await _post("doc", text="x", anchor={"quote": "some body text", **ints})
        (stored,) = store.list_comments("doc")
        assert stored.anchor_start_offset == ints.get("start_offset")
        assert stored.anchor_end_offset == ints.get("end_offset")
        assert stored.anchor_version == ints.get("version_number")


class TestReplyComment:
    @pytest.mark.asyncio
    async def test_reply_persists_thread(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_reply_comment(
            _req(body={"text": "a reply"}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 201
        stored = store.list_comments("doc")
        reply = next(c for c in stored if c.parent_id == root["id"])
        assert reply.body == "a reply"
        assert reply.thread_id == root["id"]

    @pytest.mark.asyncio
    async def test_reply_parent_not_found_404(self, store):
        resp = await h.api_artifact_reply_comment(
            _req(body={"text": "x"}, match={"slug": "doc", "comment_id": "missing"})
        )
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_reply_empty_text_400(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_reply_comment(
            _req(body={"text": ""}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 400


class TestStatusTransitions:
    @pytest.mark.asyncio
    async def test_mark_review(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_mark_review(
            _req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200
        assert _j(resp)["status"] == "review"
        assert store.list_comments("doc")[0].status == "review"

    @pytest.mark.asyncio
    async def test_resolve_then_reopen(self, store):
        root = await _post("doc", text="root")
        rresp = await h.api_artifact_resolve_comment(
            _req(body={}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert rresp.status == 200
        assert store.list_comments("doc")[0].status == "resolved"
        oresp = await h.api_artifact_reopen_comment(
            _req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert oresp.status == 200
        assert store.list_comments("doc")[0].status == "open"

    @pytest.mark.asyncio
    async def test_agent_cannot_resolve_403(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_resolve_comment(
            _req(body={"is_agent": True}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 403
        # status unchanged
        assert store.list_comments("doc")[0].status == "open"

    @pytest.mark.asyncio
    async def test_resolve_missing_404(self, store):
        resp = await h.api_artifact_resolve_comment(
            _req(body={}, match={"slug": "doc", "comment_id": "nope"})
        )
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_reopen_missing_404(self, store):
        resp = await h.api_artifact_reopen_comment(
            _req(match={"slug": "doc", "comment_id": "nope"})
        )
        assert resp.status == 404


class TestDeleteAndList:
    @pytest.mark.asyncio
    async def test_delete_removes(self, store):
        root = await _post("doc", text="bye")
        resp = await h.api_artifact_delete_comment(
            _req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200
        assert _j(resp)["deleted"] is True
        assert store.list_comments("doc") == []

    @pytest.mark.asyncio
    async def test_delete_missing_404(self, store):
        resp = await h.api_artifact_delete_comment(
            _req(match={"slug": "doc", "comment_id": "nope"})
        )
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_get_lists_comments_no_publication(self, store):
        await _post(
            "doc", text="first", anchor={"quote": "Hello", "start_offset": 2, "end_offset": 7}
        )
        await _post("doc", text="second")
        resp = await h.api_artifact_comments(_req(match={"slug": "doc"}))
        body = _j(resp)
        assert resp.status == 200
        assert body["remote_sync_error"] is None
        assert len(body["comments"]) == 2
        assert any(c.get("anchor") for c in body["comments"])

    @pytest.mark.asyncio
    async def test_get_anchor_includes_prefix_suffix(self, store):
        # Regression: the local GET serializer must echo prefix/suffix so the
        # markdown overlay can disambiguate a repeated quote — rangesForAnchor
        # matches on quote+prefix+suffix and ignores the offsets. Without these
        # a comment on a later occurrence highlights the first match. Must match
        # the remote serializer (_serialize_remote_comment).
        await _post(
            "doc",
            text="anchored",
            anchor={
                "quote": "body",
                "prefix": "some ",
                "suffix": " text",
                "start_offset": 14,
                "end_offset": 18,
            },
        )
        resp = await h.api_artifact_comments(_req(match={"slug": "doc"}))
        anchored = next(c for c in _j(resp)["comments"] if c.get("anchor"))
        assert anchored["anchor"]["quote"] == "body"
        assert anchored["anchor"]["prefix"] == "some "
        assert anchored["anchor"]["suffix"] == " text"

    @pytest.mark.asyncio
    async def test_get_unknown_artifact_404(self, store):
        resp = await h.api_artifact_comments(_req(match={"slug": "nope"}))
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_get_restricted_session_403(self, store):
        resp = await h.api_artifact_comments(_req(match={"slug": "doc"}, restricted=True))
        assert resp.status == 403


class TestEditComment:
    @pytest.mark.asyncio
    async def test_edit_updates_body_local(self, store):
        root = await _post("doc", text="original")
        resp = await h.api_artifact_edit_comment(
            _req(body={"text": "edited body"}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200, _j(resp)
        # No publication → the edit stays local, never touches a provider.
        assert _j(resp)["comment"]["remote_synced"] is False
        stored = store.list_comments("doc")[0]
        assert stored.body == "edited body"

    @pytest.mark.asyncio
    async def test_edit_stores_agent_body_verbatim_no_emoji(self, store):
        # Agent provenance is the structured is_agent flag, not a body prefix —
        # an edit stores the new body verbatim, never stamping an emoji into it
        # (the dashboard renders a lucide Bot icon from is_agent per AGENTS.md).
        resp = await h.api_artifact_post_comment(
            _agent_req(body={"text": "original"}, match={"slug": "doc"})
        )
        assert resp.status == 201, _j(resp)
        root = _j(resp)["comment"]
        resp = await h.api_artifact_edit_comment(
            _req(body={"text": "corrected"}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200, _j(resp)
        stored = store.list_comments("doc")[0]
        assert stored.body == "corrected"
        assert stored.is_agent is True
        assert "\U0001f916" not in stored.body

    @pytest.mark.asyncio
    async def test_edit_empty_text_400(self, store):
        root = await _post("doc", text="original")
        resp = await h.api_artifact_edit_comment(
            _req(body={"text": "   "}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_edit_missing_404(self, store):
        resp = await h.api_artifact_edit_comment(
            _req(body={"text": "x"}, match={"slug": "doc", "comment_id": "nope"})
        )
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_edit_restricted_session_403(self, store):
        root = await _post("doc", text="original")
        resp = await h.api_artifact_edit_comment(
            _req(
                body={"text": "x"}, match={"slug": "doc", "comment_id": root["id"]}, restricted=True
            )
        )
        assert resp.status == 403

    @pytest.mark.asyncio
    async def test_edit_pushes_in_place_for_liveprov_origin(self, store, monkeypatch):
        from kiro_crew.artifacts import ArtifactComment
        from kiro_crew.publish_provider import Capability

        # A comment that was shared to a live provider — origin carries the remote id.
        store.add_comment(
            "doc",
            ArtifactComment(
                id="cx",
                origin="liveprov:5",
                provider="liveprov",
                scope="shared",
                author="alice",
                body="orig",
                thread_id="cx",
                target_provider="liveprov",
                target_external_id="D1",
            ),
        )
        edit = AsyncMock()
        prov = MagicMock()
        prov.capabilities.return_value = {Capability.COMMENTS_EDIT}
        prov.edit_comment = edit
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.artifacts.get_provider", lambda name: prov
        )

        resp = await h.api_artifact_edit_comment(
            _req(body={"text": "fixed"}, match={"slug": "doc", "comment_id": "cx"})
        )
        assert resp.status == 200, _j(resp)
        assert _j(resp)["comment"]["remote_synced"] is True
        edit.assert_awaited_once()
        assert edit.await_args.kwargs["remote_id"] == "5"
        assert edit.await_args.kwargs["body"] == "fixed"
        assert next(c for c in store.list_comments("doc") if c.id == "cx").body == "fixed"

    @pytest.mark.asyncio
    async def test_edit_stays_local_when_provider_lacks_edit_capability(self, store, monkeypatch):
        from kiro_crew.artifacts import ArtifactComment

        # A mirror provider-origin comment: provider has no COMMENTS_EDIT → local-only.
        store.add_comment(
            "doc",
            ArtifactComment(
                id="ca",
                origin="mirrorprov:9",
                provider="mirrorprov",
                scope="shared",
                author="alice",
                body="orig",
                thread_id="ca",
                target_provider="mirrorprov",
                target_external_id="X9",
            ),
        )
        prov = MagicMock()
        prov.capabilities.return_value = set()  # no COMMENTS_EDIT
        prov.edit_comment = AsyncMock()
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.artifacts.get_provider", lambda name: prov
        )

        resp = await h.api_artifact_edit_comment(
            _req(body={"text": "fixed"}, match={"slug": "doc", "comment_id": "ca"})
        )
        assert resp.status == 200, _j(resp)
        assert _j(resp)["comment"]["remote_synced"] is False
        prov.edit_comment.assert_not_awaited()
        assert next(c for c in store.list_comments("doc") if c.id == "ca").body == "fixed"

    @pytest.mark.asyncio
    async def test_edit_gated_by_publish_governance(self, store, monkeypatch):
        # A shared-comment edit is outbound egress and
        # must pass the same capabilities.publish gate as artifact publish. A
        # policy that DENIES the destination keeps the edit LOCAL (remote_synced
        # False) even though the provider supports COMMENTS_EDIT.
        import dataclasses

        from kiro_crew.artifacts import ArtifactComment
        from kiro_crew.platform import context as ctx_mod
        from kiro_crew.platform.bootstrap import build_default_context
        from kiro_crew.platform.governance import parse_policy
        from kiro_crew.publish_provider import Capability

        store.add_comment(
            "doc",
            ArtifactComment(
                id="cg",
                origin="liveprov:5",
                provider="liveprov",
                scope="shared",
                author="alice",
                body="orig",
                thread_id="cg",
                target_provider="liveprov",
                target_external_id="D1",
            ),
        )
        prov = MagicMock()
        prov.capabilities.return_value = {Capability.COMMENTS_EDIT}
        prov.edit_comment = AsyncMock()
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.artifacts.get_provider", lambda name: prov
        )
        # Ceiling: publish enabled, but destinations allow only "mirrorprov".
        from kiro_crew.config.loader import KiroCrewConfig

        base = build_default_context(KiroCrewConfig.load())
        ceiling = parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {
                    "publish": {
                        "enabled": True,
                        "scopes": {"destinations": {"mode": "allow", "allow": ["mirrorprov"]}},
                    }
                },
            }
        )
        ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))
        try:
            resp = await h.api_artifact_edit_comment(
                _req(body={"text": "fixed"}, match={"slug": "doc", "comment_id": "cg"})
            )
            assert resp.status == 200, _j(resp)
            # Denied destination → edit stays local, provider never called.
            assert _j(resp)["comment"]["remote_synced"] is False
            prov.edit_comment.assert_not_awaited()
            # Local store still updated (the edit isn't lost, just not pushed).
            assert next(c for c in store.list_comments("doc") if c.id == "cg").body == "fixed"
        finally:
            ctx_mod.reset_context()


def _agent_req(*, body: dict | None = None, match: dict | None = None) -> MagicMock:
    """A request whose actor infers as agent: MCP calls carry X-Internal-Secret
    (validated by upstream middleware) — the handlers key off the header, never
    a spoofable body flag."""
    r = _req(body=body, match=match)
    r.headers = {"X-Session-Key": "slot-abc", "X-Internal-Secret": "s3cret"}
    return r


class TestAgentDeleteComment:
    """Agent disposition contract on DELETE: header-inferred actor,
    required reason, provider-origin refusal, and the activity-feed trail."""

    @pytest.mark.asyncio
    async def test_agent_delete_local_with_reason_succeeds(self, store):
        root = await _post("doc", text="delete this line")
        resp = await h.api_artifact_delete_comment(
            _agent_req(
                body={"reason": "applied in v2: line removed"},
                match={"slug": "doc", "comment_id": root["id"]},
            )
        )
        assert resp.status == 200, _j(resp)
        assert store.list_comments("doc") == []
        # Activity feed carries the trail: action, snippet, reason, agent actor.
        ev = store.get("doc").events[-1]
        assert ev["type"] == "comment"
        assert ev["by"] == "agent"
        assert ev["session_id"] == "slot-abc"
        assert ev["metadata"]["action"] == "deleted"
        assert "delete this line" in ev["metadata"]["comment_snippet"]
        assert ev["metadata"]["reason"] == "applied in v2: line removed"

    @pytest.mark.asyncio
    async def test_agent_delete_without_reason_400(self, store):
        root = await _post("doc", text="keep me honest")
        resp = await h.api_artifact_delete_comment(
            _agent_req(body={}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 400
        assert len(store.list_comments("doc")) == 1  # untouched

    @pytest.mark.asyncio
    async def test_agent_delete_provider_origin_403(self, store):
        from kiro_crew.artifacts import ArtifactComment

        store.add_comment(
            "doc",
            ArtifactComment(
                id="pr1",
                origin="mirrorprov:7",
                provider="mirrorprov",
                scope="shared",
                author="alice",
                body="provider comment",
                thread_id="pr1",
                target_provider="mirrorprov",
                target_external_id="X7",
            ),
        )
        resp = await h.api_artifact_delete_comment(
            _agent_req(
                body={"reason": "applied"},
                match={"slug": "doc", "comment_id": "pr1"},
            )
        )
        assert resp.status == 403
        assert "mark_review" in _j(resp)["error"]
        assert len(store.list_comments("doc")) == 1  # untouched

    @pytest.mark.asyncio
    async def test_human_delete_unchanged_no_reason_required(self, store):
        root = await _post("doc", text="human cleanup")
        resp = await h.api_artifact_delete_comment(
            _req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200
        assert store.list_comments("doc") == []
        ev = store.get("doc").events[-1]
        assert ev["metadata"]["action"] == "deleted"
        assert ev["by"] == "user"
        assert "reason" not in ev["metadata"]

    @pytest.mark.asyncio
    async def test_agent_resolve_via_header_403(self, store):
        """Resolve gating is header-based (the body flag alone was spoofable):
        any MCP-originated resolve is refused even without is_agent in the
        body."""
        root = await _post("doc", text="root")
        resp = await h.api_artifact_resolve_comment(
            _agent_req(body={}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 403
        assert store.list_comments("doc")[0].status == "open"

    @pytest.mark.asyncio
    async def test_agent_mark_review_on_resolved_thread_409(self, store):
        """Resolve is the person's call, so an agent mark_review must
        not move a thread the person resolved back to REVIEW."""
        root = await _post("doc", text="root")
        rresp = await h.api_artifact_resolve_comment(
            _req(body={}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert rresp.status == 200
        events_before = len(store.get("doc").events)
        resp = await h.api_artifact_mark_review(
            _agent_req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 409
        assert "resolved" in _j(resp)["error"]
        assert store.list_comments("doc")[0].status == "resolved"
        assert len(store.get("doc").events) == events_before

    @pytest.mark.asyncio
    async def test_agent_mark_review_on_open_thread_still_works(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_mark_review(
            _agent_req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200
        assert store.list_comments("doc")[0].status == "review"


def _socket_agent_req(*, body: dict | None = None, match: dict | None = None) -> MagicMock:
    """An agent call over the agent socket: it sends a capability, not the
    secret header, and the auth middleware marks it ``internal_auth``."""
    r = _req(body=body, match=match)
    marks = {"internal_auth": True}
    r.get = lambda key, default=None: marks.get(key, default)
    return r


class TestSocketAgentIsAnAgent:
    """The agent socket carries no X-Internal-Secret header, so each actor
    check must also read the middleware's ``internal_auth`` mark."""

    @pytest.mark.asyncio
    async def test_socket_agent_mark_review_on_resolved_thread_409(self, store):
        root = await _post("doc", text="root")
        await h.api_artifact_resolve_comment(
            _req(body={}, match={"slug": "doc", "comment_id": root["id"]})
        )
        resp = await h.api_artifact_mark_review(
            _socket_agent_req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 409
        assert store.list_comments("doc")[0].status == "resolved"

    @pytest.mark.asyncio
    async def test_socket_agent_cannot_resolve_403(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_resolve_comment(
            _socket_agent_req(body={}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 403
        assert store.list_comments("doc")[0].status == "open"

    @pytest.mark.asyncio
    async def test_socket_agent_delete_needs_reason_400(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_delete_comment(
            _socket_agent_req(body={}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 400
        assert len(store.list_comments("doc")) == 1

    @pytest.mark.asyncio
    async def test_socket_agent_mark_review_event_is_by_agent(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_mark_review(
            _socket_agent_req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200
        assert store.get("doc").events[-1]["by"] == "agent"


class TestCommentIdentityFromRequest:
    """Post and reply read who wrote the comment from the request, like delete
    and resolve: the X-Internal-Secret header marks an agent, and a person is
    the dashboard owner's login. Body ``author`` / ``is_agent`` are accepted
    and ignored, never refused."""

    @pytest.fixture(autouse=True)
    def owner_login(self, _floor_monkeypatch):
        from kiro_crew.dashboard.handlers.artifacts_parts import artifact_comments as mod

        _floor_monkeypatch.setattr(mod.getpass, "getuser", lambda: "owner-login")

    @pytest.mark.asyncio
    async def test_post_body_flags_ignored_for_dashboard_call(self, store):
        resp = await h.api_artifact_post_comment(
            _req(
                body={"text": "hi", "is_agent": True, "author": "someone-else"},
                match={"slug": "doc"},
            )
        )
        assert resp.status == 201, _j(resp)
        stored = store.list_comments("doc")[0]
        assert stored.is_agent is False
        assert stored.author == "owner-login"

    @pytest.mark.asyncio
    async def test_post_header_marks_agent_without_body_flag(self, store):
        resp = await h.api_artifact_post_comment(
            _agent_req(body={"text": "hi", "author": "someone-else"}, match={"slug": "doc"})
        )
        assert resp.status == 201, _j(resp)
        stored = store.list_comments("doc")[0]
        assert stored.is_agent is True
        assert stored.author == "agent"

    @pytest.mark.asyncio
    async def test_post_mcp_shaped_body_stays_agent(self, store):
        # The body the MCP artifact_post_comment tool sends today.
        resp = await h.api_artifact_post_comment(
            _agent_req(
                body={"text": "hi", "scope": "private", "is_agent": True, "author": "agent"},
                match={"slug": "doc"},
            )
        )
        assert resp.status == 201, _j(resp)
        stored = store.list_comments("doc")[0]
        assert (stored.is_agent, stored.author) == (True, "agent")

    @pytest.mark.asyncio
    async def test_post_dashboard_body_keeps_owner_name(self, store):
        # The body the dashboard sends today: no author, no is_agent.
        await _post("doc", text="hi")
        stored = store.list_comments("doc")[0]
        assert (stored.is_agent, stored.author) == (False, "owner-login")

    @pytest.mark.asyncio
    async def test_reply_body_flags_ignored_for_dashboard_call(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_reply_comment(
            _req(
                body={"text": "re", "is_agent": True, "author": "someone-else"},
                match={"slug": "doc", "comment_id": root["id"]},
            )
        )
        assert resp.status == 201, _j(resp)
        reply = next(c for c in store.list_comments("doc") if c.parent_id == root["id"])
        assert reply.is_agent is False
        assert reply.author == "owner-login"

    @pytest.mark.asyncio
    async def test_reply_header_marks_agent_without_body_flag(self, store):
        root = await _post("doc", text="root")
        resp = await h.api_artifact_reply_comment(
            _agent_req(body={"text": "re"}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 201, _j(resp)
        reply = next(c for c in store.list_comments("doc") if c.parent_id == root["id"])
        assert reply.is_agent is True
        assert reply.author == "agent"

    @pytest.mark.asyncio
    async def test_a_shared_crew_names_the_person_the_server_signed_in(self, store, monkeypatch):
        """The owner and a teammate review one artifact; the body's claim names nobody."""
        from teammate_caller import TEAMMATE_ALIAS, enable_teammates, publish_teammate

        from kiro_crew.shared_crew import memory_changes, owner
        from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, ActorContext, Transport
        from kiro_crew.shared_crew.identity import local_operator_principal

        enable_teammates(monkeypatch)
        # Who may comment is the owner gate's own test; this one reads who did.
        monkeypatch.setattr(h, "_non_owner_refusal", AsyncMock(return_value=None))
        monkeypatch.setattr(memory_changes, "crew_is_shared", lambda *_a: True)
        monkeypatch.setattr(owner, "owner_name", lambda **_k: "olive@example.com")
        me = local_operator_principal(owner.DEFAULT_OWNER_SUBJECT)

        def _signed_in(publish, **kw) -> MagicMock:
            claims: dict = {}
            publish(claims)
            req = _req(**kw)
            req.get.side_effect = claims.get
            return req

        def _owner(claims: dict) -> None:
            claims[ACTOR_REQUEST_KEY] = ActorContext(
                principal=me, request_id="r", transport=Transport.HTTP
            )

        doc = {"slug": "doc"}
        resp = await h.api_artifact_post_comment(
            _signed_in(_owner, body={"text": "root"}, match=doc)
        )
        root = _j(resp)["comment"]["id"]
        claim = {"text": "re", "author": "olive@example.com", "author_id": me.id}
        reply = _signed_in(publish_teammate, body=claim, match={**doc, "comment_id": root})
        assert (await h.api_artifact_reply_comment(reply)).status == 201
        nobody = _req(body={"text": "who"}, match=doc)
        assert (await h.api_artifact_post_comment(nobody)).status == 201

        named = {c.body: (c.author, c.author_id) for c in store.list_comments("doc")}
        assert named["root"] == ("olive@example.com", me.id)
        assert named["re"][0] == TEAMMATE_ALIAS and named["re"][1] not in ("", me.id)
        assert named["who"] == ("", "p_unknown")

    @pytest.mark.asyncio
    async def test_the_person_is_looked_up_off_the_event_loop(self, store, monkeypatch):
        """The access list's lock can wait on a disk write, which would stall every request."""
        import threading

        from kiro_crew.dashboard.handlers.artifacts_parts import artifact_comments

        looked_up: list[int] = []

        def _who(_request) -> tuple[str, str]:
            looked_up.append(threading.get_ident())
            return "Sam", "prn"

        for module in (h, artifact_comments):
            monkeypatch.setattr(module, "_person_author", _who)
        doc = {"slug": "doc"}
        posted = await h.api_artifact_post_comment(_req(body={"text": "root"}, match=doc))
        reply = _req(body={"text": "re"}, match={**doc, "comment_id": _j(posted)["comment"]["id"]})
        assert (await h.api_artifact_reply_comment(reply)).status == 201
        assert len(looked_up) == 2 and threading.get_ident() not in looked_up

    def test_a_provider_sync_keeps_the_person_the_server_signed_in(self):
        """Every comment is pushed under one provider account, which is not who wrote it."""
        from kiro_crew.artifact_store.comments import merge_remote
        from kiro_crew.artifact_store.model import ArtifactComment

        def _comment(**kw) -> ArtifactComment:
            return ArtifactComment(id="c", origin="p:1", thread_id="c", body="b", **kw)

        remote = [_comment(author="account")]
        kept, changed = merge_remote([_comment(author="Sam", author_id="prn")], remote)
        assert (kept[0].author, changed) == ("Sam", False)
        unnamed, _ = merge_remote([_comment(author="", author_id="p_unknown")], remote)
        assert unnamed[0].author == ""
        taken, _ = merge_remote([_comment(author="login")], remote)
        assert taken[0].author == "account"

    @pytest.mark.asyncio
    async def test_disagreeing_body_flags_logged_at_debug(self, store, caplog):
        import logging

        with caplog.at_level(logging.DEBUG):
            resp = await h.api_artifact_post_comment(
                _req(
                    body={"text": "hi", "is_agent": True, "author": "someone-else"},
                    match={"slug": "doc"},
                )
            )
        assert resp.status == 201
        debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
        assert any("ignoring body is_agent=True" in m for m in debug)
        assert any("ignoring body author" in m for m in debug)
        # The claimed author string itself is not written to the log.
        assert not any("someone-else" in m for m in debug)


def _app_req(
    app: str = "notes",
    *,
    body: dict | None = None,
    match: dict | None = None,
    extra_marks: dict | None = None,
) -> MagicMock:
    """A request an installed app's own app token authenticated: token auth
    publishes the verified app claim and the token, and no ``internal_auth``."""
    r = _req(body=body, match=match)
    marks = {"app": app, "auth_token": "the-app-token", **(extra_marks or {})}
    r.get = lambda key, default=None: marks.get(key, default)
    return r


async def _listed(slug: str, **query: str) -> list[tuple]:
    """The owner's GET of the comments with *query*: body, ``from_app`` and author."""
    req = _req(match={"slug": slug})
    req.query = query
    resp = await h.api_artifact_comments(req)
    assert resp.status == 200, _j(resp)
    return [(c["body"], c["from_app"], c["author"]) for c in _j(resp)["comments"]]


def _who(store: ArtifactStore) -> list[tuple]:
    return [(c.author, c.is_agent, c.created_by_grant) for c in store.list_comments("doc")]


_OWNERS = ("the owner's", False, "owner-login")


class TestAppTokenCommentIsTheApps:
    """A comment an installed app's own app token posts or replies with is stored
    as the app's (``created_by_grant``), never under the owner's login: it is left
    out of the default list, labelled ``from_app`` in the full one, and so never
    sent to a chat as the person's feedback. The app is not refused."""

    @pytest.fixture(autouse=True)
    def owner_login(self, _floor_monkeypatch):
        from kiro_crew.dashboard.handlers.artifacts_parts import artifact_comments as mod

        _floor_monkeypatch.setattr(mod.getpass, "getuser", lambda: "owner-login")

    @pytest.mark.asyncio
    async def test_post_is_the_apps_and_left_out_of_the_default_list(self, store):
        await _post("doc", text="the owner's")
        resp = await h.api_artifact_post_comment(
            _app_req(body={"text": "the app's"}, match={"slug": "doc"})
        )
        assert resp.status == 201, _j(resp)
        assert _who(store) == [("owner-login", False, ""), ("app", False, "app:notes")]
        assert await _listed("doc") == [_OWNERS]
        # What Submit sends to a chat as the person's feedback.
        assert await _listed("doc", exclude_resolved="1") == [_OWNERS]
        assert await _listed("doc", include_app_comments="1") == [
            _OWNERS,
            ("the app's", True, "app"),
        ]

    @pytest.mark.asyncio
    async def test_reply_is_the_apps_and_left_out_of_the_default_list(self, store):
        root = await _post("doc", text="the owner's")
        resp = await h.api_artifact_reply_comment(
            _app_req(body={"text": "the app's"}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 201, _j(resp)
        assert _who(store) == [("owner-login", False, ""), ("app", False, "app:notes")]
        assert await _listed("doc") == [_OWNERS]
        assert await _listed("doc", include_app_comments="1") == [
            _OWNERS,
            ("the app's", True, "app"),
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body, headers",
        [
            ({"author": "owner-login", "is_agent": True, "created_by_grant": ""}, {}),
            # The header alone is not the verified internal transport (``internal_auth``).
            ({}, {"X-Internal-Secret": "not-checked"}),
        ],
    )
    async def test_no_body_field_or_header_changes_who_wrote_it(self, store, body, headers):
        req = _app_req(body={"text": "the app's", **body}, match={"slug": "doc"})
        req.headers = {"X-Session-Key": "dashboard:test", **headers}
        resp = await h.api_artifact_post_comment(req)
        assert resp.status == 201, _j(resp)
        assert _who(store) == [("app", False, "app:notes")]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "claim, marks, stored",
        [
            # An app installed under a name that new installs refuse.
            ("library", {}, ("app", False, "app:library")),
            # Any other non-empty claim the gate admits on is not the person's either.
            ("local-grant:grt_x", {"auth_token": None}, ("app", False, "app:local-grant:grt_x")),
            # The loopback transport of an agent in an app's session, with a derived claim.
            ("notes", {"internal_auth": True, "auth_token": None}, ("agent", True, "")),
        ],
    )
    async def test_every_admitted_app_claim_is_stamped(self, store, claim, marks, stored):
        resp = await h.api_artifact_post_comment(
            _app_req(claim, body={"text": "hi"}, match={"slug": "doc"}, extra_marks=marks)
        )
        assert resp.status == 201, _j(resp)
        assert _who(store) == [stored]

    @pytest.mark.asyncio
    async def test_mark_review_answers_an_app_token(self, store):
        # Pinned so a change to what an app token may do on this route is a visible choice.
        root = await _post("doc", text="root")
        resp = await h.api_artifact_mark_review(
            _app_req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert (resp.status, store.list_comments("doc")[0].status) == (200, "review")


_CAP = 3


class TestAppTokenCommentOnAFullArtifact:
    """An app's comment never pushes out one it did not write: on a full artifact with
    none of its own to drop, the request is 403 ``comment_limit_reached`` and nothing
    is written, as on the Crew API's comment route."""

    @pytest.fixture(autouse=True)
    def small_cap(self, _floor_monkeypatch):
        # Through the facade, which reaches every module of the family that binds it.
        _floor_monkeypatch.setattr(art_mod, "MAX_COMMENTS_PER_ARTIFACT", _CAP)

    @staticmethod
    async def _owners(count: int) -> list[str]:
        return [(await _post("doc", text=f"the owner's {n}"))["id"] for n in range(count)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply", [False, True])
    async def test_403_and_the_owners_comments_stay(self, store, reply):
        owners = await self._owners(_CAP)
        handler = h.api_artifact_reply_comment if reply else h.api_artifact_post_comment
        resp = await handler(
            _app_req(body={"text": "one more"}, match={"slug": "doc", "comment_id": owners[0]})
        )
        assert (resp.status, _j(resp)["code"]) == (403, "comment_limit_reached")
        assert [c.id for c in store.list_comments("doc")] == owners

    @pytest.mark.asyncio
    async def test_another_apps_comment_is_not_pushed_out(self, store):
        made = await h.api_artifact_post_comment(
            _app_req("other-app", body={"text": "another app's"}, match={"slug": "doc"})
        )
        owners = await self._owners(_CAP - 1)
        resp = await h.api_artifact_post_comment(
            _app_req(body={"text": "one more"}, match={"slug": "doc"})
        )
        assert (made.status, resp.status) == (201, 403)
        assert [c.id for c in store.list_comments("doc")] == [_j(made)["comment"]["id"], *owners]


class TestAppTokenCommentStaysLocal:
    """An app's comment or reply is stored private and never pushed to a publish
    provider, as on the Crew API's route, so no copy of it comes back from one
    without its grant. A dashboard caller's is pushed."""

    @pytest.fixture
    def provider(self, store, monkeypatch) -> SimpleNamespace:
        """``doc`` published to a provider that keeps what it is sent and serves it back."""
        from kiro_crew.artifacts import ArtifactPublication
        from kiro_crew.publish_provider import Capability, RemoteComment

        store.set_publication(
            "doc",
            ArtifactPublication(artifact_id="EXT1", view_url="https://x/EXT1", provider="fakeprov"),
        )
        held: list[RemoteComment] = []

        def keep(body: str, parent: str | None = None) -> RemoteComment:
            rid = f"r{len(held)}"
            held.append(RemoteComment(rid, parent or rid, "a-reader", body, parent_id=parent))
            return held[-1]

        prov = MagicMock()
        prov.capabilities.return_value = {Capability.COMMENTS_READ, Capability.COMMENTS_WRITE}
        prov.post_comment = AsyncMock(side_effect=lambda **kw: keep(kw["body"]))
        prov.reply_comment = AsyncMock(
            side_effect=lambda **kw: keep(kw["body"], kw["parent_remote_id"])
        )
        prov.fetch_comments = AsyncMock(side_effect=lambda **kw: list(held))
        monkeypatch.setattr(h, "get_provider", lambda name: prov)
        monkeypatch.setattr(h, "_publish_governance_denied", lambda request, name: None)
        return SimpleNamespace(held=held, keep=keep)

    @staticmethod
    async def _app_posts(text: str, comment_id: str = "") -> web.Response:
        handler = h.api_artifact_reply_comment if comment_id else h.api_artifact_post_comment
        return await handler(
            _app_req(
                body={"text": text, "scope": "shared"},
                match={"slug": "doc", "comment_id": comment_id},
            )
        )

    @staticmethod
    def _shapes(store: ArtifactStore) -> list[tuple]:
        return [
            (c.origin, c.scope, c.sync_state, c.target_external_id, bool(c.created_by_grant))
            for c in store.list_comments("doc")
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("teammate", [False, True])
    async def test_a_dashboard_callers_shared_comment_and_reply_are_pushed(
        self, store, provider, monkeypatch, teammate
    ):
        # A Shared Crew teammate is a dashboard session the owner gate admits.
        monkeypatch.setattr(h, "require_owner_dashboard_request", AsyncMock(return_value=None))
        req = (lambda **kw: _app_req("", **kw)) if teammate else _req
        root = await h.api_artifact_post_comment(
            req(body={"text": "root", "scope": "shared"}, match={"slug": "doc"})
        )
        resp = await h.api_artifact_reply_comment(
            req(body={"text": "re"}, match={"slug": "doc", "comment_id": _j(root)["comment"]["id"]})
        )
        assert (root.status, resp.status) == (201, 201)
        assert [(rc.body, rc.parent_id) for rc in provider.held] == [("root", None), ("re", "r0")]
        assert self._shapes(store) == [
            ("fakeprov:r0", "shared", "synced", "EXT1", False),
            ("fakeprov:r1", "shared", "synced", "EXT1", False),
        ]

    @pytest.mark.asyncio
    async def test_an_apps_shared_comment_and_reply_are_stored_private_and_not_pushed(
        self, store, provider
    ):
        provider.keep("a reader's")
        await _listed("doc")  # the fetch-on-view mirrors the reader's comment in
        (mirror,) = store.list_comments("doc")
        for resp in (await self._app_posts("root"), await self._app_posts("re", mirror.id)):
            assert (resp.status, _j(resp)["comment"]["sync_state"]) == (201, "local_only")
        assert [rc.body for rc in provider.held] == ["a reader's"]
        assert self._shapes(store)[1:] == [("local", "private", "local_only", None, True)] * 2

    @pytest.mark.asyncio
    async def test_a_refused_comment_on_a_full_artifact_reached_no_provider(
        self, store, provider, monkeypatch
    ):
        monkeypatch.setattr(art_mod, "MAX_COMMENTS_PER_ARTIFACT", 1)
        await _post("doc", text="the owner's")
        assert (await self._app_posts("the app's")).status == 403
        assert provider.held == []

    @pytest.mark.asyncio
    async def test_a_comment_the_cap_dropped_does_not_come_back_as_a_persons(
        self, store, provider, monkeypatch
    ):
        monkeypatch.setattr(art_mod, "MAX_COMMENTS_PER_ARTIFACT", 1)
        for text in ("the app's first", "the app's second"):
            assert (await self._app_posts(text)).status == 201
        assert await _listed("doc") == []
        assert await _listed("doc", include_app_comments="1") == [("the app's second", True, "app")]

    @pytest.mark.asyncio
    async def test_no_provider_reply_to_an_apps_comment_is_listed_as_a_thread(
        self, store, provider
    ):
        assert (await self._app_posts("the app's")).status == 201
        # A reader of the published copy replies to every comment the provider holds.
        for rc in list(provider.held):
            provider.keep("a reader's reply", rc.remote_id)
        assert await _listed("doc") == []


class TestCommentLifecycleEvents:
    @pytest.mark.asyncio
    async def test_mark_review_appends_reviewed_event(self, store):
        root = await _post("doc", text="judgment call here")
        resp = await h.api_artifact_mark_review(
            _agent_req(match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200
        ev = store.get("doc").events[-1]
        assert ev["type"] == "comment"
        assert ev["by"] == "agent"
        assert ev["metadata"]["action"] == "reviewed"
        assert "judgment call" in ev["metadata"]["comment_snippet"]

    @pytest.mark.asyncio
    async def test_resolve_appends_resolved_event(self, store):
        root = await _post("doc", text="all done")
        resp = await h.api_artifact_resolve_comment(
            _req(body={}, match={"slug": "doc", "comment_id": root["id"]})
        )
        assert resp.status == 200
        ev = store.get("doc").events[-1]
        assert ev["type"] == "comment"
        assert ev["by"] == "user"
        assert ev["metadata"]["action"] == "resolved"

    @pytest.mark.asyncio
    async def test_get_serializes_anchor_orphaned(self, store):
        await _post(
            "doc",
            text="anchored",
            anchor={"quote": "some body text", "start_offset": 9, "end_offset": 23},
        )
        # Rewrite content so the anchor stops matching → rescan orphans it.
        store.update("doc", content="# Hello\n\ncompletely different")
        resp = await h.api_artifact_comments(_req(match={"slug": "doc"}))
        cmt = _j(resp)["comments"][0]
        assert cmt["anchor_orphaned"] is True


class TestFetchOnViewMerge:
    """The GET-comments fetch-on-view path (artifact WITH a publication): a
    provider that advertises COMMENTS_READ has its comments merged into the
    local mirror before the list is returned. Two invariants this locks in:

      * provider-controlled ``author`` is redacted at the read boundary (it is
        stored raw in the mirror, so redaction lives on the way out — like body
        / anchor), and
      * each merged mirror carries ``target_provider`` / ``target_external_id``
        so a later local edit/review/delete routes back to the source.
    """

    def _publish(self, store: ArtifactStore) -> None:
        from kiro_crew.artifacts import ArtifactPublication

        store.set_publication(
            "doc",
            ArtifactPublication(artifact_id="EXT1", view_url="https://x/EXT1", provider="fakeprov"),
        )

    def _patch_provider(self, monkeypatch, remote):
        from kiro_crew.publish_provider import Capability

        class _Prov:
            def capabilities(self):
                return {Capability.COMMENTS_READ}

            async def fetch_comments(self, *, external_id):
                assert external_id == "EXT1"
                return remote

        monkeypatch.setattr(h, "get_provider", lambda name: _Prov())

    @pytest.mark.asyncio
    async def test_provider_author_redacted_at_read_boundary(self, store, monkeypatch):
        from kiro_crew.publish_provider import RemoteComment

        # A GitHub token with a valid checksum; an AWS key ID and a bare 40-character
        # run are kept visible, so neither can stand in.
        secret = github_classic(seed=138)
        self._publish(store)
        self._patch_provider(
            monkeypatch,
            [
                RemoteComment(
                    remote_id="7",
                    thread_id="7",
                    author=secret,
                    body="looks good",
                )
            ],
        )
        resp = await h.api_artifact_comments(_req(match={"slug": "doc"}))
        assert resp.status == 200
        cmt = next(c for c in _j(resp)["comments"] if c["origin"] == "fakeprov:7")
        # Credential in the provider-controlled author never reaches the wire.
        assert secret not in cmt["author"]
        # ...but it IS stored raw in the mirror (redaction is read-boundary only).
        stored = next(c for c in store.list_comments("doc") if c.origin == "fakeprov:7")
        assert stored.author == secret

    @pytest.mark.asyncio
    async def test_merged_mirror_carries_routing_metadata(self, store, monkeypatch):
        from kiro_crew.publish_provider import RemoteComment

        self._publish(store)
        self._patch_provider(
            monkeypatch,
            [RemoteComment(remote_id="9", thread_id="9", author="alice", body="hi")],
        )
        resp = await h.api_artifact_comments(_req(match={"slug": "doc"}))
        assert resp.status == 200
        stored = next(c for c in store.list_comments("doc") if c.origin == "fakeprov:9")
        # Without these a later edit/review/delete would stay local and be
        # resurrected by the next fetch — the write handlers gate on them.
        assert stored.target_provider == "fakeprov"
        assert stored.target_external_id == "EXT1"
