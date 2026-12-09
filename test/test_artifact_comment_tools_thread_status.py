"""artifact_get_comments prints a reply with its thread's status, not the one it was written with.

The sidebar's Resolve, Review and Reopen act on a thread's root, and a reply copies
its root's status once, when it is written. The Crew API list serves each reply its
thread's status; the dashboard list the agent tool reads serves the stored value. So
after the person resolves a thread (or the agent marks it for review),
``artifact_get_comments`` printed every reply in it as ``[open]``.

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
