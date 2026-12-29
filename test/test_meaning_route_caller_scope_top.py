"""The meaning route ranks only the keyword rows the caller keeps.

``search_chat_history`` (and the channel session picker) pass ``meaning_accept`` and
then drop every row it rejects (another workspace, out of the dates). The route's
promise is that the keyword top stays in a caller's first rows (row two at the
latest, or first for a literal query), so a short identifier's only text match is
never pushed past the first page by vector hits that do not contain it. When the
keyword top across *all* sessions is one the caller drops, the session the caller
keeps that holds the typed words must take that place, and a dropped row takes no
keyword rank from a kept one. Counts which keys a caller sees in its first ``limit`` rows.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from session_meaning_helpers import _build, _Embedder, _write, install_leg

from kiro_crew import history_vectors_search as meaning
from kiro_crew.history import ConversationLog

LIMIT = 10


@pytest.fixture
def leg_on(monkeypatch: pytest.MonkeyPatch) -> _Embedder:
    return install_leg(monkeypatch)


def _corpus(base: Path, word: str, top: str = "other-ws", prefix: str = "") -> None:
    # The keyword top overall: newest, and says the word three times; one the caller drops.
    _write(base, top, f"{word} {word} {word} tuned yesterday.", age=600)
    # The only session the caller keeps that holds the word; its text is about food,
    # so the vector leg ranks it below the fillers.
    _write(base, f"{prefix}mine", f"Over lunch pizza and dinner food we set {word} once.", age=7200)
    # Eleven sessions the caller keeps, none holding the word, nearest by meaning.
    for i in range(11):
        _write(base, f"{prefix}filler{i:02d}", f"notes number {i} about nothing else", age=3600 + i)


def _caller_page(base: Path, query: str) -> list[str]:
    def accept(meta: dict) -> bool:
        return meta["key"] != "other-ws"

    log = ConversationLog(base_dir=base)
    try:
        rows = log.search_sessions(query, limit=200, snippets=False, meaning_accept=accept)
    finally:
        log._catalog_projection.vector_leg.release()
    assert getattr(rows, "semantic", None) == {"complete": True}, "the leg answered"
    return [row["key"] for row in rows if accept(row)][:LIMIT]


# pgbouncer is shorter than SEMANTIC_LITERAL_MIN_CHARS, so vector ranking leads;
# pgbouncer_pool_size is literal: both legs fused, keyword top held first.
@pytest.mark.parametrize("word", ["pgbouncer", "pgbouncer_pool_size"])
def test_the_kept_keyword_match_stays_on_the_callers_first_page(
    tmp_path: Path, leg_on: _Embedder, word: str
):
    _corpus(tmp_path, word)
    _build(tmp_path)

    page = _caller_page(tmp_path, word)

    assert len(page) == LIMIT
    assert "mine" in page[:2], page


def _search_tool(base: Path, args: dict) -> str:
    from kiro_crew import mcp_core

    try:
        return mcp_core._call_tool_inner("search_chat_history", args)
    finally:
        ConversationLog(base_dir=base)._catalog_projection.vector_leg.release()


def _tool_corpus(base: Path, word: str, *, top_age: float, workspace: str | None) -> None:
    _write(
        base, "other-ws", f"{word} {word} {word} tuned yesterday.", age=top_age, workspace=workspace
    )
    _write(base, "mine", f"Over lunch pizza and dinner food we set {word} once.", age=10 * 86400)
    for i in range(11):
        _write(base, f"filler{i:02d}", f"notes number {i} about nothing else", age=9 * 86400 + i)
    _build(base)


@pytest.fixture
def tool_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    base = tmp_path / "sessions"
    base.mkdir()
    return base


def test_search_chat_history_lists_the_workspace_s_own_match(tool_home: Path, leg_on: _Embedder):
    """The tool's reply, end to end: the caller's workspace holds one chat with the word."""
    _tool_corpus(tool_home, "pgbouncer", top_age=600, workspace="ops")

    out = _search_tool(tool_home, {"query": "pgbouncer"})

    assert "`other-ws`" not in out, "another workspace never shows"
    assert "`mine`" in out, out


def test_search_chat_history_lists_the_match_inside_its_dates(tool_home: Path, leg_on: _Embedder):
    """The newest mention is after ``before``: the one inside the dates is listed."""
    _tool_corpus(tool_home, "pgbouncer", top_age=600, workspace=None)
    before = datetime.fromtimestamp(time.time() - 2 * 86400, tz=timezone.utc)

    out = _search_tool(tool_home, {"query": "pgbouncer", "before": before.strftime("%Y-%m-%d")})

    assert "`other-ws`" not in out, "a chat after `before` never shows"
    assert "`mine`" in out, out


@pytest.mark.asyncio
async def test_the_channel_picker_offers_the_dashboard_match(tmp_path: Path, leg_on: _Embedder):
    """The picker keeps dashboard chats only: a channel chat must not hold the top."""
    from kiro_crew.messaging.session_resume import resolve_session_choices

    _corpus(tmp_path, "pgbouncer", top="slack_C1_T1", prefix="dashboard_chat-")
    _build(tmp_path)
    log = ConversationLog(base_dir=tmp_path)
    try:
        choices, _total, _note = await resolve_session_choices(log, "pgbouncer", lambda t, _m: t)
    finally:
        log._catalog_projection.vector_leg.release()

    keys = [choice.key for choice in choices]
    assert "dashboard:chat-mine" in keys[:2], keys


# -- The route itself, over a stand-in leg: exact keyword ranks and vector ranks. --

_LITERAL = "pgbouncer_pool_size"


class _Leg:
    def __init__(self, hits: list[str]) -> None:
        self._hits = hits

    def signature(self) -> tuple[object, str]:
        return object(), "sig"

    def rank(self, query, candidates, embedder, signature, accept=None):
        keys = [key for key in self._hits if key in candidates and (accept is None or accept(key))]
        return [meaning.MeaningHit(key, 1.0, 0, 0, 1) for key in keys]


class _Store:
    def embedded_keys(self, signature: str, chunker: str) -> set[str]:
        return {"m1", "m2", "m3", "o1", "o2", "o3", "v1", "v2"}


class _Projection:
    def __init__(self, hits: list[str]) -> None:
        self.vector_leg = _Leg(hits)
        self.vector_store = _Store()

    def _folded_for(self, key: str, rowids: dict) -> tuple[None, str]:
        return None, f"we set {_LITERAL} here"


def _routed(keyword_order: list[str], hits: list[str], accept) -> list[str]:
    window = [{"key": key, "modified": 0.0} for key in keyword_order + ["v1", "v2"]]
    by_key = {meta["key"]: meta for meta in window}
    scored = [(1.0, by_key[key], False) for key in keyword_order]
    out = meaning.meaning_route(_Projection(hits), _LITERAL, [], window, scored, 200, accept)
    assert out is not None
    return [row.meta["key"] for row in out[0]]


def _keep(meta: dict) -> bool:
    return not meta["key"].startswith("o")


@pytest.fixture
def chunker_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(meaning, "current_chunker", lambda: "c")


def test_a_dropped_keyword_row_takes_no_keyword_rank_from_a_kept_one(chunker_on: None):
    """The caller's rows read as if the sessions it drops held no keyword match.

    m3 sits below three dropped rows in keyword order. Ranked among the kept rows
    only it is keyword rank three and leads m2 on vector rank; given ranks six it
    would fall behind m2.
    """
    hits = ["m3", "m2", "v1", "v2"]
    with_dropped = _routed(["m1", "m2", "o1", "o2", "o3", "m3"], hits, _keep)
    without = _routed(["m1", "m2", "m3"], hits, _keep)

    assert [key for key in with_dropped if _keep({"key": key})] == without
    assert without[:3] == ["m1", "m3", "m2"]
    assert with_dropped[-3:] == ["o1", "o2", "o3"], "dropped rows follow, in keyword order"


def test_with_every_keyword_row_dropped_the_caller_sees_the_vector_order(chunker_on: None):
    hits = ["v1", "v2"]

    routed = _routed(["o1", "o2"], hits, _keep)

    assert [key for key in routed if _keep({"key": key})] == hits
    assert routed == ["v1", "v2", "o1", "o2"]


def test_with_no_accept_every_keyword_row_is_ranked(chunker_on: None):
    """No caller filter (the dashboard search): the keyword top is the first row."""
    routed = _routed(["o1", "m1"], ["v1"], None)

    assert routed[0] == "o1"
    assert set(routed) == {"o1", "m1", "v1"}


def test_the_caller_filter_runs_at_most_once_per_session(chunker_on: None):
    """``rank`` and the keyword partition share one answer per session."""
    calls: list[str] = []

    def counting(meta: dict) -> bool:
        calls.append(meta["key"])
        return _keep(meta)

    _routed(["m1", "o1", "o2"], ["o1", "o2", "m1", "v1"], counting)
    assert sorted(calls) == ["m1", "o1", "o2", "v1"], "each session asked once"
