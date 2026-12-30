"""Tests for :mod:`kiro_crew.dashboard.handlers.artifacts`.

Uses MagicMock requests (matching the test_dashboard_cron_channel.py pattern)
plus a real :class:`ArtifactStore` rooted at a tmp dir for end-to-end coverage.

The other routes have sibling modules: one artifact's read, delete, reprobe-notice and
version routes in ``test_artifacts_handlers_item.py``; the action routes (events, the
materialize / pin / session-doc denial audit, relocate, teardown, settle) in
``test_artifacts_handlers_actions.py``; writes (the JSON body gate, ``PATCH``, tags, the
document type, webapp metadata, the content token and dashboard-package bindings) in
``test_artifacts_handlers_update.py``. The fixtures and request builder they share live in
``artifacts_handlers_helpers.py``.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from artifacts_handlers_helpers import (  # noqa: F401 -- fixtures are requested by name
    _json_body,
    _request,
    isolated_store_fixture,
    patch_restricted_fixture,
)

from conftest import cap_project_root_walk
from kiro_crew import artifacts as art_mod
from kiro_crew.dashboard.handlers.artifacts import (
    _MAX_BODY_BYTES,
    _clean_origin_session_key,
    api_artifact_detail,
    api_artifacts_create,
    api_artifacts_list,
)
from kiro_crew.testing.synthetic_credentials import github_classic

# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def linkable_project(tmp_path: Path, monkeypatch):
    """A project directory whose files earn a LINK verdict on promote.

    ``POST /api/artifacts`` now classifies ``source_path`` (see
    ``kiro_crew.artifact_source``): a disposable file is snapshotted and NO
    pointer is stored, so dedup-by-``source_path`` only applies to linked files.
    Pytest's ``tmp_path`` lives under the system temp dir — itself a disposable
    root — so the temp-root seam is narrowed to ``tmp_path/tmp`` and the project
    gets a ``.git`` marker to make it a real repo.

    Returns the project dir. Project-root discovery is stubbed to empty so the
    test never reads the developer's real ``recent_projects.json``. The marker
    walk is capped at ``tmp_path`` (``conftest.cap_project_root_walk``) so only
    the ``.git`` planted here can earn a LINK, whatever sits above the host's
    temp root.
    """
    from kiro_crew import artifact_source

    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(artifact_source, "_tempdir", lambda: str(tmp_path / "tmp"))
    cap_project_root_walk(monkeypatch, tmp_path)
    proj = tmp_path / "project"
    (proj / ".git").mkdir(parents=True)
    return proj


@pytest.fixture
def disposable_file(tmp_path: Path, monkeypatch):
    """A file in a disposable root (temp dir), which must be COPIED not linked."""
    from kiro_crew import artifact_source

    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(artifact_source, "_tempdir", lambda: str(tmp))
    cap_project_root_walk(monkeypatch, tmp_path)
    target = tmp / "scratch.md"
    target.write_text("# scratch", encoding="utf-8")
    return target


# ── Origin session key ──────────────────────────────────────────────────────


class TestCleanOriginSessionKey:
    """The validator judges the WHOLE client value, trailing newline included.

    Python's ``$`` matches immediately before a final newline, so a
    ``$``-anchored pattern applied with ``.match`` accepts ``"dashboard:abc\\n"``,
    and both HTTP write paths (artifact create, conversation-log materialize)
    would store it unchanged; the store compares session keys exactly, so such a
    value never matches the real session again. The pattern anchors at ``\\Z``,
    as the artifact tag validators do.
    """

    @pytest.mark.parametrize(
        "key", ["chat-2", "dashboard:chat-2", "cron:foo", "1700000000.123456", "a" * 128]
    )
    def test_key_inside_the_grammar_is_returned_unchanged(self, key: str) -> None:
        assert _clean_origin_session_key(key) == key

    @pytest.mark.parametrize("key", ["dashboard:abc\n", "a" * 128 + "\n"])
    def test_trailing_newline_collapses_to_no_origin(self, key: str) -> None:
        """The one placement a ``$`` anchor lets through."""
        assert _clean_origin_session_key(key) == ""

    @pytest.mark.parametrize("key", ["dashboard:a\nbc", "\ndashboard:abc", "dashboard:abc\n\n"])
    def test_any_other_newline_placement_still_collapses(self, key: str) -> None:
        assert _clean_origin_session_key(key) == ""

    @pytest.mark.parametrize("raw", [None, 7, ["chat-2"], "", "a" * 129, "chat 2", "<b>"])
    def test_values_outside_the_grammar_still_collapse(self, raw: object) -> None:
        assert _clean_origin_session_key(raw) == ""


# ── List ────────────────────────────────────────────────────────────────────


class TestList:
    @pytest.mark.asyncio
    async def test_empty(self, isolated_store, patch_restricted) -> None:
        resp = await api_artifacts_list(_request())
        assert resp.status == 200
        assert _json_body(resp) == {"artifacts": [], "output_cap": 200}

    @pytest.mark.asyncio
    async def test_returns_items(self, isolated_store, patch_restricted, monkeypatch) -> None:
        # Stamp the two artifacts from a counter, not from the host clock. `_now_iso`
        # reads `datetime.now`, whose resolution is about 15.6 ms on Windows, so two
        # creates inside one tick carry the SAME `updated_at`; `list()` sorts on that
        # key alone, and a stable sort then falls back to directory scan order. "Newest
        # first" is undefined in that window, which made this assertion pass or fail by
        # how fast the runner was rather than by the behaviour it means to pin.
        clock = iter(range(60))
        monkeypatch.setattr(
            art_mod, "_now_iso", lambda: f"2026-01-01T00:00:{next(clock):02d}.000000+00:00"
        )
        isolated_store.create(name="a", content="aa")
        isolated_store.create(name="b", content="bb", tags=["x"])
        resp = await api_artifacts_list(_request())
        body = _json_body(resp)
        assert len(body["artifacts"]) == 2
        # Newest first.
        assert body["artifacts"][0]["slug"] == "b"
        # Content is not included on list responses.
        assert "content" not in body["artifacts"][0]

    @pytest.mark.asyncio
    async def test_no_snippet_by_default(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="a", content="<p>hello world</p>")
        resp = await api_artifacts_list(_request())
        assert "snippet" not in _json_body(resp)["artifacts"][0]

    @pytest.mark.asyncio
    async def test_snippet_when_requested(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="a", content="<p>hello   <b>world</b></p>")
        resp = await api_artifacts_list(_request(query={"snippet": "1"}))
        art = _json_body(resp)["artifacts"][0]
        # Tags stripped, whitespace collapsed.
        assert art["snippet"] == "hello world"

    @pytest.mark.asyncio
    async def test_snippet_truncated_and_bounded(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="a", content="word " * 200)
        resp = await api_artifacts_list(_request(query={"snippet": "1"}))
        snippet = _json_body(resp)["artifacts"][0]["snippet"]
        assert 0 < len(snippet) <= 160

    @pytest.mark.asyncio
    async def test_snippet_strips_markdown(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(
            name="Doc",
            kind="markdown",
            content="# Title\n\n**Bold** and _italic_ and `code` and [link](http://x)\n- item",
        )
        resp = await api_artifacts_list(_request(query={"snippet": "1"}))
        snip = _json_body(resp)["artifacts"][0]["snippet"]
        assert not any(ch in snip for ch in "#*_`")
        for word in ("Title", "Bold", "italic", "code", "link", "item"):
            assert word in snip

    @pytest.mark.asyncio
    async def test_snippet_drops_a_link_url_holding_a_balanced_pair(
        self, isolated_store, patch_restricted
    ) -> None:
        isolated_store.create(
            name="Doc",
            kind="markdown",
            content="See [Python](https://en.wikipedia.org/wiki/Python_(programming_language)) docs",
        )
        resp = await api_artifacts_list(_request(query={"snippet": "1"}))
        assert _json_body(resp)["artifacts"][0]["snippet"] == "See Python docs"

    @pytest.mark.asyncio
    async def test_content_match_finds_by_content(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="Alpha", content="the quick brown fox")
        isolated_store.create(name="Beta", content="nothing here")
        resp = await api_artifacts_list(_request(query={"q": "brown", "content": "1"}))
        assert [a["slug"] for a in _json_body(resp)["artifacts"]] == ["alpha"]

    @pytest.mark.asyncio
    async def test_content_snippet_is_match_centered(
        self, isolated_store, patch_restricted
    ) -> None:
        content = "line one\nline two\nHERE is the MATCH keyword\nline four\nline five\nline six"
        isolated_store.create(name="Doc", content=content, kind="markdown")
        resp = await api_artifacts_list(
            _request(query={"q": "match", "content": "1", "snippet": "1"})
        )
        snip = _json_body(resp)["artifacts"][0]["snippet"]
        lines = snip.split("\n")
        assert len(lines) <= 5
        assert "match" in snip.lower()  # matched term present (frontend highlights it)
        assert "line two" in snip and "line four" in snip  # a line before and after

    @pytest.mark.asyncio
    async def test_content_match_finds_by_tag(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="Alpha", content="x", tags=["ops"])
        isolated_store.create(name="Beta", content="x")
        resp = await api_artifacts_list(_request(query={"q": "ops", "content": "1"}))
        assert [a["slug"] for a in _json_body(resp)["artifacts"]] == ["alpha"]

    @pytest.mark.asyncio
    async def test_content_match_finds_by_description(
        self, isolated_store, patch_restricted
    ) -> None:
        isolated_store.create(name="Alpha", content="x", description="review dashboard")
        isolated_store.create(name="Beta", content="x")
        resp = await api_artifacts_list(_request(query={"q": "dashboard", "content": "1"}))
        assert [a["slug"] for a in _json_body(resp)["artifacts"]] == ["alpha"]

    @pytest.mark.asyncio
    async def test_q_without_content_flag_is_name_only(
        self, isolated_store, patch_restricted
    ) -> None:
        # A content hit must NOT match unless ?content=1 is set.
        isolated_store.create(name="Alpha", content="the quick brown fox")
        resp = await api_artifacts_list(_request(query={"q": "brown"}))
        assert _json_body(resp)["artifacts"] == []

    @pytest.mark.asyncio
    async def test_content_search_follows_an_external_edit_of_a_linked_file(
        self, isolated_store, patch_restricted, tmp_path: Path
    ) -> None:
        # A live pointer reads its file on every get, so an edit made outside
        # the store changes the content without moving version or updated_at.
        src = tmp_path / "notes.md"
        src.write_text("# notes\nalphaword here\n", encoding="utf-8")
        art = isolated_store.create(
            name="Linked notes", content=src.read_text(), source_path=str(src)
        )
        assert not art.source_copy_only

        async def _found(word: str) -> list[str]:
            resp = await api_artifacts_list(_request(query={"q": word, "content": "1"}))
            return [a["slug"] for a in _json_body(resp)["artifacts"]]

        assert await _found("alphaword") == [art.slug]
        src.write_text("# notes\nbetaword here plus more\n", encoding="utf-8")
        assert "betaword" in (isolated_store.get(art.slug).content or "")
        assert (await _found("betaword"), await _found("alphaword")) == ([art.slug], [])

    @pytest.mark.asyncio
    async def test_prefix_snippet_follows_an_external_edit_of_a_linked_file(
        self, isolated_store, patch_restricted, tmp_path: Path
    ) -> None:
        src = tmp_path / "notes.md"
        src.write_text("alphaword here", encoding="utf-8")
        isolated_store.create(name="Linked notes", content=src.read_text(), source_path=str(src))

        async def _snippet() -> str:
            resp = await api_artifacts_list(_request(query={"snippet": "1"}))
            return _json_body(resp)["artifacts"][0]["snippet"]

        assert await _snippet() == "alphaword here"
        src.write_text("betaword here plus more", encoding="utf-8")
        assert await _snippet() == "betaword here plus more"

    @pytest.mark.asyncio
    async def test_filter_by_tag(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="a", content="x")
        isolated_store.create(name="b", content="x", tags=["op"])
        resp = await api_artifacts_list(_request(query={"tag": "op"}))
        body = _json_body(resp)
        assert {a["slug"] for a in body["artifacts"]} == {"b"}

    @pytest.mark.asyncio
    async def test_filter_by_kind(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="a", content="x", kind="widget")
        isolated_store.create(name="b", content="x", kind="markdown")
        resp = await api_artifacts_list(_request(query={"kind": "markdown"}))
        body = _json_body(resp)
        assert {a["slug"] for a in body["artifacts"]} == {"b"}

    @pytest.mark.asyncio
    async def test_filter_by_q(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="CR queue", content="x")
        isolated_store.create(name="Tickets", content="x")
        resp = await api_artifacts_list(_request(query={"q": "queue"}))
        body = _json_body(resp)
        assert {a["slug"] for a in body["artifacts"]} == {"cr-queue"}

    # ── ?session= (in-session Artifacts tab) ────────────────────────────────

    @pytest.mark.asyncio
    async def test_filter_by_session(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="mine", content="x", session_key="dashboard:chat-1")
        isolated_store.create(name="theirs", content="x", session_key="dashboard:chat-2")
        resp = await api_artifacts_list(_request(query={"session": "dashboard:chat-1"}))
        assert {a["slug"] for a in _json_body(resp)["artifacts"]} == {"mine"}

    @pytest.mark.asyncio
    async def test_absent_session_does_not_scope(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="mine", content="x", session_key="dashboard:chat-1")
        isolated_store.create(name="orphan", content="x")
        resp = await api_artifacts_list(_request())
        assert len(_json_body(resp)["artifacts"]) == 2

    @pytest.mark.asyncio
    async def test_empty_session_matches_only_unattributed(
        self, isolated_store, patch_restricted
    ) -> None:
        """``?session=`` is the no-origin bucket, distinct from "don't scope"."""
        isolated_store.create(name="mine", content="x", session_key="dashboard:chat-1")
        isolated_store.create(name="orphan", content="x")
        resp = await api_artifacts_list(_request(query={"session": ""}))
        assert {a["slug"] for a in _json_body(resp)["artifacts"]} == {"orphan"}

    @pytest.mark.asyncio
    async def test_malformed_session_returns_nothing_not_the_no_origin_bucket(
        self, isolated_store, patch_restricted
    ) -> None:
        """An invalid key must match NOTHING — not the ``""`` bucket, not everything.

        The unattributed artifact here is load-bearing: every ``artifact_save``
        from the MCP path stores ``session_key=""``, so a validation miss that
        collapsed to ``""`` would hand the caller a FOREIGN artifact list. With
        only attributed fixtures this test passes either way.
        """
        isolated_store.create(name="mine", content="x", session_key="dashboard:chat-1")
        isolated_store.create(name="other", content="x", session_key="dashboard:chat-2")
        isolated_store.create(name="unattributed", content="x")  # session_key=""
        resp = await api_artifacts_list(_request(query={"session": "../../etc/passwd"}))
        assert _json_body(resp)["artifacts"] == []

    @pytest.mark.asyncio
    async def test_over_long_session_key_does_not_leak_another_session(
        self, isolated_store, patch_restricted
    ) -> None:
        """A >128-char slot key is REAL, not hostile — it must not return foreign rows.

        The artifact companion-chat flow names a slot ``Artifact: <name>`` and
        artifact names run to ``MAX_NAME_LEN`` (200), so a slot key can exceed the
        session-key grammar's 128-char cap. The write side stores that key
        verbatim, so its artifacts exist; the read side must either find them or
        find nothing — never someone else's.
        """
        long_slot = "chat-1-" + "x" * 140
        assert len(long_slot) > 128
        isolated_store.create(name="mine", content="x", session_key=long_slot)
        isolated_store.create(name="unattributed", content="x")  # session_key=""
        resp = await api_artifacts_list(_request(query={"session": long_slot}))
        slugs = {a["slug"] for a in _json_body(resp)["artifacts"]}
        assert "unattributed" not in slugs, "must not fall back to the no-origin bucket"

    # ── ?touched_by= (involvement scope: created OR read OR iterated) ───────

    @pytest.mark.asyncio
    async def test_touched_by_matches_originating_session(
        self, isolated_store, patch_restricted
    ) -> None:
        isolated_store.create(name="mine", content="x", session_key="chat-1")
        isolated_store.create(name="theirs", content="x", session_key="chat-2")
        resp = await api_artifacts_list(_request(query={"touched_by": "chat-1"}))
        assert {a["slug"] for a in _json_body(resp)["artifacts"]} == {"mine"}

    @pytest.mark.asyncio
    async def test_touched_by_matches_a_session_that_only_read_it(
        self, isolated_store, patch_restricted
    ) -> None:
        """The point of the filter: consumption counts, not just authorship.

        ``?session=`` cannot answer this — the artifact was authored by nobody
        and chat-1 only left a ``referenced`` breadcrumb on it.
        """
        isolated_store.create(name="read-only", content="x", slug="read-only")
        isolated_store.record_impression("read-only", by="agent", session_id="chat-1")
        resp = await api_artifacts_list(_request(query={"touched_by": "chat-1"}))
        assert {a["slug"] for a in _json_body(resp)["artifacts"]} == {"read-only"}
        # The origin-only filter still reports nothing, which is why both exist.
        resp2 = await api_artifacts_list(_request(query={"session": "chat-1"}))
        assert _json_body(resp2)["artifacts"] == []

    @pytest.mark.asyncio
    async def test_touched_by_matches_a_session_that_iterated_on_it(
        self, isolated_store, patch_restricted
    ) -> None:
        isolated_store.create(name="edited", content="v1", slug="edited")
        isolated_store.update(
            "edited", content="v2", session_id="chat-9", actor="agent", snapshot=True
        )
        resp = await api_artifacts_list(_request(query={"touched_by": "chat-9"}))
        assert {a["slug"] for a in _json_body(resp)["artifacts"]} == {"edited"}

    @pytest.mark.asyncio
    async def test_touched_by_excludes_untouched_artifacts(
        self, isolated_store, patch_restricted
    ) -> None:
        isolated_store.create(name="mine", content="x", session_key="chat-1")
        isolated_store.create(name="stranger", content="x", session_key="chat-2")
        isolated_store.create(name="orphan", content="x")
        resp = await api_artifacts_list(_request(query={"touched_by": "chat-1"}))
        assert {a["slug"] for a in _json_body(resp)["artifacts"]} == {"mine"}

    @pytest.mark.asyncio
    async def test_empty_touched_by_does_not_scope(self, isolated_store, patch_restricted) -> None:
        """``?touched_by=`` is a no-op, NOT the no-origin bucket.

        Unlike ``?session=`` there is no useful "nobody touched it" view, so an
        empty value must not silently filter the list down to unattributed rows.
        """
        isolated_store.create(name="mine", content="x", session_key="chat-1")
        isolated_store.create(name="orphan", content="x")
        resp = await api_artifacts_list(_request(query={"touched_by": ""}))
        assert len(_json_body(resp)["artifacts"]) == 2

    @pytest.mark.asyncio
    async def test_malformed_touched_by_returns_nothing(
        self, isolated_store, patch_restricted
    ) -> None:
        """A grammar miss must match zero rows, never fall back to everything.

        The unattributed fixture is present so a collapse-to-"" bug can't pass.
        """
        isolated_store.create(name="mine", content="x", session_key="chat-1")
        isolated_store.create(name="orphan", content="x")
        resp = await api_artifacts_list(_request(query={"touched_by": "../../etc/passwd"}))
        assert _json_body(resp)["artifacts"] == []

    # ── ?pinned= ────────────────────────────────────────────────────────────

    @pytest.mark.asyncio
    async def test_filter_pinned_true(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="starred", content="x")
        isolated_store.create(name="plain", content="x")
        isolated_store.set_pinned("starred", True)
        resp = await api_artifacts_list(_request(query={"pinned": "1"}))
        assert {a["slug"] for a in _json_body(resp)["artifacts"]} == {"starred"}

    @pytest.mark.asyncio
    async def test_filter_pinned_false(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="starred", content="x")
        isolated_store.create(name="plain", content="x")
        isolated_store.set_pinned("starred", True)
        resp = await api_artifacts_list(_request(query={"pinned": "0"}))
        assert {a["slug"] for a in _json_body(resp)["artifacts"]} == {"plain"}

    @pytest.mark.asyncio
    async def test_unrecognized_pinned_value_does_not_scope(
        self, isolated_store, patch_restricted
    ) -> None:
        """``?pinned=yep`` must not be read as False and silently hide starred items."""
        isolated_store.create(name="starred", content="x")
        isolated_store.create(name="plain", content="x")
        isolated_store.set_pinned("starred", True)
        resp = await api_artifacts_list(_request(query={"pinned": "yep"}))
        assert len(_json_body(resp)["artifacts"]) == 2


class TestListForAnApp:
    """An app's list carries records only: no ``snippet``, and no search of a body.

    With ``content=1`` its ``q`` still reads the name, tags and description, which its
    rows carry anyway.

    The app claim is what token auth publishes for an app token, and for the internal
    secret from a session an app owns. Every other caller keeps both options.
    """

    BODY = "line one\nline two\nPROJECT-CODENAME is INERT-42\nline four\nline five\n"
    APP_CLAIMS = [
        {"app": "ledger-lens", "auth_token": "t"},
        {"app": "ledger-lens", "internal_auth": True},
    ]
    OTHER_CLAIMS = [
        {"internal_auth": True},
        {"app": "local-grant:abc123", "auth_token": "t"},
        {"app": "Not A Name", "auth_token": "t"},
        {"app": 7},
        {"app": None},
    ]

    @staticmethod
    def _as(claims: dict, query: dict):
        req = _request(query=query)
        req.get = lambda key, default=None: claims.get(key, default)
        return req

    @staticmethod
    def _library(store) -> None:
        store.create(name="Owner plan", content=TestListForAnApp.BODY, kind="markdown")
        store.create(
            name="Lens report",
            content="app report text\n",
            kind="markdown",
            tags=["archive"],
            description="codename summary",
            created_by_app="ledger-lens",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("claims", APP_CLAIMS, ids=["token", "owned-session"])
    @pytest.mark.parametrize("flag", ["1", "true", "yes", "TRUE"])
    async def test_an_app_gets_no_snippet_of_any_artifact(
        self, claims, flag, isolated_store, patch_restricted
    ) -> None:
        self._library(isolated_store)
        resp = await api_artifacts_list(self._as(claims, {"snippet": flag}))
        rows = _json_body(resp)["artifacts"]
        assert sorted(r["slug"] for r in rows) == ["lens-report", "owner-plan"]
        assert all("snippet" not in r for r in rows)
        assert "INERT-42" not in resp.body.decode() and "app report" not in resp.body.decode()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("claims", APP_CLAIMS, ids=["token", "owned-session"])
    @pytest.mark.parametrize(
        ("q", "found"),
        [
            ("inert-42", []),  # in a body only
            ("report text", []),  # in the app's own body only
            ("codename", ["lens-report"]),  # in a description; also in another body
            ("summary app", []),  # runs from a description into the body after it
            ("archive", ["lens-report"]),  # in a tag only
            ("summary ", ["lens-report"]),  # the end of a description, as on main
            ("lens", ["lens-report"]),  # in a name
            ("plan", ["owner-plan"]),  # in a name
        ],
    )
    async def test_an_app_search_reads_the_record_and_never_a_body(
        self, claims, q, found, isolated_store, patch_restricted
    ) -> None:
        self._library(isolated_store)
        query = {"q": q, "content": "1", "snippet": "1"}
        resp = await api_artifacts_list(self._as(claims, query))
        rows = _json_body(resp)["artifacts"]
        assert [r["slug"] for r in rows] == found
        assert all("snippet" not in r for r in rows)
        # Each row is the one a caller that is no app gets for the same search.
        other = await api_artifacts_list(_request(query={"q": q, "content": "1"}))
        assert rows == [r for r in _json_body(other)["artifacts"] if r["slug"] in found]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "query", [{}, {"tag": "archive"}, {"q": "plan"}, {"kind": "markdown"}, {"content": "1"}]
    )
    async def test_an_app_list_without_the_options_is_the_owners_list(
        self, query, isolated_store, patch_restricted
    ) -> None:
        self._library(isolated_store)
        as_app = await api_artifacts_list(self._as(self.APP_CLAIMS[0], query))
        as_owner = await api_artifacts_list(_request(query=query))
        assert as_app.status == as_owner.status == 200
        assert _json_body(as_app) == _json_body(as_owner)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "claims", OTHER_CLAIMS, ids=["internal", "crew-api-grant", "no-app-name", "int", "none"]
    )
    async def test_a_caller_that_is_no_app_keeps_both_options(
        self, claims, isolated_store, patch_restricted
    ) -> None:
        self._library(isolated_store)
        prefix = await api_artifacts_list(self._as(claims, {"snippet": "1"}))
        snippets = {r["slug"]: r["snippet"] for r in _json_body(prefix)["artifacts"]}
        assert snippets["owner-plan"].startswith("line one line two PROJECT-CODENAME")
        assert snippets["lens-report"] == "app report text"
        query = {"q": "inert-42", "content": "1", "snippet": "1"}
        (row,) = _json_body(await api_artifacts_list(self._as(claims, query)))["artifacts"]
        assert row["slug"] == "owner-plan"
        assert row["snippet"].split("\n") == self.BODY.split("\n")[:-1]
        by_description = {"q": "codename summary", "content": "1"}
        rows = _json_body(await api_artifacts_list(self._as(claims, by_description)))["artifacts"]
        assert [r["slug"] for r in rows] == ["lens-report"]


# ── Create ──────────────────────────────────────────────────────────────────


class TestCreate:
    @pytest.mark.asyncio
    async def test_creates_artifact(self, isolated_store, patch_restricted) -> None:
        body = {"name": "Hello", "content": "<p>hello</p>", "tags": ["greeting"]}
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 201
        result = _json_body(resp)
        assert result["slug"] == "hello"
        assert result["version"] == 1
        assert result["content"] == "<p>hello</p>"
        # Persisted on disk.
        assert (isolated_store.root / "hello" / "current.html").exists()

    @pytest.mark.asyncio
    async def test_an_import_a_read_would_redact_is_refused_and_nothing_is_stored(
        self, isolated_store, patch_restricted
    ) -> None:
        body = {
            "name": "Notes",
            "content": f"token: {github_classic()}",
            "kind": "text",
            "refuse_redacted": True,
        }
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 400
        assert _json_body(resp)["code"] == "content_redacted"
        assert _json_body(await api_artifacts_list(_request()))["artifacts"] == []
        # The same text saved by a tool that did not ask for the check is kept.
        body["refuse_redacted"] = False
        assert (await api_artifacts_create(_request(body=body))).status == 201
        clean = {"name": "Plain", "content": "hello", "kind": "text", "refuse_redacted": True}
        assert (await api_artifacts_create(_request(body=clean))).status == 201

    @pytest.mark.asyncio
    async def test_an_import_of_a_file_is_judged_on_the_files_own_bytes(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        """On the first save and on a save over the artifact that file already has."""
        src = linkable_project / "notes.md"
        src.write_text(f"token: {github_classic()}", encoding="utf-8")
        body = {
            "name": "notes",
            "content": "nothing secret",
            "kind": "markdown",
            "source_path": str(src),
            "refuse_redacted": True,
        }
        refused = await api_artifacts_create(_request(body=body))
        assert (refused.status, _json_body(refused)["code"]) == (400, "content_redacted")
        assert _json_body(await api_artifacts_list(_request()))["artifacts"] == []
        src.write_text("# plain", encoding="utf-8")
        saved = await api_artifacts_create(_request(body=body))
        assert saved.status == 201
        src.write_text(f"token: {github_classic()}", encoding="utf-8")
        assert (await api_artifacts_create(_request(body=body))).status == 400
        assert isolated_store.get(_json_body(saved)["slug"]).version == 1

    @pytest.mark.asyncio
    async def test_validation_error_returns_400(self, isolated_store, patch_restricted) -> None:
        body = {"name": "", "content": "x"}
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 400
        assert "name" in _json_body(resp)["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source", [["dashboard"], {"a": 1}], ids=["list", "dict"])
    async def test_a_list_or_object_source_returns_400(
        self, isolated_store, patch_restricted, source
    ) -> None:
        body = {"name": "x", "content": "a", "slug": "kept-out", "source": source}
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 400
        assert _json_body(resp)["error"].startswith("source must be str")
        assert not (isolated_store.root / "kept-out").exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("folder", [None, "Pictures"], ids=["unfiled", "filed"])
    async def test_a_text_image_returns_400_and_stores_nothing(
        self, isolated_store, patch_restricted, folder
    ) -> None:
        body = {"name": "x", "content": "data:image/png;base64,iVBORw0KGgo=", "kind": "image"}
        body |= {"slug": "kept-out", "folder": folder}
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 400
        error = _json_body(resp)["error"]
        assert "cannot be saved from text" in error
        assert "![alt](/absolute/path.png)" in error
        assert not (isolated_store.root / "kept-out").exists()

    @pytest.mark.asyncio
    async def test_duplicate_slug_returns_409(self, isolated_store, patch_restricted) -> None:
        body = {"name": "x", "content": "a", "slug": "taken"}
        await api_artifacts_create(_request(body=body))
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 409

    @pytest.mark.asyncio
    async def test_save_carries_theme_contrast_warning(
        self, isolated_store, patch_restricted
    ) -> None:
        # Computed HERE at the convergence point (same relay pattern as
        # slug_collided_with) so the CLI and MCP clients both hear the same
        # verdict — the MCP-layer hint alone missed the CLI path.
        body = {"name": "Perf", "content": '<div style="color:#111">x</div>', "kind": "widget"}
        created = _json_body(await api_artifacts_create(_request(body=body)))
        assert created["theme_contrast_warning"] is True

    @pytest.mark.asyncio
    async def test_save_warning_silent_for_theme_aware_content(
        self, isolated_store, patch_restricted
    ) -> None:
        # The recommended fallback form carries a hex literal AND var(--…);
        # theme-aware content must not flag.
        body = {
            "name": "Perf2",
            "content": '<div style="color:var(--text,#111);background:var(--bg,#fff)">x</div>',
            "kind": "widget",
        }
        created = _json_body(await api_artifacts_create(_request(body=body)))
        assert created["theme_contrast_warning"] is False

    @pytest.mark.asyncio
    async def test_promoted_save_scans_persisted_content_not_body(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        # A linked-file save persists the SERVER-read bytes (promotion), so
        # the verdict must come from art.content -- a client body that lost
        # the colors (stale preview / redaction) must not suppress it.
        src = linkable_project / "page.html"
        src.write_text('<body style="color:#111">x</body>', encoding="utf-8")
        body = {
            "name": "page",
            "content": "<body>stale preview without colors</body>",
            "kind": "html",
            "source": "manual",
            "source_path": str(src),
        }
        created = _json_body(await api_artifacts_create(_request(body=body)))
        assert created["content"] == '<body style="color:#111">x</body>'
        assert created["theme_contrast_warning"] is True

    @pytest.mark.asyncio
    async def test_suffixed_slug_is_reported_in_the_response(
        self, isolated_store, patch_restricted
    ) -> None:
        # The CLI and the MCP tool are both HTTP clients, so the collision only
        # reaches them if the create response carries it.
        body = {"name": "Run Summary", "content": "first"}
        first = _json_body(await api_artifacts_create(_request(body=body)))
        assert first["slug"] == "run-summary"
        assert first["slug_collided_with"] == ""

        second = _json_body(await api_artifacts_create(_request(body=body)))
        assert second["slug"] == "run-summary-2"
        assert second["slug_collided_with"] == "run-summary"

    @pytest.mark.asyncio
    async def test_an_explicit_slug_reports_no_collision(
        self, isolated_store, patch_restricted
    ) -> None:
        # An explicit slug differs from the name-derived one by intent; the store
        # refuses a taken one outright, so comparing the two here would invent a
        # collision that never happened.
        body = {"name": "Run Summary", "content": "a", "slug": "chosen-by-hand"}
        created = _json_body(await api_artifacts_create(_request(body=body)))
        assert created["slug"] == "chosen-by-hand"
        assert created["slug_collided_with"] == ""

    @pytest.mark.asyncio
    async def test_the_collision_report_is_create_only(
        self, isolated_store, patch_restricted
    ) -> None:
        # It describes one create call, so a later read must not carry it —
        # otherwise every GET and LIST ships a permanently empty field.
        body = {"name": "Run Summary", "content": "a"}
        await api_artifacts_create(_request(body=body))
        fetched = _json_body(await api_artifact_detail(_request(match={"slug": "run-summary"})))
        # Positive control: this is a real artifact payload, so the absence below
        # is a fact about the field and not about a failed read.
        assert fetched["slug"] == "run-summary"
        assert "slug_collided_with" not in fetched

    @pytest.mark.asyncio
    async def test_restricted_session_denied(self, isolated_store, patch_restricted) -> None:
        body = {"name": "x", "content": "a"}
        resp = await api_artifacts_create(_request(body=body, restricted=True))
        assert resp.status == 403

    @pytest.mark.asyncio
    async def test_invalid_json(self, isolated_store, patch_restricted) -> None:
        resp = await api_artifacts_create(_request(body=b"{not json"))
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_oversized_body(self, isolated_store, patch_restricted) -> None:
        big = b"x" * (_MAX_BODY_BYTES + 1)
        resp = await api_artifacts_create(_request(body=big))
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_artifact_error_fallback_returns_500(
        self, isolated_store, patch_restricted, monkeypatch
    ) -> None:
        # store.create() raising the base ArtifactError (e.g. a sensitive-path
        # refusal from _write_text() that fires after the duplicate-slug check
        # passes) must be distinguished from ArtifactAlreadyExistsError:
        # duplicates are 409, all other store errors are 500.
        from kiro_crew.artifacts import ArtifactError

        def _boom(*_a, **_kw):
            raise ArtifactError("refusing to write sensitive path: ~/.aws/credentials")

        monkeypatch.setattr(isolated_store, "create", _boom)
        body = {"name": "x", "content": "a"}
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 500
        assert "sensitive path" in _json_body(resp)["error"]

    # ── source_path auto-dedup (Phase 6) ──────────────────────
    # NB: dedup keys on the STORED source_path, and only a LINK verdict stores
    # one — a disposable file is copied with no pointer at all. These tests
    # therefore promote from a real project (``linkable_project``); the
    # copy-verdict behavior is pinned in TestPromoteVerdict below.
    @pytest.mark.asyncio
    async def test_first_save_with_source_path_creates_201(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        src = linkable_project / "brd.md"
        src.write_text("# v1", encoding="utf-8")
        body = {
            "name": "brd",
            "content": "# v1",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(src),
        }
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 201
        result = _json_body(resp)
        assert result["version"] == 1
        assert result["source_path"] == str(src)
        assert result["source_root"] == str(linkable_project)

    @pytest.mark.asyncio
    async def test_resave_with_same_source_path_silently_bumps_to_200(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        src = linkable_project / "brd.md"
        src.write_text("# v1", encoding="utf-8")
        body = {
            "name": "brd",
            "content": "# v1",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(src),
        }
        first = await api_artifacts_create(_request(body=body))
        assert first.status == 201
        slug = _json_body(first)["slug"]
        # Same path, so the backend bumps the existing artifact's version rather
        # than creating a parallel duplicate. The bytes come from the FILE, not
        # from the request: a promotion names a file, and the dashboard's own
        # preview of that file is redacted and possibly truncated, so anything
        # the client echoes back cannot be trusted as the artifact's content.
        # (Editing an artifact's body is api_artifact_update's job, not this
        # endpoint's.)
        src.write_text("# v2 from disk", encoding="utf-8")
        body2 = {**body, "content": "# client-supplied, must be ignored"}
        second = await api_artifacts_create(_request(body=body2))
        assert second.status == 200  # 200 = bumped, 201 = created new
        result = _json_body(second)
        assert result["slug"] == slug
        assert result["version"] == 2
        assert result["content"] == "# v2 from disk"

    @pytest.mark.asyncio
    async def test_resave_of_a_pictureless_image_is_refused_with_directions(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        src = linkable_project / "pic.txt"
        src.write_text("data:image/png;base64,iVBORw0KGgo=", encoding="utf-8")
        body = {"name": "pic", "slug": "pic", "kind": "text", "source_path": str(src)}
        first = await api_artifacts_create(_request(body=body))
        assert first.status == 201
        # A record an older release stored: text under the image kind.
        meta = isolated_store.root / "pic" / "meta.json"
        record = {**json.loads(meta.read_text(encoding="utf-8")), "kind": "image"}
        meta.write_text(json.dumps(record), encoding="utf-8")
        resp = await api_artifacts_create(_request(body={**body, "kind": "image"}))
        assert resp.status == 400
        assert "![alt](/absolute/path.png)" in _json_body(resp)["error"]
        stored = isolated_store.get("pic")
        assert (stored.kind, stored.version) == ("image", 1)

    @pytest.mark.asyncio
    async def test_promotion_ignores_client_content_and_reads_the_source(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        """The dashboard preview is redacted; the artifact must not inherit that.

        ``/api/file-read`` replaces credential-shaped spans with placeholders, so
        persisting the client's copy would bake those placeholders in permanently
        -- and for a COPY there is no live pointer left to recover the real bytes.
        """
        src = linkable_project / "notes.md"
        real = "secret = swordfish-actual"
        src.write_text(real, encoding="utf-8")
        body = {
            "name": "cfg",
            "content": "secret = [REDACTED]",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(src),
        }
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 201
        # The artifact holds the source's bytes. The response shows them as every
        # surfaced copy is shown, with the value masked by the server's own tag, not
        # the client's placeholder.
        assert isolated_store.get(_json_body(resp)["slug"]).content == real
        assert _json_body(resp)["content"] == "secret = [REDACTED: credential]"

    @pytest.mark.asyncio
    async def test_promotion_of_an_oversized_source_is_refused_not_a_500(
        self, isolated_store, patch_restricted, linkable_project, monkeypatch
    ) -> None:
        # FileTooLargeError is not an OSError subclass, so an oversized source
        # escaped the promotion read as an unhandled exception and surfaced as a
        # 500. It must come back as a refusal the caller can show.
        from kiro_crew.dashboard.handlers import artifacts as _handlers

        src = linkable_project / "big.md"
        src.write_text("plenty of bytes here", encoding="utf-8")
        # The promotion read passes MAX_CONTENT_BYTES as its max_bytes, so that is
        # the cap that decides FileTooLargeError here.
        monkeypatch.setattr(_handlers, "MAX_CONTENT_BYTES", 4, raising=False)
        body = {
            "name": "big",
            "content": "ignored",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(src),
        }
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_copy_outside_allowed_roots_is_refused(
        self, isolated_store, patch_restricted, linkable_project, tmp_path_factory, monkeypatch
    ) -> None:
        """A copy outside the store's roots is refused, not silently downgraded.

        The server-side promotion read is confined to the artifact's authorizing
        root. A COPY has no project root, so if the path were kept the
        confinement would degrade to the file's OWN directory -- always a
        tautology -- and ``POST /api/artifacts {"source_path": "/etc/passwd"}``
        would read any process-readable file and persist its bytes. Outside the
        allowed roots the pointer is dropped and no server-side read happens, so
        what lands is the client's own (redacted, confined) copy.
        """
        # The allowed-roots set is NARROWED for this test instead of hunting for a
        # directory that happens to sit outside it. On Windows the temp dir lives
        # under the user profile, which IS an allowed root, so "a sibling of
        # tmp_path" is outside the roots on Linux and inside them on Windows --
        # the barrier itself is what is under test, not the platform's temp
        # layout.
        outside = tmp_path_factory.mktemp("outside") / "elsewhere.md"
        outside.write_text("BYTES THE SERVER MUST NOT READ", encoding="utf-8")
        monkeypatch.setattr(
            type(isolated_store),
            "allowed_source_roots",
            lambda self, source_root="": [Path(isolated_store.root)],
        )
        body = {
            "name": "loose",
            "content": "client copy",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(outside),
        }
        # REFUSED outright. Dropping the pointer but keeping the client's body was
        # not enough: that body came from /api/file-read, which redacts, so the
        # artifact would have silently stored placeholders as its real content.
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 400
        assert "outside the locations" in _json_body(resp).get("error", "")

    @pytest.mark.asyncio
    async def test_a_marked_file_in_a_moved_downloads_is_copied_not_refused(
        self, isolated_store, patch_restricted, linkable_project, tmp_path, monkeypatch
    ) -> None:
        """A moved Windows Downloads is the user's own folder: copy it, do not 400."""
        from kiro_crew import artifact_source

        moved = tmp_path / "moved" / "Downloads"
        moved.mkdir(parents=True)
        (moved / "Makefile").write_text("all:\n", encoding="utf-8")
        note = moved / "notes.md"
        note.write_text("# notes", encoding="utf-8")
        monkeypatch.setattr(
            type(isolated_store),
            "allowed_source_roots",
            lambda self, source_root="": [Path(isolated_store.root)],
        )
        monkeypatch.setattr(
            artifact_source,
            "windows_known_folder",
            lambda fid, verify=True: (
                str(moved) if fid == artifact_source._FOLDERID_DOWNLOADS else None
            ),
        )
        body = {
            "name": "moved",
            "content": "# notes",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(note),
        }
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 201

    @pytest.mark.asyncio
    async def test_promotion_of_a_vanished_source_keeps_no_pointer(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        # A vanished source degrades to a PLAIN save: the verdict declines to
        # confirm the path (it must not leak whether a given file exists), so no
        # server-side read happens and the client's body is kept as ordinary
        # content. What must NOT happen is the artifact keeping a source pointer
        # it could later present as a live link to a file it never read.
        body = {
            "name": "gone",
            "content": "# stale client copy",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(linkable_project / "not-there.md"),
        }
        resp = await api_artifacts_create(_request(body=body))
        assert resp.status == 201
        result = _json_body(resp)
        assert result["content"] == "# stale client copy"
        assert not result.get("source_path")

    @pytest.mark.asyncio
    async def test_resave_with_different_source_path_creates_new(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        a = linkable_project / "a.md"
        b = linkable_project / "b.md"
        a.write_text("x", encoding="utf-8")
        b.write_text("y", encoding="utf-8")
        body1 = {
            "name": "a",
            "content": "x",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(a),
        }
        await api_artifacts_create(_request(body=body1))
        body2 = {
            "name": "b",
            "content": "y",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(b),
        }
        resp = await api_artifacts_create(_request(body=body2))
        assert resp.status == 201  # different path → new artifact
        assert _json_body(resp)["version"] == 1

    @pytest.mark.asyncio
    async def test_save_without_source_path_never_dedups(
        self, isolated_store, patch_restricted
    ) -> None:
        # Chat-backed widgets are saved without source_path. Two saves of
        # the same widget content must produce two separate artifacts —
        # NOT silently merge into one — because a chat-backed artifact's
        # identity is its slug, not its source. Regression guard for the
        # bug alice hit where a markdown file's "Add to artifacts" was
        # matching an already-saved widget because the lookup degraded
        # to "first artifact in list".
        body = {"name": "widget", "content": "<p>hi</p>", "kind": "widget", "source": "chat"}
        first = await api_artifacts_create(_request(body=body))
        second = await api_artifacts_create(_request(body=body))
        assert first.status == 201
        assert second.status == 201  # both genuine creates
        assert _json_body(first)["slug"] != _json_body(second)["slug"]

    @pytest.mark.asyncio
    async def test_mcp_dedup_resave_tags_event_as_agent(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        # The dedup path must not hardcode actor='user': it infers actor from
        # X-Internal-Secret like api_artifact_update, so an MCP-driven re-save
        # appears on the activity timeline as 'iterated by agent', not
        # 'edited by user'.
        src = linkable_project / "brd.md"
        src.write_text("# v1", encoding="utf-8")
        body = {
            "name": "brd",
            "content": "# v1",
            "kind": "markdown",
            "source": "manual",
            "source_path": str(src),
        }
        first = await api_artifacts_create(_request(body=body))
        assert first.status == 201
        body2 = {**body, "content": "# v2 from agent"}
        second = await api_artifacts_create(
            _request(
                body=body2,
                extra_headers={"X-Internal-Secret": "fake"},
            )
        )
        assert second.status == 200
        slug = _json_body(second)["slug"]
        # Latest event should be 'iterated' (agent), not 'edited' (user).
        art = isolated_store.get(slug)
        latest_event = art.events[-1]
        assert latest_event["type"] == "iterated"
        assert latest_event["by"] == "agent"


# ── Promote verdict: copy vs link on POST /api/artifacts ──────────────────────


class TestPromoteVerdict:
    """``POST /api/artifacts`` runs ``source_path`` through the classifier.

    Before this, the raw request string was stored unvalidated — so a project
    file outside ``$HOME`` became a pointer the store then refused to read, and
    the artifact silently served a stale snapshot while looking healthy.
    """

    @pytest.mark.asyncio
    async def test_project_file_is_linked_with_its_root(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        src = linkable_project / "spec.md"
        src.write_text("# live", encoding="utf-8")
        resp = await api_artifacts_create(
            _request(body={"name": "spec", "content": "# live", "source_path": str(src)})
        )
        assert resp.status == 201
        stored = isolated_store.get(_json_body(resp)["slug"])
        assert stored.source_path == str(src)
        assert stored.source_root == str(linkable_project)

    @pytest.mark.asyncio
    async def test_linked_artifact_reads_live_file(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        # End-to-end proof the recorded root actually authorizes the read: edit
        # the file behind the artifact's back and the GET must see it.
        src = linkable_project / "spec.md"
        src.write_text("# live", encoding="utf-8")
        created = await api_artifacts_create(
            _request(body={"name": "spec", "content": "# live", "source_path": str(src)})
        )
        slug = _json_body(created)["slug"]
        src.write_text("# edited externally", encoding="utf-8")
        resp = await api_artifact_detail(_request(match={"slug": slug}))
        body = _json_body(resp)
        assert body["content"] == "# edited externally"
        assert body["source_missing"] is False

    @pytest.mark.asyncio
    async def test_disposable_file_keeps_path_as_dedup_identity(
        self, isolated_store, patch_restricted, disposable_file
    ) -> None:
        resp = await api_artifacts_create(
            _request(
                body={
                    "name": "scratch",
                    "content": "# scratch",
                    "source_path": str(disposable_file),
                }
            )
        )
        assert resp.status == 201
        stored = isolated_store.get(_json_body(resp)["slug"])
        # A copy keeps the path as PROVENANCE + dedup identity -- it is the only
        # key find_by_source_path matches on, so dropping it made a second
        # promotion of the same file mint a duplicate artifact. Liveness is
        # carried by source_copy_only instead, so no dead pointer is created.
        assert stored.source_path == str(disposable_file)
        assert stored.source_root == ""
        assert stored.source_copy_only is True

    @pytest.mark.asyncio
    async def test_promoting_a_disposable_file_twice_does_not_duplicate(
        self, isolated_store, patch_restricted, disposable_file
    ) -> None:
        """The copy verdict must keep dedup identity.

        Regression: when a copy stored no ``source_path`` there was nothing for
        ``find_by_source_path`` to match, so pressing the promote control twice
        on the same scratch file minted two artifacts.
        """
        body = {
            "name": "scratch",
            "content": "# scratch",
            "source_path": str(disposable_file),
        }
        first = await api_artifacts_create(_request(body=dict(body)))
        assert first.status == 201
        second = await api_artifacts_create(_request(body=dict(body)))
        # Same artifact, resolved by source_path -- not a second 201.
        assert second.status == 200
        assert _json_body(second)["slug"] == _json_body(first)["slug"]
        assert len(isolated_store.list()) == 1

    @pytest.mark.asyncio
    async def test_re_promoting_an_edited_disposable_file_bumps_its_text(
        self, isolated_store, patch_restricted, disposable_file
    ) -> None:
        """The file panel's Snapshot of a copy re-promotes the file.

        A copy's own snapshot re-reads only its stored bytes, so the panel relies
        on this dedup bump to carry the file's NEW text (read server-side, not the
        client's body) into a new version of the same artifact.
        """
        first = await api_artifacts_create(
            _request(body={"name": "scratch", "content": "x", "source_path": str(disposable_file)})
        )
        assert first.status == 201
        disposable_file.write_text("# scratch v2", encoding="utf-8")
        isolated_store.update(_json_body(first)["slug"], name="Renamed scratch")
        # The panel sends no name on a re-promote, so the stored one is kept.
        second = await api_artifacts_create(
            _request(body={"content": "stale", "source_path": str(disposable_file)})
        )
        assert second.status == 200
        bumped = _json_body(second)
        assert bumped["slug"] == _json_body(first)["slug"]
        assert bumped["version"] == _json_body(first)["version"] + 1
        assert bumped["content"] == "# scratch v2"
        assert bumped["name"] == "Renamed scratch"

    @pytest.mark.asyncio
    async def test_re_promotion_refuses_a_save_made_after_its_read(
        self, isolated_store, patch_restricted, disposable_file
    ) -> None:
        """``expected_token`` fences the dedup bump like the update route.

        The panel reads the artifact, versions any unversioned edits, then
        re-promotes. A save landing after that read must be refused, not
        overwritten with the file's text.
        """
        first = await api_artifacts_create(
            _request(body={"name": "scratch", "content": "x", "source_path": str(disposable_file)})
        )
        slug = _json_body(first)["slug"]
        read_token = isolated_store.get(slug, assign_token=True).content_token
        isolated_store.update(slug, content="# saved on the artifact page")
        disposable_file.write_text("# scratch v2", encoding="utf-8")
        resp = await api_artifacts_create(
            _request(
                body={
                    "name": "scratch",
                    "content": "stale",
                    "source_path": str(disposable_file),
                    "expected_token": read_token,
                }
            )
        )
        assert resp.status == 409
        assert isolated_store.get(slug).content == "# saved on the artifact page"

    @pytest.mark.asyncio
    async def test_the_source_path_lookup_runs_off_the_event_loop(
        self, isolated_store, patch_restricted, disposable_file, monkeypatch
    ) -> None:
        """The dedup lookup scans every meta.json under the store lock."""
        real_find = isolated_store.find_by_source_path
        threads: list[int] = []

        def _find(*args, **kwargs):
            threads.append(threading.get_ident())
            return real_find(*args, **kwargs)

        monkeypatch.setattr(isolated_store, "find_by_source_path", _find)
        resp = await api_artifacts_create(
            _request(
                body={
                    "name": "scratch",
                    "content": "# scratch",
                    "source_path": str(disposable_file),
                }
            )
        )
        assert resp.status == 201
        assert threads and threading.get_ident() not in threads

    @pytest.mark.asyncio
    async def test_copied_artifact_survives_source_deletion(
        self, isolated_store, patch_restricted, disposable_file
    ) -> None:
        resp = await api_artifacts_create(
            _request(
                body={
                    "name": "scratch",
                    "content": "# scratch",
                    "source_path": str(disposable_file),
                }
            )
        )
        slug = _json_body(resp)["slug"]
        disposable_file.unlink()
        detail = _json_body(await api_artifact_detail(_request(match={"slug": slug})))
        assert detail["content"] == "# scratch"
        assert detail["source_missing"] is False  # nothing was pointing at it

    @pytest.mark.asyncio
    async def test_sensitive_path_is_indistinguishable_from_a_missing_one(
        self, isolated_store, patch_restricted, tmp_path, monkeypatch
    ) -> None:
        """A rejected path must not reveal whether it exists.

        A copy verdict RETAINS source_path, so probing existence before the
        sensitive-path gate would let the response distinguish "this sensitive
        file is here" from "it is not". Both must look identical.
        """
        from kiro_crew.dashboard.handlers import artifacts as art_handlers

        secret = tmp_path / "creds"
        secret.write_text("SECRET", encoding="utf-8")
        monkeypatch.setattr(
            art_handlers.hooks,
            "validate_file_path",
            lambda raw: None if "creds" in str(raw) else str(raw),
        )
        present = await api_artifacts_create(
            _request(body={"name": "a", "content": "x", "source_path": str(secret)})
        )
        absent = await api_artifacts_create(
            _request(
                body={"name": "b", "content": "x", "source_path": str(tmp_path / "creds-gone")}
            )
        )
        assert present.status == absent.status == 201
        # Neither records the path, so the two responses carry the same signal.
        assert isolated_store.get(_json_body(present)["slug"]).source_path == ""
        assert isolated_store.get(_json_body(absent)["slug"]).source_path == ""

    @pytest.mark.asyncio
    async def test_nonexistent_path_is_not_stored(
        self, isolated_store, patch_restricted, linkable_project
    ) -> None:
        resp = await api_artifacts_create(
            _request(body={"name": "ghost", "content": "x", "source_path": "/p/nope.md"})
        )
        assert resp.status == 201
        assert isolated_store.get(_json_body(resp)["slug"]).source_path == ""

    @pytest.mark.asyncio
    async def test_nul_byte_source_path_is_refused_not_a_500(
        self, isolated_store, patch_restricted
    ) -> None:
        """A malformed path must be refused, never crash the request.

        ``os.path.realpath`` raises ``ValueError`` on an embedded NUL byte, which
        would otherwise escape as an HTTP 500.
        """
        resp = await api_artifacts_create(
            _request(body={"name": "x", "content": "c", "source_path": "/tmp/a\x00b.md"})
        )
        assert resp.status == 201
        assert isolated_store.get(_json_body(resp)["slug"]).source_path == ""

    @pytest.mark.asyncio
    async def test_non_string_source_path_is_ignored(
        self, isolated_store, patch_restricted
    ) -> None:
        resp = await api_artifacts_create(
            _request(body={"name": "x", "content": "c", "source_path": 42})
        )
        assert resp.status == 201
        assert isolated_store.get(_json_body(resp)["slug"]).source_path == ""

    @pytest.mark.asyncio
    async def test_request_cannot_nominate_its_own_root(
        self, isolated_store, patch_restricted, tmp_path, monkeypatch
    ) -> None:
        # source_root is never read from the body — only the server-side
        # classifier can set it. Otherwise a caller could authorize any root.
        from kiro_crew import artifact_source

        (tmp_path / "tmp").mkdir()
        monkeypatch.setattr(artifact_source, "_tempdir", lambda: str(tmp_path / "tmp"))
        cap_project_root_walk(monkeypatch, tmp_path)
        loose = tmp_path / "loose" / "doc.md"
        loose.parent.mkdir()
        loose.write_text("x", encoding="utf-8")
        resp = await api_artifacts_create(
            _request(
                body={
                    "name": "x",
                    "content": "x",
                    "source_path": str(loose),
                    "source_root": str(tmp_path),  # attacker-supplied
                }
            )
        )
        assert resp.status == 201
        stored = isolated_store.get(_json_body(resp)["slug"])
        # The path is kept as provenance (it exists), but the ROOT the body
        # tried to nominate is not: only the classifier sets that, and it grants
        # a root solely for an observable git repo. This tree is not one, so the
        # artifact stays a copy no matter what the body claimed.
        assert stored.source_copy_only is True
        assert stored.source_root == ""
        assert stored.source_path == str(loose)
