"""``GET .../crew-workers/search``: what was said in one root's sessions, closed included.

The Bot page's Sessions tab sends a typed word here when the list's own filter (title
and summary line) cannot see it. The scope is the root's own tree, the set the list
and the recap name: its live sessions by stamp and its closed ones from the session
tree, at any depth. A session of another chat holding the same word, the Bot's own
thread and a session filed in the Bot's folder by hand are never rows.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import crew_mode, history
from kiro_crew.config import live as live_config
from kiro_crew.crew_log.session_tree import OpenedRecord
from kiro_crew.dashboard.handlers import crew_workers as _crew_workers
from kiro_crew.history import ConversationLog
from kiro_crew.members_parts.member_space import DM_SLOT_MODE
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

MATE = "dm-ada"
LIVE = "chat-1-1792540001"
CLOSED = "chat-2-1792540002"
CLOSED_DEEP = "chat-3-1792540003"
OTHER = "chat-9-1792540009"
#: The session tree's own walk, kept before any case stands it in.
_REAL_CLOSED_WORKERS = _crew_workers._closed_workers


@pytest.fixture(autouse=True)
def _fresh_roots(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(crew_mode, "_known_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "_known_mate_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    _floor_monkeypatch.setattr(crew_mode, "persisted_tree_slots", lambda: None)
    _floor_monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)


@pytest.fixture
def search(monkeypatch):
    from kiro_crew.dashboard.handlers import crew_worker_search, crew_workers

    async def _allow(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(crew_workers, "_deny_app_caller", _allow)
    monkeypatch.setattr(crew_workers, "require_owner_dashboard_request", _allow)
    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: [])
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", None)
    cfg = SimpleNamespace(session=SimpleNamespace(search_scan_window=50))
    monkeypatch.setattr(live_config, "snapshot", lambda: cfg)
    return crew_worker_search


def _transcript(base: Path, slot: str, content: str, mtime: int, folder_id: str = "") -> None:
    """*slot*'s saved transcript holding one user message, modified at *mtime*."""
    meta: dict[str, str] = {"_type": "metadata", "title": f"title of {slot}"}
    if folder_id:
        meta["folder_id"] = folder_id
    path = base / f"dashboard_{slot}.jsonl"
    path.write_text(
        json.dumps(meta) + "\n" + json.dumps({"role": "user", "content": content}) + "\n",
        encoding="utf-8",
    )
    os.utime(path, (mtime, mtime))


def _row(key: str, **over: Any) -> dict[str, Any]:
    return {"key": key, "agent": "kirocrew", "agent_kind": "template", "parent": None, **over}


def _state(rows: list[dict[str, Any]], log: Any) -> Any:
    async def serialize_slots_yielding(**_k: Any) -> list[dict[str, Any]]:
        out = [dict(r) for r in rows]
        crew_mode.stamp_rows(out)
        return out

    return SimpleNamespace(
        serialize_slots_yielding=serialize_slots_yielding,
        conversation_log=log,
        _slots={r["key"]: object() for r in rows},
    )


_OPEN = [
    _row(MATE, agent="ada", agent_kind="member", mode=DM_SLOT_MODE),
    _row(LIVE, created_by=MATE),
    _row(OTHER),
]


async def _get(module: Any, state: Any, root: str, q: str) -> web.Response:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("GET", f"/x?q={q}", app=app, match_info={"slot": root})
    return await module.api_crew_worker_search(req)


def _workers(resp: web.Response) -> list[str]:
    assert resp.status == 200, resp.text
    return sorted(row["worker"] for row in json.loads(resp.text)["sessions"])


@pytest.fixture
def store(tmp_path: Path) -> ConversationLog:
    """Each transcript names ``PR-4711``; only the Bot's two are its sessions."""
    _transcript(tmp_path, MATE, "the Bot's own thread about PR-4711", 1000, "ada-home")
    _transcript(tmp_path, LIVE, "reviewing PR-4711 now", 1100, "ada-home")
    _transcript(tmp_path, CLOSED, "closed out PR-4711 yesterday", 1200)
    _transcript(tmp_path, OTHER, "an unrelated chat on PR-4711", 1300, "ada-home")
    return ConversationLog(base_dir=tmp_path)


@pytest.mark.asyncio
async def test_a_closed_session_of_the_bot_is_found_and_others_are_not(search, store, monkeypatch):
    """The tree, not the folder: the closed one is found with no folder stamp, while the
    Bot's own thread and a chat filed in its folder are left out."""
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: [CLOSED])
    resp = await _get(search, _state(_OPEN, store), MATE, "PR-4711")
    assert _workers(resp) == sorted([LIVE, CLOSED])
    rows = json.loads(resp.text)["sessions"]
    assert all("PR-4711" in row["snippet"] for row in rows)
    assert all(row["marks"] for row in rows)


