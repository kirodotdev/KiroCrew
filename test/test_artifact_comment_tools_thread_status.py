"""artifact_get_comments prints a reply with its thread's status, not the one it was written with.

The sidebar's Resolve, Review and Reopen act on a thread's root, and a reply copies
its root's status once, when it is written. The Crew API list serves each reply its
thread's status; the dashboard list the agent tool reads serves the stored value. So
after the person resolves a thread (or the agent marks it for review),
``artifact_get_comments`` printed every reply in it as ``[open]``.

``artifact_mark_review`` given a reply's id (the listing prints one per reply) set the
reply's status and answered "advanced", while the thread the sidebar draws stayed
Open, or stayed Resolved past the route's resolved-thread refusal.

The real tool handler runs against the real comment routes on a real store in a
throwaway folder: ``mcp_core._get`` / ``_post`` are wired to the route coroutines.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qsl, urlsplit

import pytest
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew import mcp_core
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers import artifacts as h
from kiro_crew.mcp_tools import artifacts as tools
from kiro_crew.publish_provider import Capability


def _request(
    *, body: dict | None, match: dict, query: dict | None = None, agent: bool
) -> MagicMock:
    r = MagicMock()
    r.headers = (
        {"X-Session-Key": "slot-abc", "X-Internal-Secret": "s3cret"}
        if agent
        else {"X-Session-Key": "dashboard:test"}
    )
    r.match_info = match
    r.query = query or {}
    attach_json_body(r, json.dumps(body).encode() if body is not None else b"")
    r.app = {"state": MagicMock()}
    return r


def _call(handler, **kw) -> dict:
    resp = asyncio.run(handler(_request(**kw)))
    data = json.loads(resp.body)
    if resp.status >= 400:
        return {"error": data.get("error") or str(data)}
    return data


def _route_get(path: str) -> dict:
    parts = urlsplit(path)
    m = re.fullmatch(r"/api/artifacts/([^/]+)/comments", parts.path)
    assert m, path
    return _call(
        h.api_artifact_comments,
        body=None,
        match={"slug": m.group(1)},
        query=dict(parse_qsl(parts.query)),
        agent=True,
    )


def _route_post(path: str, body: dict, **_kw) -> dict:
    m = re.fullmatch(r"/api/artifacts/([^/]+)/comments/([^/]+)/(reply|review)", path)
    assert m, path
    handler = h.api_artifact_reply_comment if m.group(3) == "reply" else h.api_artifact_mark_review
    return _call(
        handler, body=body, match={"slug": m.group(1), "comment_id": m.group(2)}, agent=True
    )


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> ArtifactStore:
    s = ArtifactStore(root=tmp_path / "artifacts")
    s.create(name="Doc", content="# Hello\n\nsome body text", slug="doc", kind="markdown")
    monkeypatch.setattr(art_mod, "_default_store", s)
    monkeypatch.setattr(h, "_is_restricted_session", lambda state, request: False)
    monkeypatch.setattr(mcp_core, "_get", _route_get)
    monkeypatch.setattr(mcp_core, "_post", _route_post)
    return s


def _person_comment(text: str) -> str:
    out = _call(
        h.api_artifact_post_comment, body={"text": text}, match={"slug": "doc"}, agent=False
    )
    return out["comment"]["id"]


def _person_resolve(comment_id: str) -> None:
    out = _call(
        h.api_artifact_resolve_comment,
        body={},
        match={"slug": "doc", "comment_id": comment_id},
        agent=False,
    )
    assert "error" not in out, out


def _line_for(listing: str, comment_id: str) -> str:
    return next(line for line in listing.splitlines() if f"(id={comment_id})" in line)


def test_a_reply_in_a_resolved_thread_reads_resolved(store):
    root = _person_comment("The chart title is wrong")
    reply_out = tools.artifact_reply_comment(
        "artifact_reply_comment", {"slug": "doc", "parent_id": root, "text": "Fixed in v2"}
    )
    reply = re.search(r"id=([0-9a-f-]+)", reply_out).group(1)
    _person_resolve(root)

    listing = tools.artifact_get_comments("artifact_get_comments", {"slug": "doc"})

    assert "[resolved]" in _line_for(listing, root), listing
    # The person resolved the whole thread; its reply must not read as open feedback.
    assert "[resolved]" in _line_for(listing, reply), listing
    assert "[open]" not in _line_for(listing, reply), listing


def test_a_reply_in_a_thread_marked_for_review_reads_review(store):
    root = _person_comment("Use the brand colours")
    _call(
        h.api_artifact_reply_comment,
        body={"text": "and the logo too"},
        match={"slug": "doc", "comment_id": root},
        agent=False,
    )
    reply = next(c.id for c in store.list_comments("doc") if c.parent_id == root)
    assert tools.artifact_mark_review(
        "artifact_mark_review", {"slug": "doc", "comment_id": root}
    ).endswith("advanced to REVIEW status.")

    listing = tools.artifact_get_comments("artifact_get_comments", {"slug": "doc"})

    assert "[review]" in _line_for(listing, root), listing
    assert "[review]" in _line_for(listing, reply), listing


def test_a_reply_whose_root_is_missing_keeps_its_own_status(monkeypatch):
    # A hand-edited comments.json can hold a reply whose root is gone; there is
    # no thread status to read, so the reply's own stored status is shown.
    listing = {
        "comments": [
            {
                "id": "r1",
                "thread_id": "gone",
                "parent_id": "gone",
                "status": "review",
                "author": "a",
                "body": "x",
            },
        ]
    }
    monkeypatch.setattr(mcp_core, "_get", lambda path: listing)

    out = tools.artifact_get_comments("artifact_get_comments", {"slug": "doc"})

    assert "[review]" in _line_for(out, "r1"), out


def _person_reply(root: str, text: str) -> str:
    out = _call(
        h.api_artifact_reply_comment,
        body={"text": text},
        match={"slug": "doc", "comment_id": root},
        agent=False,
    )
    return out["comment"]["id"]


def _status(store: ArtifactStore, comment_id: str) -> str:
    return next(c.status for c in store.list_comments("doc") if c.id == comment_id)


def _reviewed_events(store: ArtifactStore) -> list[dict]:
    return [
        ev
        for ev in store.get("doc").events
        if ev.get("type") == "comment" and ev.get("metadata", {}).get("action") == "reviewed"
    ]


def test_marking_a_reply_for_review_moves_its_thread(store):
    root = _person_comment("The chart title is wrong")
    reply = _person_reply(root, "and the axis labels overlap")

    out = tools.artifact_mark_review("artifact_mark_review", {"slug": "doc", "comment_id": reply})

    assert out == f"Comment {reply} advanced to REVIEW status.", out
    # What the sidebar draws for the thread: the root's status.
    assert _status(store, root) == "review"
    assert "axis labels" in _reviewed_events(store)[-1]["metadata"]["comment_snippet"]


def test_marking_a_reply_in_a_resolved_thread_is_refused(store):
    root = _person_comment("The chart title is wrong")
    reply = _person_reply(root, "and the axis labels overlap")
    _person_resolve(root)

    out = tools.artifact_mark_review("artifact_mark_review", {"slug": "doc", "comment_id": reply})

    assert out.startswith("Error: thread already resolved"), out
    assert _status(store, root) == "resolved"
    assert _reviewed_events(store) == []


def test_marking_a_root_keeps_the_plain_reply_text(store):
    root = _person_comment("The chart title is wrong")
    _person_reply(root, "and the axis labels overlap")

    out = tools.artifact_mark_review("artifact_mark_review", {"slug": "doc", "comment_id": root})

    assert out == f"Comment {root} advanced to REVIEW status."
    assert _status(store, root) == "review"


def test_marking_an_unknown_id_returns_the_route_error(store):
    root = _person_comment("The chart title is wrong")
    _person_reply(root, "and the axis labels overlap")

    out = tools.artifact_mark_review(
        "artifact_mark_review", {"slug": "doc", "comment_id": "nope-1"}
    )

    assert out == "Error: comment not found", out
    assert _status(store, root) == "open"


def _route_mark_review(comment_id: str, *, agent: bool):
    req = _request(body={}, match={"slug": "doc", "comment_id": comment_id}, agent=agent)
    return asyncio.run(h.api_artifact_mark_review(req))


def test_route_refuses_an_agent_reply_id_in_a_resolved_thread(store):
    root = _person_comment("The chart title is wrong")
    reply = _person_reply(root, "and the axis labels overlap")
    _person_resolve(root)

    resp = _route_mark_review(reply, agent=True)

    assert resp.status == 409
    assert _status(store, root) == "resolved"
    assert _reviewed_events(store) == []


@pytest.mark.parametrize("agent", [True, False], ids=["agent", "person"])
def test_route_moves_the_root_for_a_reply_id(store, agent):
    root = _person_comment("The chart title is wrong")
    reply = _person_reply(root, "and the axis labels overlap")

    resp = _route_mark_review(reply, agent=agent)

    assert resp.status == 200
    assert json.loads(resp.body) == {"status": "review"}
    assert _status(store, root) == "review"


def test_route_lets_a_person_mark_a_reply_in_a_resolved_thread(store):
    # A person may still move a resolved thread back to review, by its root or a reply.
    root = _person_comment("The chart title is wrong")
    reply = _person_reply(root, "and the axis labels overlap")
    _person_resolve(root)

    resp = _route_mark_review(reply, agent=False)

    assert resp.status == 200
    assert _status(store, root) == "review"


@pytest.mark.parametrize("agent", [True, False], ids=["agent", "person"])
def test_route_keeps_a_root_id_and_an_unknown_id_as_before(store, agent):
    root = _person_comment("The chart title is wrong")
    _person_reply(root, "and the axis labels overlap")

    assert _route_mark_review("nope-1", agent=agent).status == 404
    assert _status(store, root) == "open"
    resp = _route_mark_review(root, agent=agent)
    assert resp.status == 200
    assert json.loads(resp.body) == {"status": "review"}
    assert _status(store, root) == "review"


def test_route_marks_a_provider_root_on_the_provider_for_a_reply_id(store, monkeypatch):
    root = _person_comment("The chart title is wrong")
    reply = _person_reply(root, "and the axis labels overlap")
    real_list = store.list_comments

    def listed(slug):
        comments = real_list(slug)
        for c in comments:
            if c.id == root:
                c.origin = "fake:remote-7"
                c.target_external_id = "ext-1"
                c.target_provider = "fake"
        return comments

    calls: list[dict] = []

    class _Provider:
        def capabilities(self):
            return {Capability.COMMENTS_WRITE}

        async def mark_review(self, **kw):
            calls.append(kw)

    monkeypatch.setattr(store, "list_comments", listed)
    gated: list[str] = []

    def _governance(request, provider):
        gated.append(provider)
        return None

    monkeypatch.setattr(h, "_publish_governance_denied", _governance)
    monkeypatch.setattr(h, "get_provider", lambda name: _Provider())

    resp = _route_mark_review(reply, agent=True)

    assert resp.status == 200
    # The publish gate is asked about the root's provider, the one that is called.
    assert gated == ["fake"]
    assert calls == [{"external_id": "ext-1", "remote_id": "remote-7"}]
    assert _status(store, root) == "review"


def test_route_marks_a_reply_whose_root_is_missing_itself(store, monkeypatch):
    # A hand-edited comments.json can hold a reply whose root is gone: there is no
    # thread to act on, so the reply's own status moves, as before.
    root = _person_comment("The chart title is wrong")
    reply = _person_reply(root, "and the axis labels overlap")
    real_list = store.list_comments
    monkeypatch.setattr(
        store, "list_comments", lambda slug: [c for c in real_list(slug) if c.id != root]
    )

    resp = _route_mark_review(reply, agent=True)

    assert resp.status == 200
    monkeypatch.setattr(store, "list_comments", real_list)
    assert _status(store, reply) == "review"
    assert _status(store, root) == "open"
