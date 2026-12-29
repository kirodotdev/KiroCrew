"""``list_sessions`` and ``search_chat_history`` list from the kept log's reconciled index.

An agent's MCP server writes no transcript, so every change it must see comes from
another process. Each test writes the transcript files directly, as that process
would, and checks that the very next call sees the change: an append, a new chat, a
deleted chat, and a chat whose kind changed to one the caller may not see. A repeat
call builds no row for a transcript whose stamp did not move, even past the size of
the per-file metadata cache, which a whole-folder walk evicts before it reuses.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from kiro_crew import history, history_listing_memo, history_search, mcp_core
from kiro_crew.history import ConversationLog

CALLER = "dashboard:global-v1"


@pytest.fixture
def base(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("KIROCREW_SESSION_KEY", CALLER)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # Each call stands for one made after the whole-listing memo expired.
    monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)
    sessions = tmp_path / "sessions"
    sessions.mkdir(parents=True)
    cl = ConversationLog(base_dir=sessions)
    for i in range(12):
        key = f"dashboard_chat-{i:03d}"
        cl.append(key, "user", f"question number {i} about the walrus")
        cl.append(key, "assistant", "an answer")
        _stamp(sessions / f"{key}.jsonl", i)
    return sessions


def _stamp(path: Path, step: int) -> None:
    """Give *path* its own mtime, *step* seconds after a fixed start."""
    at = 1_700_000_000 + step
    os.utime(path, (at, at))


def _append_raw(path: Path, content: str, step: int) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"role": "user", "content": content}) + "\n")
    _stamp(path, step)


def _rewrite_metadata(path: Path, fields: dict, step: int) -> None:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    meta = json.loads(lines[0])
    assert meta.get("_type") == "metadata"
    meta.update(fields)
    path.write_text(json.dumps(meta) + "\n" + "".join(lines[1:]), encoding="utf-8")
    _stamp(path, step)


def _list() -> str:
    return mcp_core._call_tool_inner("list_sessions", {"limit": 50})


def _search(query: str) -> str:
    return mcp_core._call_tool_inner("search_chat_history", {"query": query, "limit": 50})


def _keys(out: str) -> list[str]:
    return [line.split("`")[1] for line in out.splitlines() if line.startswith("**")]


def test_another_process_append_is_found_by_the_next_search_and_listing(base):
    assert "dashboard_chat-000" not in _keys(_list())[:5]
    assert "No matching" in _search("narwhal")
    _append_raw(base / "dashboard_chat-000.jsonl", "a narwhal joined the thread", 100)
    assert _keys(_list())[0] == "dashboard_chat-000"
    assert _keys(_search("narwhal")) == ["dashboard_chat-000"]


def test_a_chat_another_process_creates_is_found_at_once(base):
    _list(), _search("walrus")
    path = base / "dashboard_chat-new.jsonl"
    path.write_text(
        json.dumps({"_type": "metadata", "title": "the okapi plan"})
        + "\n"
        + json.dumps({"role": "user", "content": "plan the okapi trip"})
        + "\n",
        encoding="utf-8",
    )
    _stamp(path, 200)
    assert _keys(_list())[0] == "dashboard_chat-new"
    assert _keys(_search("okapi")) == ["dashboard_chat-new"]


def test_a_deleted_chat_disappears_from_the_next_call(base):
    assert "dashboard_chat-005" in _keys(_list())
    assert "dashboard_chat-005" in _keys(_search("walrus"))
    (base / "dashboard_chat-005.jsonl").unlink()
    assert "dashboard_chat-005" not in _keys(_list())
    assert "dashboard_chat-005" not in _keys(_search("walrus"))


@pytest.mark.parametrize(
    "fields",
    [
        {"memory_mode": "incognito"},
        {"memory_mode": "temporary"},
        {"workspace": "someone-elses-workspace"},
    ],
    ids=["incognito", "temporary", "other-workspace"],
)
def test_a_chat_that_became_hidden_leaves_both_tools_at_once(base, fields):
    key = "dashboard_chat-007"
    assert key in _keys(_list()) and key in _keys(_search("walrus"))
    _rewrite_metadata(base / f"{key}.jsonl", fields, 300)
    assert key not in _keys(_list())
    assert key not in _keys(_search("walrus"))


def test_a_stateless_cron_run_is_never_listed_or_searched(base):
    _list(), _search("walrus")
    key = "cron_0123abcd_89ef4567"
    assert history_search.is_stateless_cron_run_key(key)
    path = base / f"{key}.jsonl"
    path.write_text(
        json.dumps({"_type": "metadata"})
        + "\n"
        + json.dumps({"role": "user", "content": "the walrus report"})
        + "\n",
        encoding="utf-8",
    )
    _stamp(path, 400)
    assert key not in _keys(_list())
    assert key not in _keys(_search("walrus"))


def test_a_repeat_call_builds_no_row_past_the_metadata_cache_size(base, monkeypatch):
    """The scan rebuilt every row on every call, and past ``_METADATA_CACHE_MAX``
    transcripts it re-read each one: the walk evicts every entry before reuse."""
    monkeypatch.setattr(history, "_METADATA_CACHE_MAX", 4)
    built: list[str] = []
    real = history_search.listing_row

    def counted(log, path, key, *args, **kwargs):
        built.append(key)
        return real(log, path, key, *args, **kwargs)

    monkeypatch.setattr(history_search, "listing_row", counted)
    first = _list()
    _search("walrus")
    assert len(built) >= 12
    built.clear()
    assert _list() == first
    assert _keys(_search("walrus"))
    assert built == [], f"a repeat call rebuilt rows for {built}"
    _append_raw(base / "dashboard_chat-003.jsonl", "one more walrus", 500)
    _list()
    assert built == ["dashboard_chat-003"], "only the changed transcript is read again"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="counts /proc/self/fd")
def test_many_calls_in_one_process_leave_no_open_file(base):
    _list(), _search("walrus")
    before = len(os.listdir("/proc/self/fd"))
    for n in range(40):
        _list()
        _search("walrus" if n % 2 else "question")
    assert len(os.listdir("/proc/self/fd")) <= before