@pytest.mark.asyncio
async def test_closed_sessions_come_from_the_session_tree_at_any_depth(search, store, monkeypatch):
    """End to end through the real tree: a closed session the Bot created, and one its
    worker created, are both the Bot's, with no tab open for either."""
    from kiro_crew.crew_log import session_tree_projection
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_closed_workers", _REAL_CLOSED_WORKERS)
    _transcript(Path(store._dir), CLOSED_DEEP, "follow-up on PR-4711", 1400)
    session_tree_projection.reset_for_tests()
    try:
        tree = session_tree_projection.projection()
        tree.ensure_seeded()
        tree.apply(OpenedRecord(sid="s-live", slot=LIVE, created_at=1, parent_slot=MATE))
        tree.apply(OpenedRecord(sid="s-closed", slot=CLOSED, created_at=2, parent_slot=MATE))
        tree.apply(OpenedRecord(sid="s-deep", slot=CLOSED_DEEP, created_at=3, parent_slot=CLOSED))
        tree.apply(OpenedRecord(sid="s-other", slot=OTHER, created_at=4, parent_slot=None))
        resp = await _get(search, _state(_OPEN, store), MATE, "PR-4711")
    finally:
        session_tree_projection.reset_for_tests()
    assert _workers(resp) == sorted([LIVE, CLOSED, CLOSED_DEEP])


@pytest.mark.asyncio
async def test_an_old_closed_session_is_read_past_the_scan_window(search, store, monkeypatch):
    """The scope is taken before the window: newer chats elsewhere cannot push it out."""
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: [CLOSED])
    for i in range(4):
        _transcript(Path(store._dir), f"chat-5{i}-1", f"newer PR-4711 elsewhere {i}", 5000 + i)
    cfg = SimpleNamespace(session=SimpleNamespace(search_scan_window=2))
    monkeypatch.setattr(live_config, "snapshot", lambda: cfg)
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", None)
    assert CLOSED not in {
        r["key"] for r in ConversationLog(base_dir=store._dir).search_sessions("PR-4711")
    }
    resp = await _get(search, _state(_OPEN, store), MATE, "PR-4711")
    assert _workers(resp) == sorted([LIVE, CLOSED])


@pytest.mark.asyncio
async def test_a_tree_past_the_scan_window_says_older_sessions_were_not_read(
    search, store, monkeypatch
):
    """The window still bounds the read, but the answer names what it left out."""
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: [CLOSED])
    within = json.loads((await _get(search, _state(_OPEN, store), MATE, "PR-4711")).text)
    assert "scan" not in within
    cfg = SimpleNamespace(session=SimpleNamespace(search_scan_window=1))
    monkeypatch.setattr(live_config, "snapshot", lambda: cfg)
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", None)
    past = json.loads((await _get(search, _state(_OPEN, store), MATE, "PR-4711")).text)
    assert past["scan"] == {"start": 0, "searched": 1, "total": 2}
    assert [row["worker"] for row in past["sessions"]] == [CLOSED]


@pytest.mark.asyncio
async def test_a_snippet_is_redacted(search, tmp_path):
    _transcript(tmp_path, LIVE, f"PR-4711 token {SAMPLE_SLACK_BOT_TOKEN}", 1000)
    resp = await _get(search, _state(_OPEN, ConversationLog(base_dir=tmp_path)), MATE, "PR-4711")
    text = resp.text
    assert "PR-4711" in text
    assert SAMPLE_SLACK_BOT_TOKEN not in text


@pytest.mark.asyncio
async def test_a_short_query_reads_nothing(search, store):
    resp = await _get(search, _state(_OPEN, store), MATE, "P")
    assert json.loads(resp.text) == {"sessions": []}


@pytest.mark.asyncio
async def test_the_answer_is_capped(search, store, monkeypatch):
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: [CLOSED])
    monkeypatch.setattr(search, "SEARCH_LIMIT", 1)
    resp = await _get(search, _state(_OPEN, store), MATE, "PR-4711")
    assert len(json.loads(resp.text)["sessions"]) == 1


@pytest.mark.asyncio
async def test_a_session_that_is_no_root_is_refused(search, store):
    resp = await _get(search, _state(_OPEN, store), OTHER, "PR-4711")
    assert resp.status == 404
    assert json.loads(resp.text)["code"] == "not_crew_mode_root"


@pytest.mark.asyncio
async def test_an_app_caller_is_refused(store):
    """The Crew panel's own gate, unpatched: an app token is answered 404, as on the list."""
    from kiro_crew.dashboard.handlers import crew_worker_search

    app = web.Application()
    app["state"] = _state(_OPEN, store)
    req = make_mocked_request("GET", "/x?q=PR-4711", app=app, match_info={"slot": MATE})
    req["app"] = "some-app"
    resp = await crew_worker_search.api_crew_worker_search(req)
    assert resp.status == 404
