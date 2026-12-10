"""Tests for ``api_sessions_search`` handler."""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import api_sessions_search
from kiro_crew.history import ConversationLog


def _make_app(log: ConversationLog) -> web.Application:
    # SimpleNamespace documents exactly which DashboardState attributes the
    # handler depends on; adding a new one will raise a clear AttributeError
    # instead of inheriting real DashboardState behavior via __new__.
    from types import SimpleNamespace

    state = SimpleNamespace(conversation_log=log)
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/sessions/search", api_sessions_search)
    return app


class TestSessionsSearchHandler:
    @pytest.mark.asyncio
    async def test_short_query_returns_empty(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", "anything")
        async with TestClient(TestServer(_make_app(log))) as client:
            resp = await client.get("/api/sessions/search?q=a")
            assert resp.status == 200
            assert (await resp.json())["sessions"] == []

    @pytest.mark.asyncio
    async def test_matches_content(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", "discussed TICKET-1234567 today")
        log.append("beta", "user", "unrelated")
        async with TestClient(TestServer(_make_app(log))) as client:
            resp = await client.get("/api/sessions/search?q=TICKET-1234567")
            keys = [s["key"] for s in (await resp.json())["sessions"]]
            assert keys == ["alpha"]

    @pytest.mark.asyncio
    async def test_invalid_limit_falls_back_to_default(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", "hello world")
        async with TestClient(TestServer(_make_app(log))) as client:
            resp = await client.get("/api/sessions/search?q=hello&limit=abc")
            assert resp.status == 200
            assert "sessions" in await resp.json()

    @pytest.mark.asyncio
    async def test_negative_limit_is_clamped(self, tmp_path):
        """Negative limit must be clamped to a positive value."""
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", "hello world")
        async with TestClient(TestServer(_make_app(log))) as client:
            resp = await client.get("/api/sessions/search?q=hello&limit=-1")
            assert resp.status == 200
            assert [s["key"] for s in (await resp.json())["sessions"]] == ["alpha"]

    @pytest.mark.asyncio
    async def test_query_with_control_chars_is_sanitized(self, tmp_path):
        """Null bytes / control chars in ``q`` must not crash the handler."""
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", "hello world")
        async with TestClient(TestServer(_make_app(log))) as client:
            # %00 is a null byte — sanitize_string strips control chars.
            resp = await client.get("/api/sessions/search?q=hello%00")
            assert resp.status == 200
            assert [s["key"] for s in (await resp.json())["sessions"]] == ["alpha"]

    @pytest.mark.asyncio
    async def test_title_is_redacted(self, tmp_path, monkeypatch):
        """LLM-generated titles must be sanitized through redact helpers."""
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", "matches query")
        # Inject a title with a credential-like pattern via monkeypatch
        calls = []

        def _fake_compose(text):
            # Wraps rather than replaces: search matches the redacted text, so the
            # query must still be found in it.
            calls.append(text)
            return ("[REDACTED] " + text, [], [])

        # Patched on the one composed pass that `security.redact` runs: it finds
        # credential and outbound-URL spans together, so this one fake standing in
        # for it is what proves the title goes through both.
        monkeypatch.setattr("kiro_crew.security.pass_compose.compose", _fake_compose)
        async with TestClient(TestServer(_make_app(log))) as client:
            resp = await client.get("/api/sessions/search?q=matches")
            sessions = (await resp.json())["sessions"]
            assert sessions and sessions[0]["title"].startswith("[REDACTED] ")
            assert calls


def _cut(snippet: str, marks: list[list[int]]) -> list[str]:
    units = snippet.encode("utf-16-le")
    return [units[2 * a : 2 * b].decode("utf-16-le") for a, b in marks]


class TestSessionsSearchMarks:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "text, query, expected",
        [
            ("we retry the call because the budget is low", "retry budget", ["retry", "budget"]),
            ("git push --force to main was rejected", "--force", ["--force"]),
            ("wir mögen die STRASSE nicht, Straße", "strasse", ["STRASSE", "Straße"]),
            ("修复了内存问题，另外还有泄漏", "内存泄漏", ["内存", "泄漏"]),
        ],
    )
    async def test_a_row_names_the_spans_of_its_snippet_the_query_matched(
        self, tmp_path, text, query, expected
    ):
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", text)
        async with TestClient(TestServer(_make_app(log))) as client:
            resp = await client.get("/api/sessions/search", params={"q": query})
            [row] = (await resp.json())["sessions"]
        assert _cut(row["snippet"], row.get("marks", [])) == expected

    @pytest.mark.asyncio
    async def test_a_snippet_the_search_declines_to_mark_says_so_with_an_empty_list(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", "see #44110 merged")
        log.append("alpha", "user", "later #4411 landed")
        async with TestClient(TestServer(_make_app(log))) as client:
            resp = await client.get("/api/sessions/search", params={"q": "#4411"})
            [row] = (await resp.json())["sessions"]
        # The snippet sits on the longer number the gate does not count; the page then
        # marks nothing instead of falling back to the typed text.
        assert row["snippet"] == "see #44110 merged"
        assert row.get("marks") == []

    @pytest.mark.asyncio
    async def test_a_cut_snippet_never_marks_its_own_ellipsis(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        log.append("alpha", "user", "x" * 120 + " wait... " + "y" * 200)
        async with TestClient(TestServer(_make_app(log))) as client:
            resp = await client.get("/api/sessions/search", params={"q": "wait..."})
            [row] = (await resp.json())["sessions"]
        assert row["snippet"].startswith("…") and row["snippet"].endswith("…")
        assert _cut(row["snippet"], row["marks"]) == ["wait..."]
