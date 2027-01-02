"""A session search scoped to one sidebar folder and the folders nested under it.

The scope is applied before the scan window is taken, so the window counts the
folder's sessions alone: an old session in the folder is found however many newer
sessions other folders hold. ``GET /api/sessions/search?folder_id=`` expands the
id to its subtree and judges an open tab by the folder it is filed in now.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import history
from kiro_crew.config import live
from kiro_crew.dashboard.handlers import api_sessions_search, sessions
from kiro_crew.history import INCOGNITO_EXCLUDED_HEADER, ConversationLog
from kiro_crew.search_folder_scope import FolderScope

#: Hand-set stamps count from this moment in 2023. A volume that stores no date before
#: 1980 keeps every earlier stamp as that first date, so stamps set in 1970 all tie there.
_EPOCH = 1_700_000_000


def _session(base: Path, key: str, content: str, mtime: int, folder_id: str = "") -> None:
    """One transcript of one user message, filed in *folder_id*, *mtime* s after ``_EPOCH``."""
    meta: dict[str, str] = {"_type": "metadata", "title": key}
    if folder_id:
        meta["folder_id"] = folder_id
    path = base / f"{key}.jsonl"
    path.write_text(
        json.dumps(meta) + "\n" + json.dumps({"role": "user", "content": content}) + "\n",
        encoding="utf-8",
    )
    os.utime(path, (_EPOCH + mtime, _EPOCH + mtime))


def _window(monkeypatch, size: int) -> None:
    """Serve *size* as ``session.search_scan_window``, as the config watcher would."""
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", None)
    cfg = SimpleNamespace(session=SimpleNamespace(search_scan_window=size))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


def _keys(rows: list[dict]) -> list[str]:
    return sorted(row["key"] for row in rows)


def _store(base: Path) -> None:
    """An old session in ``proj`` behind three newer matches in ``other``.

    ``proj-sub`` sits under ``proj``, ``sibling`` beside it, and ``loose`` is filed
    nowhere. Each holds the word ``walrus``.
    """
    _session(base, "old-proj", "walrus migration plan", 1000, "proj")
    _session(base, "sub-proj", "walrus subfolder notes", 1100, "proj-sub")
    _session(base, "sibling", "walrus sibling notes", 1200, "sibling")
    _session(base, "loose", "walrus with no folder", 1300)
    for i in range(3):
        _session(base, f"new-{i}", "walrus elsewhere", 2000 + i, "other")


class TestTheRanking:
    def test_the_scope_reaches_a_folder_session_older_than_the_window(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _store(tmp_path)
        _window(monkeypatch, 3)
        log = ConversationLog(base_dir=tmp_path)
        assert "old-proj" not in _keys(log.search_sessions("walrus"))
        scoped = log.search_sessions("walrus", folders=FolderScope(frozenset({"proj"})))
        assert _keys(scoped) == ["old-proj"]

    def test_subfolders_match_and_siblings_and_unfiled_sessions_do_not(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _store(tmp_path)
        _window(monkeypatch, 50)
        log = ConversationLog(base_dir=tmp_path)
        scoped = log.search_sessions("walrus", folders=FolderScope(frozenset({"proj", "proj-sub"})))
        assert _keys(scoped) == ["old-proj", "sub-proj"]
        assert "loose" in _keys(log.search_sessions("walrus"))

    def test_an_empty_scope_matches_nothing(self, tmp_path: Path, monkeypatch) -> None:
        _store(tmp_path)
        _window(monkeypatch, 50)
        log = ConversationLog(base_dir=tmp_path)
        assert log.search_sessions("walrus", folders=FolderScope(frozenset())) == []

    def test_the_scan_counts_describe_the_folder(self, tmp_path: Path, monkeypatch) -> None:
        _store(tmp_path)
        _window(monkeypatch, 1)
        log = ConversationLog(base_dir=tmp_path)
        rows = log.search_sessions("walrus", folders=FolderScope(frozenset({"proj", "proj-sub"})))
        assert (rows.searched, rows.eligible) == (1, 2)

    def test_a_title_only_query_is_scoped_too(self, tmp_path: Path, monkeypatch) -> None:
        _store(tmp_path)
        _window(monkeypatch, 50)
        log = ConversationLog(base_dir=tmp_path)
        rows = log.search_sessions("title:proj", folders=FolderScope(frozenset({"proj-sub"})))
        assert _keys(rows) == ["sub-proj"]

    def test_an_open_tab_is_judged_by_its_live_folder(self, tmp_path: Path, monkeypatch) -> None:
        _store(tmp_path)
        _window(monkeypatch, 50)
        log = ConversationLog(base_dir=tmp_path)
        moved = FolderScope(
            frozenset({"proj"}),
            {"sibling": frozenset({"proj"}), "old-proj": frozenset({"other"})},
        )
        assert _keys(log.search_sessions("walrus", folders=moved)) == ["sibling"]

    def test_tabs_for_one_transcript_match_every_live_folder_in_any_slot_order(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _session(tmp_path, "shared", "walrus shared tab", 1000, "sibling")
        _window(monkeypatch, 50)
        log = ConversationLog(base_dir=tmp_path)
        tabs = (
            SimpleNamespace(key="shared", folder_id="proj"),
            SimpleNamespace(key="shared", folder_id="other"),
        )

        for slots in (tabs, tuple(reversed(tabs))):
            for folder_id in ("proj", "other"):
                scope = FolderScope.with_open_tabs(
                    frozenset({folder_id}),
                    slots,
                    lambda slot: (slot.key,),
                    lambda slot: slot.folder_id,
                )
                assert _keys(log.search_sessions("walrus", folders=scope)) == ["shared"]

    def test_without_a_scope_the_window_holds_the_newest_sessions_of_every_folder(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _store(tmp_path)
        _window(monkeypatch, 3)
        log = ConversationLog(base_dir=tmp_path)
        assert _keys(log.search_sessions("walrus")) == ["new-0", "new-1", "new-2"]

    def test_an_incognito_session_in_scope_is_left_out_of_the_counts(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _store(tmp_path)
        _session(tmp_path, "secret-proj", "walrus kept private", 900, "proj")
        log = ConversationLog(base_dir=tmp_path)
        log.update_metadata("secret-proj", {"memory_mode": "incognito"})
        _window(monkeypatch, 1)
        scope = FolderScope(frozenset({"proj", "proj-sub"}))
        # A caller that hides private rows leaves them out; the owner counts them.
        assert log.search_sessions("walrus", folders=scope, visible_only=True).eligible == 2
        assert log.search_sessions("walrus", folders=scope).eligible == 3

    def test_the_memo_prune_sees_the_unscoped_window_and_the_content_prune_is_skipped(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _store(tmp_path)
        _window(monkeypatch, 3)
        log = ConversationLog(base_dir=tmp_path)
        pruned: list[set[str]] = []
        content_prunes: list[int] = []
        monkeypatch.setattr(log, "_prune_search_memos", lambda keys: pruned.append(set(keys)))
        monkeypatch.setattr(
            log._catalog_projection,
            "_prune_content_memos",
            lambda rowids: content_prunes.append(len(rowids)),
        )
        log.search_sessions("walrus", folders=FolderScope(frozenset({"proj"})))
        assert pruned == [{"new-0", "new-1", "new-2"}]
        assert content_prunes == []
        log.search_sessions("walrus")
        assert len(content_prunes) == 1


_FOLDERS = [
    {"id": "proj", "name": "Project", "parent_id": ""},
    {"id": "proj-sub", "name": "Sub", "parent_id": "proj"},
    {"id": "sibling", "name": "Sibling", "parent_id": ""},
    {"id": "other", "name": "Other", "parent_id": ""},
]


def _app(log: ConversationLog, slots: dict | None = None, caller_app: str = "") -> web.Application:
    @web.middleware
    async def _as_caller(request: web.Request, handler):
        if caller_app:
            request["app"] = caller_app
        return await handler(request)

    app = web.Application(middlewares=[_as_caller])
    app["state"] = SimpleNamespace(conversation_log=log, _slots=slots or {}, _folders=_FOLDERS)
    app.router.add_get("/api/sessions/search", api_sessions_search)
    return app


async def _search(client: TestClient, **params: str) -> list[dict]:
    response = await client.get("/api/sessions/search", params={"q": "walrus", **params})
    assert response.status == 200
    return (await response.json())["sessions"]


class TestTheRoute:
    @pytest.mark.asyncio
    async def test_folder_id_expands_to_the_subtree(self, tmp_path: Path, monkeypatch) -> None:
        _store(tmp_path)
        _window(monkeypatch, 3)
        async with TestClient(TestServer(_app(ConversationLog(base_dir=tmp_path)))) as client:
            assert _keys(await _search(client, folder_id="proj")) == ["old-proj", "sub-proj"]
            assert _keys(await _search(client, folder_id="proj-sub")) == ["sub-proj"]
            assert "old-proj" not in _keys(await _search(client))

    @pytest.mark.asyncio
    async def test_an_unknown_or_empty_folder_id_matches_nothing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _store(tmp_path)
        _window(monkeypatch, 50)
        async with TestClient(TestServer(_app(ConversationLog(base_dir=tmp_path)))) as client:
            assert await _search(client, folder_id="no-such-folder") == []
            assert await _search(client, folder_id="") == []

    @pytest.mark.asyncio
    async def test_an_open_tab_matches_by_the_folder_it_is_filed_in_now(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        log = ConversationLog(base_dir=tmp_path)
        await asyncio.to_thread(log.append, "dashboard:chat-1-1", "user", "walrus in an open tab")
        await asyncio.to_thread(log.update_metadata, "dashboard:chat-1-1", {"folder_id": "other"})
        _window(monkeypatch, 50)
        slot = SimpleNamespace(
            key="chat-1-1", linked_session_key="", channel_origin=False, folder_id="proj"
        )
        async with TestClient(TestServer(_app(log, {"chat-1-1": slot}))) as client:
            rows = await _search(client, folder_id="proj")
            assert [(row["key"], row.get("open")) for row in rows] == [("dashboard_chat-1-1", True)]
            assert await _search(client, folder_id="other") == []

    @pytest.mark.asyncio
    async def test_an_app_caller_gets_only_its_own_sessions_in_the_subtree(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _store(tmp_path)
        _session(tmp_path, "app-proj", "walrus the app wrote", 1050, "proj")
        _session(tmp_path, "app-other", "walrus the app wrote elsewhere", 1060, "other")
        log = ConversationLog(base_dir=tmp_path)
        for key in ("app-proj", "app-other"):
            await asyncio.to_thread(log.update_metadata, key, {"app": "notes"})
        _window(monkeypatch, 50)
        audited: list[str] = []
        monkeypatch.setattr(
            sessions, "_audit_app_allow", lambda app, op, resource: audited.append(op)
        )
        async with TestClient(TestServer(_app(log, caller_app="notes"))) as client:
            assert _keys(await _search(client, folder_id="proj")) == ["app-proj"]
            assert await _search(client, folder_id="no-such-folder") == []
        assert audited == ["session_search", "session_search"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("folder_id", ["proj", "no-such-folder"])
    async def test_the_incognito_exclusion_holds_under_a_scope(
        self, tmp_path: Path, monkeypatch, folder_id: str
    ) -> None:
        _store(tmp_path)
        _session(tmp_path, "secret-proj", "walrus kept private", 900, "proj")
        log = ConversationLog(base_dir=tmp_path)
        await asyncio.to_thread(log.update_metadata, "secret-proj", {"memory_mode": "incognito"})
        _window(monkeypatch, 50)
        async with TestClient(TestServer(_app(log))) as client:
            response = await client.get(
                "/api/sessions/search",
                params={"q": "walrus", "folder_id": folder_id, "exclude_incognito": "1"},
            )
            assert response.status == 200
            assert response.headers.get(INCOGNITO_EXCLUDED_HEADER) == "1"
            rows = (await response.json())["sessions"]
        expected = ["old-proj", "sub-proj"] if folder_id == "proj" else []
        assert _keys(rows) == expected
