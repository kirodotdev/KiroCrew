"""A reply to a reply, posted through the dashboard comment route (the route the
agent's ``artifact_reply_comment`` tool calls), must hang on the thread's root.

Threads are one level deep (``artifact_store/comments.py`` module docstring, the
artifacts spec "Comments & Lifecycle"), and the comments sidebar draws a root's
direct replies only (``CommentsSidebar.tsx``: replies are grouped by ``parent_id``
and only ``repliesByParent.get(root.id)`` is drawn). A reply whose ``parent_id``
names another reply is drawn nowhere.

The count below mirrors the sidebar's grouping over the GET list: a comment is
drawn when it is a root (no ``parent_id`` naming a listed comment) or when its
``parent_id`` names a root.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers import artifacts as h


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> ArtifactStore:
    s = ArtifactStore(root=tmp_path / "artifacts")
    s.create(name="Doc", content="# Hello\n\nsome body text", slug="doc", kind="markdown")
    monkeypatch.setattr(art_mod, "_default_store", s)
    return s


@pytest.fixture(autouse=True)
def not_restricted(_floor_monkeypatch):
    _floor_monkeypatch.setattr(h, "_is_restricted_session", lambda state, request: False)


def _req(*, body: dict | None = None, match: dict | None = None) -> MagicMock:
    r = MagicMock()
    r.headers = {"X-Session-Key": "dashboard:test"}
    r.match_info = match or {}
    r.query = {}
    attach_json_body(r, json.dumps(body).encode() if isinstance(body, dict) else b"")
    r.app = {"state": MagicMock()}
    return r


def _j(resp) -> dict:
    return json.loads(resp.body)


async def _reply(parent_id: str, text: str) -> str:
    resp = await h.api_artifact_reply_comment(
        _req(body={"text": text}, match={"slug": "doc", "comment_id": parent_id})
    )
    assert resp.status == 201, _j(resp)
    return _j(resp)["comment"]["id"]


def _drawn_by_sidebar(comments: list[dict]) -> list[str]:
    """The ids the comments sidebar draws (CommentsSidebar.tsx grouping)."""
    by_id = {c["id"]: c for c in comments}
    roots = [c for c in comments if not (c.get("parent_id") and c["parent_id"] in by_id)]
    root_ids = {r["id"] for r in roots}
    drawn = [r["id"] for r in roots]
    drawn += [c["id"] for c in comments if c.get("parent_id") in root_ids]
    return drawn


@pytest.mark.asyncio
@pytest.mark.parametrize("depth", [1, 3, 10])
async def test_reply_to_a_reply_is_drawn_under_the_root(store, depth):
    resp = await h.api_artifact_post_comment(
        _req(body={"text": "please fix the intro"}, match={"slug": "doc"})
    )
    assert resp.status == 201
    root_id = _j(resp)["comment"]["id"]
    first = await _reply(root_id, "fixed the intro")
    # Each later reply answers the reply before it, as a Bot answering the
    # person's follow-up does with the id artifact_get_comments listed.
    last = first
    for i in range(depth):
        last = await _reply(last, f"follow-up {i}")

    listed = _j(await h.api_artifact_comments(_req(match={"slug": "doc"})))["comments"]
    assert len(listed) == depth + 2
    drawn = _drawn_by_sidebar(listed)
    assert (
        len(drawn) == depth + 2
    ), f"{depth + 2 - len(drawn)} of {depth + 2} comments drawn nowhere"
    for c in listed:
        if c["id"] != root_id:
            assert c["parent_id"] == root_id
            assert c["thread_id"] == root_id


@pytest.mark.asyncio
async def test_reply_to_a_vanished_parent_is_refused(store, monkeypatch):
    """The parent deleted between the route's read and its write: the store
    refuses (CommentParentNotFoundError) rather than writing an orphan."""
    resp = await h.api_artifact_post_comment(_req(body={"text": "root"}, match={"slug": "doc"}))
    root_id = _j(resp)["comment"]["id"]
    real_list = ArtifactStore.list_comments

    def list_then_delete(self, slug, **kw):
        out = real_list(self, slug, **kw)
        self.delete_comment(slug, root_id)  # another tab deletes the thread now
        return out

    monkeypatch.setattr(ArtifactStore, "list_comments", list_then_delete)
    resp = await h.api_artifact_reply_comment(
        _req(body={"text": "late"}, match={"slug": "doc", "comment_id": root_id})
    )
    monkeypatch.setattr(ArtifactStore, "list_comments", real_list)
    assert resp.status == 404, _j(resp)
    assert store.list_comments("doc") == []
