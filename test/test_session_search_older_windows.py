"""Searching older sessions past the scan window, one window at a time.

A content search reads the newest ``session.search_scan_window`` sessions (W). A
caller asks for window N to score the sessions ranked ``N * W + 1`` to
``(N + 1) * W`` by recency: the dashboard search through ``window=N`` and
``search_chat_history`` through its ``window`` argument. An older window reads at
most W transcripts, ranks by keyword only and leaves the shared memos alone.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import history, history_search, history_vectors_search, mcp_core
from kiro_crew.config import live
from kiro_crew.config.sections_limits import SEARCH_WINDOW_INDEX_MAX
from kiro_crew.dashboard.handlers import api_sessions_search
from kiro_crew.history import ConversationLog
from kiro_crew.history_search import SessionCatalogProjection
from kiro_crew.search_coverage import (
    SearchRows,
    next_search_window,
    search_coverage_note,
    search_scan,
    search_window_hint,
)
from kiro_crew.validation import SEARCH_CHAT_HISTORY_SCHEMA, ValidationError, validate_tool_args


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, _floor_monkeypatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


#: Hand-set stamps count from this moment in 2023. A volume that stores no date before
#: 1980 keeps every earlier stamp as that first date, so stamps set in 1970 all tie there.
_EPOCH = 1_700_000_000


def _session(
    base: Path,
    key: str,
    content: str,
    mtime: int,
    mode: str | None = None,
    title: str | None = None,
) -> None:
    """One transcript holding one user message, modified *mtime* seconds after ``_EPOCH``."""
    meta: dict[str, str] = {"_type": "metadata", "title": key if title is None else title}
    if mode is not None:
        meta["memory_mode"] = mode
    path = base / f"{key}.jsonl"
    path.write_text(
        json.dumps(meta) + "\n" + json.dumps({"role": "user", "content": content}) + "\n",
        encoding="utf-8",
    )
    os.utime(path, (_EPOCH + mtime, _EPOCH + mtime))


def _configure_window(monkeypatch, window: int) -> None:
    """Serve *window* as ``session.search_scan_window``, as the config watcher would."""
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", None)
    cfg = SimpleNamespace(session=SimpleNamespace(search_scan_window=window))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


def _five_sessions(base: Path) -> None:
    """Newest first: s5, s4 (window 0), s3, s2 (window 1), s1 (window 2) at W=2.

    Every session says "platypus"; only s2 also says "wombat".
    """
    for i in range(1, 6):
        extra = " wombat" if i == 2 else ""
        _session(base, f"s{i}", f"the platypus note{extra}", 1000 * i)


def _keys(rows: list[dict]) -> list[str]:
    return [row["key"] for row in rows]


class TestTheRanking:
    def test_an_older_window_finds_a_match_the_newest_window_misses(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)
        assert log.search_sessions("wombat") == []
        rows = log.search_sessions("wombat", window=1)
        assert _keys(rows) == ["s2"]
        assert (rows.start, rows.searched, rows.eligible) == (2, 4, 5)

    def test_each_window_scores_its_own_slice(self, tmp_path: Path, monkeypatch) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)
        assert sorted(_keys(log.search_sessions("platypus"))) == ["s4", "s5"]
        assert sorted(_keys(log.search_sessions("platypus", window=1))) == ["s2", "s3"]
        last = log.search_sessions("platypus", window=2)
        assert _keys(last) == ["s1"]
        assert (last.start, last.searched, last.eligible) == (4, 5, 5)
        past = log.search_sessions("platypus", window=3)
        assert list(past) == [] and (past.start, past.searched) == (6, 5)

    def test_the_default_window_is_the_newest(self, tmp_path: Path, monkeypatch) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)
        implicit = log.search_sessions("platypus")
        explicit = log.search_sessions("platypus", window=0)
        assert implicit == explicit
        assert (explicit.start, explicit.searched, explicit.eligible) == (0, 2, 5)

    def test_an_older_window_reads_at_most_one_window_of_transcripts(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        seen: list[str] = []
        original = history_search._has_user_content

        def _spy(log, meta, *, indexed):
            seen.append(meta["key"])
            return original(log, meta, indexed=indexed)

        monkeypatch.setattr(history_search, "_has_user_content", _spy)
        ConversationLog(base_dir=tmp_path).search_sessions("platypus", window=1)
        assert seen == ["s3", "s2"]

    def test_an_older_window_skips_the_content_index(self, tmp_path: Path, monkeypatch) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        asked: list[int] = []
        original = SessionCatalogProjection._index_shortlist

        def _spy(self, window, needles, *folded):
            asked.append(len(window))
            return original(self, window, needles, *folded)

        monkeypatch.setattr(SessionCatalogProjection, "_index_shortlist", _spy)
        log = ConversationLog(base_dir=tmp_path)
        assert sorted(_keys(log.search_sessions("platypus", window=1))) == ["s2", "s3"]
        assert asked == []
        log.search_sessions("platypus")
        assert asked == [2]

    def test_only_the_newest_window_prunes_the_shared_memos(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        pruned: list[str] = []
        monkeypatch.setattr(
            SessionCatalogProjection,
            "_prune_search_memos",
            lambda self, live_keys: pruned.append("search"),
        )
        monkeypatch.setattr(
            SessionCatalogProjection,
            "_prune_content_memos",
            lambda self, rowids: pruned.append("content"),
        )
        log = ConversationLog(base_dir=tmp_path)
        log.search_sessions("platypus", window=1)
        assert pruned == []
        log.search_sessions("platypus")
        assert pruned == ["search", "content"]

    def test_an_older_window_ranks_by_keyword_only(self, tmp_path: Path, monkeypatch) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        routed: list[int] = []

        def _route(*args, **kwargs):
            routed.append(1)
            return None

        monkeypatch.setattr(history_vectors_search, "meaning_route", _route)
        log = ConversationLog(base_dir=tmp_path)
        log.search_sessions("platypus", window=1)
        assert routed == []
        log.search_sessions("platypus")
        assert routed == [1]

    def test_a_bare_title_query_has_no_older_window(self, tmp_path: Path, monkeypatch) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)
        assert _keys(log.search_sessions("title:s1")) == ["s1"]
        assert list(log.search_sessions("title:s1", window=1)) == []

    def test_a_bare_title_query_filters_private_rows_before_limit(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _session(tmp_path, "visible", "notes", 1000, title="release visible")
        for i, mode in enumerate(("incognito", "temporary", "incognito"), start=1):
            _session(tmp_path, f"private-{i}", "notes", 1000 + 2 * i, mode, "release private")
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)

        assert _keys(log.search_sessions("title:release", limit=2)) == [
            "private-3",
            "private-2",
        ]
        assert _keys(log.search_sessions("title:release", limit=2, visible_only=True)) == [
            "visible"
        ]

    def test_a_keys_search_has_no_older_window(self, tmp_path: Path, monkeypatch) -> None:
        for i in range(1, 8):
            _session(tmp_path, f"s{i}", "the platypus note", 1000 * i)
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)

        class _CountingKeys:
            """An app's owned keys, counting each ownership check (a transcript read)."""

            def __init__(self, owned: set[str]) -> None:
                self.owned = owned
                self.checks = 0

            def __contains__(self, key: object) -> bool:
                self.checks += 1
                return key in self.owned

        mine = {"s1", "s2", "s3", "s6"}
        newest = _CountingKeys(mine)
        # Window 0 is the newest two sessions of the store, s7 and s6: only s6 is mine.
        assert _keys(log.search_sessions("platypus", keys=newest)) == ["s6"]
        assert newest.checks > 0
        for window in (1, 2):
            older = _CountingKeys(mine)
            rows = log.search_sessions("platypus", keys=older, window=window)
            assert list(rows) == [] and search_scan(rows) is None
            assert older.checks == 0, "an older window must judge no session's ownership"
        titled = _CountingKeys(mine)
        assert list(log.search_sessions("title:s platypus", keys=titled, window=1)) == []
        assert titled.checks == 0

    def test_an_older_title_window_scores_its_slice_of_the_title_matches(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        for i in range(1, 7):
            _session(tmp_path, f"s{i}", "the platypus note", 1000 * i)
        _session(tmp_path, "other", "the platypus note", 3500)
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)
        # Title matches newest first: s6, s5 | s4, s3 | s2, s1; "other" is no match.
        assert sorted(_keys(log.search_sessions("title:s platypus"))) == ["s5", "s6"]
        older = log.search_sessions("title:s platypus", window=1)
        assert sorted(_keys(older)) == ["s3", "s4"]
        assert (older.start, older.searched, older.eligible) == (2, 4, 6)

    def test_a_folder_scoped_older_window_counts_the_folder_alone(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        for i in range(1, 9):
            _session(tmp_path, f"s{i}", "the platypus note", 1000 * i)
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)
        in_folder = {"s1", "s2", "s4", "s5", "s7"}

        class _Folder:
            def narrow(self, metas, _canonical):
                return [m for m in metas if m["key"] in in_folder]

        scope = _Folder()
        assert sorted(_keys(log.search_sessions("platypus", folders=scope))) == ["s5", "s7"]
        older = log.search_sessions("platypus", folders=scope, window=1)
        assert sorted(_keys(older)) == ["s2", "s4"]
        assert (older.start, older.searched, older.eligible) == (2, 4, 5)

    def test_every_visible_session_is_reachable_past_interleaved_private_ones(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # 150 visible sessions, newest first v149..v0; 60 private ones interleaved
        # among the sessions older than the newest window of 100.
        for i in range(150):
            _session(tmp_path, f"v{i:03d}", "the platypus note", 10_000 + 10 * i)
        for j in range(60):
            mode = "incognito" if j % 2 else "temporary"
            _session(tmp_path, f"p{j:02d}", "the platypus note", 10_001 + 8 * j, mode=mode)
        _configure_window(monkeypatch, 100)
        log = ConversationLog(base_dir=tmp_path)
        visible = {f"v{i:03d}" for i in range(150)}
        found: set[str] = set()
        counts = []
        for window in range(3):
            rows = log.search_sessions("platypus", limit=200, window=window, visible_only=True)
            found |= set(_keys(rows))
            counts.append((rows.start, rows.searched, rows.eligible))
        assert found == visible
        assert counts == [(0, 100, 150), (100, 150, 150), (200, 150, 150)]
        last = log.search_sessions("platypus", limit=200, window=1, visible_only=True)
        assert next_search_window(last) is None

    @staticmethod
    def _store_with_private_sessions_in_window_0(base: Path, private: int) -> None:
        """290 visible sessions v289..v000, *private* ones among the newest 100."""
        for i in range(290):
            _session(base, f"v{i:03d}", "the platypus note", 10_000 + 10 * i)
        for j in range(private):
            mode = "incognito" if j % 2 else "temporary"
            _session(base, f"p{j:02d}", "the platypus note", 12_205 + 20 * j, mode=mode)

    @staticmethod
    def _scan_windows(base: Path, monkeypatch, visible_only: bool, windows: int):
        """Each window's matched keys, transcript reads and counts."""
        seen: list[str] = []
        original = history_search._has_user_content

        def _spy(log, meta, *, indexed):
            seen.append(meta["key"])
            return original(log, meta, indexed=indexed)

        monkeypatch.setattr(history_search, "_has_user_content", _spy)
        log = ConversationLog(base_dir=base)
        found: list[str] = []
        reads, counts = [], []
        for window in range(windows):
            seen.clear()
            rows = log.search_sessions(
                "platypus", limit=400, window=window, visible_only=visible_only
            )
            reads.append(len(seen))
            counts.append((rows.start, rows.searched, rows.eligible))
            found += _keys(rows)
        return found, reads, counts

    def test_visible_only_windows_score_every_visible_session_once_whatever_window_0_holds(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # 30 private sessions sit among the newest 100. Under visible_only they take
        # no window slot, so windows 0..2 together score each of the 290 visible
        # sessions exactly once, and the counts are those of a store with none.
        _configure_window(monkeypatch, 100)
        with_private = tmp_path / "with"
        without = tmp_path / "without"
        with_private.mkdir()
        without.mkdir()
        self._store_with_private_sessions_in_window_0(with_private, 30)
        self._store_with_private_sessions_in_window_0(without, 0)
        found, reads, counts = self._scan_windows(with_private, monkeypatch, True, 4)
        assert sorted(found) == sorted(f"v{i:03d}" for i in range(290))
        assert counts == [(0, 100, 290), (100, 200, 290), (200, 290, 290), (300, 290, 290)]
        assert reads == [100, 100, 90, 0]
        assert self._scan_windows(without, monkeypatch, True, 4)[1:] == (reads, counts)

    def test_the_owner_windows_are_positional_over_every_session(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # Without visible_only every window slices all 320 sessions by recency,
        # private ones included, so each is scored once and the ranges follow on.
        _configure_window(monkeypatch, 100)
        self._store_with_private_sessions_in_window_0(tmp_path, 30)
        found, reads, counts = self._scan_windows(tmp_path, monkeypatch, False, 5)
        everyone = [f"v{i:03d}" for i in range(290)] + [f"p{j:02d}" for j in range(30)]
        assert sorted(found) == sorted(everyone)
        assert counts == [
            (0, 100, 320),
            (100, 200, 320),
            (200, 300, 320),
            (300, 320, 320),
            (400, 320, 320),
        ]
        assert reads == [100, 100, 100, 20, 0]

    def test_a_private_session_pushing_one_out_of_the_newest_window_offers_the_next(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # Newest first: secret (incognito), s5, s4, s3, s2 | s1 at W=5. The owner's
        # window 0 says s1 was left out and window 1 finds it; under visible_only the
        # five visible sessions fit window 0 and no older window exists.
        _five_sessions(tmp_path)
        _session(tmp_path, "secret", "the platypus note", 6000, mode="incognito")
        _configure_window(monkeypatch, 5)
        log = ConversationLog(base_dir=tmp_path)
        newest = log.search_sessions("platypus")
        assert "s1" not in _keys(newest)
        assert next_search_window(newest) == 1
        assert _keys(log.search_sessions("platypus", window=1)) == ["s1"]
        visible = log.search_sessions("platypus", visible_only=True)
        assert "s1" in _keys(visible)
        assert search_scan(visible) is None
        assert _keys(log.search_sessions("platypus", window=1, visible_only=True)) == []

    def test_a_private_session_in_the_newest_window_moves_no_visible_only_count(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        before = ConversationLog(base_dir=tmp_path).search_sessions(
            "platypus", window=1, visible_only=True
        )
        _session(tmp_path, "secret", "the platypus note", 6000, mode="incognito")
        after = ConversationLog(base_dir=tmp_path).search_sessions(
            "platypus", window=1, visible_only=True
        )
        assert (after.start, after.searched, after.eligible) == (2, 4, 5)
        assert (before.start, before.searched, before.eligible) == (2, 4, 5)
        assert _keys(after) == _keys(before) == ["s3", "s2"]

    def test_a_private_session_in_window_0_keeps_owner_rows_inside_their_range(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # Owner order is secret, s5 | s4, s3 | s2, s1 at W=2: every window holds
        # its own positional slice, and the last ends at the sixth session.
        _five_sessions(tmp_path)
        _session(tmp_path, "secret", "the platypus note", 6000, mode="incognito")
        _configure_window(monkeypatch, 2)
        found, reads, counts = self._scan_windows(tmp_path, monkeypatch, False, 4)
        assert sorted(found[:2]) == ["s5", "secret"]
        assert sorted(found[2:4]) == ["s3", "s4"]
        assert sorted(found[4:]) == ["s1", "s2"]
        assert counts == [(0, 2, 6), (2, 4, 6), (4, 6, 6), (6, 6, 6)]
        assert reads == [2, 2, 2, 0]

    def test_a_window_past_the_oldest_session_says_none_is_that_old(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        _five_sessions(tmp_path)
        _session(tmp_path, "secret", "the platypus note", 500, mode="incognito")
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)
        past = log.search_sessions("platypus", window=3, visible_only=True)
        assert list(past) == []
        assert search_coverage_note(past) == "There are only 5 sessions; no session is that old."
        owner = log.search_sessions("platypus", window=3)
        assert list(owner) == []
        assert search_coverage_note(owner) == "There are only 6 sessions; no session is that old."

    def test_an_older_window_runs_its_own_flight(self, tmp_path: Path, monkeypatch) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        log = ConversationLog(base_dir=tmp_path)
        projection = log._catalog_projection
        original = SessionCatalogProjection._search_sessions
        newest_running = threading.Event()
        release = threading.Event()
        passes: list[int] = []

        def _held(self, query, limit, *args, window=0, **kwargs):
            passes.append(window)
            if not window:
                newest_running.set()
                assert release.wait(10)
            return original(self, query, limit, *args, window=window, **kwargs)

        monkeypatch.setattr(SessionCatalogProjection, "_search_sessions", _held)
        newest: list[list[dict]] = []
        older: list[list[dict]] = []
        first = threading.Thread(target=lambda: newest.append(projection.search_sessions("wombat")))
        first.start()
        try:
            assert newest_running.wait(10)
            second = threading.Thread(
                target=lambda: older.append(projection.search_sessions("wombat", window=1))
            )
            second.start()
            # It answers while the newest window's flight is still held: it did not join it.
            second.join(10)
            assert not second.is_alive()
        finally:
            release.set()
            first.join(10)
        assert [_keys(rows) for rows in older] == [["s2"]]
        assert newest == [[]]
        assert sorted(passes) == [0, 1]

    def test_a_visible_only_search_runs_its_own_flight(self, tmp_path: Path, monkeypatch) -> None:
        # The owner's search holds a private row a visible_only caller must not get.
        _five_sessions(tmp_path)
        _session(tmp_path, "secret", "the wombat note", 6000, mode="incognito")
        _configure_window(monkeypatch, 2)
        projection = ConversationLog(base_dir=tmp_path)._catalog_projection
        original = SessionCatalogProjection._search_sessions
        owner_running = threading.Event()
        release = threading.Event()

        def _held(self, query, limit, *args, visible_only=False, **kwargs):
            if not visible_only:
                owner_running.set()
                assert release.wait(10)
            return original(self, query, limit, *args, visible_only=visible_only, **kwargs)

        monkeypatch.setattr(SessionCatalogProjection, "_search_sessions", _held)
        owner: list[list[dict]] = []
        hidden: list[list[dict]] = []
        first = threading.Thread(target=lambda: owner.append(projection.search_sessions("wombat")))
        first.start()
        try:
            assert owner_running.wait(10)
            second = threading.Thread(
                target=lambda: hidden.append(
                    projection.search_sessions("wombat", visible_only=True)
                )
            )
            second.start()
            second.join(10)
            assert not second.is_alive()
        finally:
            release.set()
            first.join(10)
        assert [_keys(rows) for rows in owner] == [["secret"]]
        assert [_keys(rows) for rows in hidden] == [[]]

    def test_private_sessions_do_not_change_the_counts(self, tmp_path: Path, monkeypatch) -> None:
        _five_sessions(tmp_path)
        _configure_window(monkeypatch, 2)
        without = ConversationLog(base_dir=tmp_path).search_sessions(
            "platypus", window=1, visible_only=True
        )
        _session(tmp_path, "secret", "the platypus note", 2500, mode="incognito")
        with_private = ConversationLog(base_dir=tmp_path).search_sessions(
            "platypus", window=1, visible_only=True
        )
        counts = (without.start, without.searched, without.eligible)
        assert counts == (with_private.start, with_private.searched, with_private.eligible)


class TestTheCoverage:
    def test_the_scan_block(self) -> None:
        assert search_scan(SearchRows(searched=2, eligible=5)) == {
            "start": 0,
            "searched": 2,
            "total": 5,
        }
        assert search_scan(SearchRows(searched=5, eligible=5)) is None
        assert search_scan(SearchRows(start=4, searched=5, eligible=5)) == {
            "start": 4,
            "searched": 5,
            "total": 5,
        }
        assert search_scan(SearchRows(start=4, searched=0, eligible=0)) == {
            "start": 4,
            "searched": 0,
            "total": 0,
        }, "an emptied older window still reports its smaller total"
        assert search_scan(SearchRows()) is None, "a keys-only search reports no count"

    def test_the_next_window(self) -> None:
        assert next_search_window(SearchRows(searched=2000, eligible=5000, size=2000)) == 1
        assert (
            next_search_window(SearchRows(start=2000, searched=4000, eligible=5000, size=2000)) == 2
        )
        last = SearchRows(start=4000, searched=5000, eligible=5000, size=2000)
        assert next_search_window(last) is None
        assert next_search_window([]) is None

    def test_the_notes(self) -> None:
        rows = SearchRows(start=2000, searched=4000, eligible=5150, size=2000)
        assert search_coverage_note(rows) == (
            "Searched sessions 2,001 to 4,000 of 5,150, newest first; "
            "older sessions were not searched."
        )
        assert search_window_hint(rows) == (
            "To search older sessions (the next 1,150 sessions), call again with window=2."
        )
        one_left = SearchRows(start=2000, searched=4000, eligible=4001, size=2000)
        assert search_window_hint(one_left) == (
            "To search older sessions (the next 1 session), call again with window=2."
        )
        last = SearchRows(start=4000, searched=5150, eligible=5150, size=2000)
        assert search_coverage_note(last).endswith("no older sessions remain.")
        assert search_window_hint(last) == ""
        past = SearchRows(start=6000, searched=5150, eligible=5150, size=2000)
        assert search_coverage_note(past) == (
            "There are only 5,150 sessions; no session is that old."
        )

    def test_a_copy_keeps_the_start_and_size(self) -> None:
        copy = SearchRows([{"key": "a"}], start=2, searched=4, eligible=5, size=2).copy_rows()
        assert (copy.start, copy.size) == (2, 2)


def _make_app(log: ConversationLog) -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log)
    app.router.add_get("/api/sessions/search", api_sessions_search)
    return app


@pytest.mark.asyncio
async def test_the_dashboard_search_takes_a_window(tmp_path: Path, monkeypatch) -> None:
    _five_sessions(tmp_path)
    _configure_window(monkeypatch, 2)
    async with TestClient(TestServer(_make_app(ConversationLog(base_dir=tmp_path)))) as client:

        async def _search(**params: str) -> dict:
            response = await client.get("/api/sessions/search", params={"q": "wombat", **params})
            return await response.json()

        body = await _search()
        assert body["sessions"] == [] and body["scan"] == {"start": 0, "searched": 2, "total": 5}
        body = await _search(window="1")
        assert _keys(body["sessions"]) == ["s2"]
        assert body["scan"] == {"start": 2, "searched": 4, "total": 5}
        for invalid in ("-1", "x", "1.5", ""):
            body = await _search(window=invalid)
            assert body["scan"]["start"] == 0, invalid
        body = await _search(window=str(SEARCH_WINDOW_INDEX_MAX + 5))
        assert body["sessions"] == []
        assert body["scan"]["start"] == SEARCH_WINDOW_INDEX_MAX * 2
        body = await _search(window="1", exclude_incognito="1")
        assert _keys(body["sessions"]) == ["s2"]
        assert body["scan"] == {"start": 2, "searched": 4, "total": 5}


def _chat_history_store(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    log = ConversationLog(base_dir=tmp_path / "home" / "sessions")
    for i in range(1, 6):
        key = f"dashboard_chat-{i}"
        log.append(key, "user", "the platypus note" + (" wombat" if i == 2 else ""))
        os.utime(log._path(key), (_EPOCH + 1000 * i, _EPOCH + 1000 * i))
    _configure_window(monkeypatch, 2)


def test_search_chat_history_takes_a_window(tmp_path: Path, monkeypatch) -> None:
    _chat_history_store(tmp_path, monkeypatch)
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "wombat"})
    assert out.startswith("No matching conversations found.")
    assert "call again with window=1." in out
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "wombat", "window": 1})
    assert "dashboard_chat-2" in out
    assert "Searched sessions 3 to 4 of 5, newest first" in out
    assert "call again with window=2." in out
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "platypus", "window": 2})
    assert "dashboard_chat-1" in out and "no older sessions remain." in out
    assert "window=3" not in out


