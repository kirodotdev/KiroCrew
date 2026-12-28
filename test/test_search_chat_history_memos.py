"""A search_chat_history call leaves no searched transcript text in its dropped log."""

from __future__ import annotations

import gc
import weakref

import pytest

from kiro_crew import mcp_core
from kiro_crew.history import ConversationLog
from kiro_crew.mcp_tools import sessions as sessions_tools


class _RankingFailed(Exception):
    """Raised by the spy after a real ranking, to drive the cleanup's error path."""


@pytest.fixture
def dropped_logs(monkeypatch):
    """Every log a search builds, held weakly: a dropped log is not freed by refcount."""
    made: list[weakref.ref] = []
    fail_after_ranking: list[bool] = [False]
    real = sessions_tools._ScanListedLog

    class Spy(real):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(weakref.ref(self))

        def search_sessions(self, *args, **kwargs):
            rows = super().search_sessions(*args, **kwargs)
            if fail_after_ranking[0]:
                raise _RankingFailed
            return rows

    monkeypatch.setattr(sessions_tools, "_ScanListedLog", Spy)
    was_enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        yield made, fail_after_ranking
    finally:
        if was_enabled:
            gc.enable()


def _held(made: list[weakref.ref]) -> list[tuple[int, int, int, bool]]:
    """Per live dropped log: fold, snippet and parsed-row entries, and an open index."""
    held = []
    for ref in made:
        log = ref()
        if log is None:
            continue
        index = log._catalog_projection._index
        index_open = index is not None and getattr(index._local, "conn", None) is not None
        held.append(
            (len(log._folded_cache), len(log._snippet_cache), len(log._msg_cache), index_open)
        )
    return held


@pytest.mark.parametrize("ranking_fails", [False, True], ids=["returns", "raises"])
def test_a_search_leaves_no_transcript_text_in_the_log_it_drops(
    tmp_path, monkeypatch, dropped_logs, ranking_fails
):
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir(parents=True)
    cl = ConversationLog(base_dir=sessions)
    for n in range(5):
        cl.append(f"dashboard_chat-{n}", "user", "the zebra needle " + "filler text " * 2000)
    made, fail_after_ranking = dropped_logs
    fail_after_ranking[0] = ranking_fails

    if ranking_fails:
        with pytest.raises(_RankingFailed):
            sessions_tools.search_chat_history("search_chat_history", {"query": "zebra"})
    else:
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "zebra"})
        assert "dashboard_chat-0" in out

    held = _held(made)
    assert held, "the dropped log was freed by refcount; nothing to count"
    assert held == [(0, 0, 0, False)] * len(held), (
        "a search left (fold, snippet, parsed-row entries, open index) "
        f"{held} alive in the log it dropped"
    )