def test_search_chat_history_windows_skip_private_sessions(tmp_path: Path, monkeypatch) -> None:
    # A newest incognito session takes no window slot: window 1 is still the third
    # and fourth visible sessions, and the counts are those of a store without it.
    _chat_history_store(tmp_path, monkeypatch)
    _session(tmp_path / "home" / "sessions", "dashboard_secret", "platypus", 9000, "incognito")
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "wombat", "window": 1})
    assert "dashboard_chat-2" in out
    assert "Searched sessions 3 to 4 of 5, newest first" in out
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "platypus", "window": 2})
    assert "dashboard_chat-1" in out and "no older sessions remain." in out
    assert "dashboard_secret" not in out


def test_search_chat_history_title_limit_skips_private_sessions(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    sessions = tmp_path / "home" / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    _session(sessions, "visible", "notes", 1000, title="release visible")
    for i, mode in enumerate(("incognito", "temporary", "incognito"), start=1):
        _session(sessions, f"private-{i}", "notes", 1000 + i, mode, "release private")
    _configure_window(monkeypatch, 2)

    out = mcp_core._call_tool_inner("search_chat_history", {"query": "title:release", "limit": 1})

    assert "visible" in out
    assert "private-" not in out


@pytest.mark.asyncio
async def test_the_excluding_search_windows_skip_private_sessions(
    tmp_path: Path, monkeypatch
) -> None:
    # exclude_incognito drops private rows, so its windows slice visible sessions;
    # the owner's own search stays positional over every session.
    _five_sessions(tmp_path)
    _session(tmp_path, "secret", "the platypus note", 6000, mode="incognito")
    _configure_window(monkeypatch, 2)
    async with TestClient(TestServer(_make_app(ConversationLog(base_dir=tmp_path)))) as client:

        async def _search(**params: str) -> dict:
            response = await client.get("/api/sessions/search", params={"q": "wombat", **params})
            return await response.json()

        body = await _search(window="1", exclude_incognito="1")
        assert _keys(body["sessions"]) == ["s2"]
        assert body["scan"] == {"start": 2, "searched": 4, "total": 5}
        body = await _search(window="1")
        assert body["sessions"] == []
        assert body["scan"] == {"start": 2, "searched": 4, "total": 6}
        body = await _search(window="2")
        assert _keys(body["sessions"]) == ["s2"]


def test_search_chat_history_keeps_a_window_to_local_history(tmp_path: Path, monkeypatch) -> None:
    _chat_history_store(tmp_path, monkeypatch)
    out = mcp_core._call_tool_inner(
        "search_chat_history", {"query": "wombat", "window": 1, "crew": "peer"}
    )
    assert out == "window searches this gateway's history only; call it without crew."


def test_the_tool_schema_bounds_the_window() -> None:
    assert validate_tool_args({"query": "x"}, SEARCH_CHAT_HISTORY_SCHEMA)["window"] == 0
    for bad in (-1, SEARCH_WINDOW_INDEX_MAX + 1):
        with pytest.raises(ValidationError):
            validate_tool_args({"query": "x", "window": bad}, SEARCH_CHAT_HISTORY_SCHEMA)


def test_an_app_search_forwards_the_window() -> None:
    from kiro_crew.dashboard.handlers.sessions_parts import history_reads

    calls: list[dict] = []

    class _Log:
        def search_sessions(self, q, limit, **kwargs):
            calls.append({"q": q, "limit": limit, **kwargs})
            return SearchRows()

    history_reads._app_search(_Log(), "notes-app", "platypus", 5, None, 2)
    assert calls[0]["window"] == 2
    assert isinstance(calls[0]["keys"], history_reads._AppOwnedKeys)
