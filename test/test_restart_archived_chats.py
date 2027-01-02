"""A restart with many archived chats: one read per first line.

The startup restore needs every transcript's metadata line three times (the tab-id
index, the listing, the choice of recent chats). These tests pin that each line is read
from disk once, and that a chat closed between two of those walks still stays closed.
Every wait is bounded. That the search warm-up and the owner-only sweep wait for the chats
is pinned by ``test_owner_only_files.py`` and the quiet queue's own tests.
"""

from __future__ import annotations

import asyncio
import builtins
import json
import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from restore_window_helpers import no_search_after_the_restore

from kiro_crew import history_first_lines
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import ConversationLog
from kiro_crew.history_cache import _METADATA_CACHE_MAX, _LRUCache, metadata_entry_weight
from kiro_crew.testing.wait import await_until

#: The metadata cache's normal bound in these tests: far fewer than the saved chats.
SMALL_CACHE = 4
ARCHIVED = 30


def _write_chat(home: Path, name: str, **meta: object) -> Path:
    head = {"_type": "metadata", "created_at": "2026-03-23T10:00:00", "title": name}
    head.update(tab_id=f"tab-{name}", **meta)
    row = {"role": "user", "content": "hi", "ts": "2026-03-23T10:00:00"}
    path = home / f"dashboard_{name}.jsonl"
    path.write_text(f"{json.dumps(head)}\n{json.dumps(row)}\n", encoding="utf-8", newline="\n")
    return path


def _archived(i: int) -> str:
    return f"chat-{i}-{i}"


@pytest.fixture
def state(tmp_path, _floor_monkeypatch) -> DashboardState:
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr(cp, "live_loop_slot_keys", lambda: set())
    # One try: a restore that fails is over at once.
    _floor_monkeypatch.setattr(owed_tabs, "RETRY_PAUSES_S", ())  # flake-ok: no pause, not a bound
    _floor_monkeypatch.setattr(
        channel_slots,
        "RECONCILE_INTERVAL_SECS",
        3600,  # flake-ok: keeps the periodic pass out of the test, no wait depends on it
    )
    for i in range(ARCHIVED):
        _write_chat(tmp_path, _archived(i), closed=True)
    _write_chat(tmp_path, "chat-100-100", folder_id="f1")
    _write_chat(tmp_path, "chat-101-101", pinned=True)
    _write_chat(tmp_path, "chat-102-102")
    log = ConversationLog(base_dir=tmp_path)
    log._meta_cache = _LRUCache(SMALL_CACHE)
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.remove = AsyncMock()
    return DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=log,
    )


def _cfg() -> SimpleNamespace:
    return SimpleNamespace(
        dashboard=SimpleNamespace(
            restore_sessions=False,
            restore_window_minutes=30,
            idle_slot_sweep_days=0,
            surface_channel_sessions=False,
        )
    )


def _build_index_first(state: DashboardState, monkeypatch: pytest.MonkeyPatch, then=None) -> None:
    """As after an open tab's restore: its chained read builds the tab-id index."""
    real = srv.chat.restore_open_slots_async

    async def _open(st: DashboardState, **kwargs) -> int:
        assert st.conversation_log is not None
        await asyncio.to_thread(st.conversation_log._rebuild_tab_id_index)
        if then is not None:
            then(st.conversation_log)
        return await real(st, **kwargs)

    monkeypatch.setattr(srv.chat, "restore_open_slots_async", _open)


async def _restore(state: DashboardState) -> None:
    try:
        await await_until(asyncio.ensure_future(srv._restore_dashboard_sessions(state, _cfg())))
    finally:
        tasks = [t for t in state._background_tasks if not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class TestFirstLines:
    @pytest.mark.asyncio
    async def test_each_archived_chat_is_opened_once(self, state, tmp_path, monkeypatch) -> None:
        opened: Counter[str] = Counter()
        real_open = builtins.open

        def counting(file, *a, **k):
            if isinstance(file, (str, os.PathLike)) and os.fspath(file).endswith(".jsonl"):
                opened[Path(file).stem] += 1
            return real_open(file, *a, **k)

        no_search_after_the_restore(monkeypatch)
        _build_index_first(state, monkeypatch)
        with monkeypatch.context() as m:
            m.setattr(builtins, "open", counting)
            await _restore(state)

        assert {n: opened[f"dashboard_{n}"] for n in map(_archived, range(ARCHIVED))} == {
            _archived(i): 1 for i in range(ARCHIVED)
        }
        assert set(state._slots) == {"chat-100-100", "chat-101-101"}
        assert state.conversation_log._tab_id_index["tab-chat-0-0"] == ["dashboard:chat-0-0"]

    @pytest.mark.asyncio
    async def test_only_chats_that_come_back_pay_a_read_of_their_own(
        self, state, monkeypatch
    ) -> None:
        asked: list[str] = []
        real = cp._prefetch_recent_session

        def prefetch(log, key, session, **k):
            asked.append(key)
            return real(log, key, session, **k)

        monkeypatch.setattr(cp, "_prefetch_recent_session", prefetch)
        await _restore(state)
        assert sorted(asked) == ["dashboard_chat-100-100", "dashboard_chat-101-101"]

    @pytest.mark.parametrize("fails", [False, True])
    @pytest.mark.asyncio
    async def test_the_cache_bound_comes_back(self, state, monkeypatch, fails) -> None:
        cache = state.conversation_log._meta_cache
        held: list[int] = []

        def then(_log) -> None:
            held.append(len(cache))
            if fails:
                raise RuntimeError("boom")

        _build_index_first(state, monkeypatch, then)
        if fails:
            with pytest.raises(RuntimeError, match="boom"):
                await _restore(state)
        else:
            await _restore(state)
        assert held == [ARCHIVED + 3]
        assert cache._maxsize == SMALL_CACHE
        assert len(cache) <= SMALL_CACHE

    @pytest.mark.parametrize("which", ["100", "101"], ids=["filed", "pinned"])
    @pytest.mark.asyncio
    async def test_a_line_unreadable_at_first_look_still_comes_back(
        self, state, monkeypatch, which
    ) -> None:
        log = state.conversation_log
        real = log.get_metadata_status
        busy = [f"dashboard_chat-{which}-{which}"]

        def status(key):
            if key in busy:
                busy.remove(key)
                return {}, False
            return real(key)

        monkeypatch.setattr(log, "get_metadata_status", status)
        await _restore(state)
        assert busy == []
        assert set(state._slots) == {"chat-100-100", "chat-101-101"}

    @pytest.mark.parametrize("fails", [False, True])
    @pytest.mark.asyncio
    async def test_large_lines_stay_under_the_byte_bound(
        self, state, tmp_path, monkeypatch, fails
    ) -> None:
        bound = 60_000
        cache = _LRUCache(SMALL_CACHE, max_weight=bound, weigh=metadata_entry_weight)
        state.conversation_log._meta_cache = cache
        for i in range(ARCHIVED):
            _write_chat(tmp_path, _archived(i), closed=True, extra={"notes": ["x" * 9_000]})
        # Heavier than the whole bound, and open: never held, still restored.
        _write_chat(tmp_path, "chat-103-103", folder_id="f1", extra={"notes": ["y" * bound]})
        held: list[tuple[int, int]] = []

        def then(_log) -> None:
            held.append((len(cache), cache.total_weight()))
            if fails:
                raise RuntimeError("boom")

        _build_index_first(state, monkeypatch, then)
        if fails:
            with pytest.raises(RuntimeError, match="boom"):
                await _restore(state)
        else:
            await _restore(state)
            assert set(state._slots) == {"chat-100-100", "chat-101-101", "chat-103-103"}
        [(entries, weight)] = held
        assert SMALL_CACHE < entries < ARCHIVED
        assert weight <= bound
        assert (cache._maxsize, cache._max_weight) == (SMALL_CACHE, bound)
        assert len(cache) <= SMALL_CACHE
        assert cache.total_weight() <= bound

    def test_ten_thousand_ordinary_chats_all_stay(self, tmp_path) -> None:
        log = ConversationLog(base_dir=tmp_path)
        cache = log._meta_cache
        assert cache._max_weight > 0
        with history_first_lines.hold_first_lines(log):
            for i in range(10_000):
                meta = {"_type": "metadata", "title": f"chat {i}", "closed": True}
                meta.update({f"field_{n}": f"value {n} of {i}" for n in range(20)})
                cache[_archived(i)] = ((i, i, i, i), 0, meta)
            assert len(cache) == 10_000
            assert cache.total_weight() < cache._max_weight
        assert len(cache) == cache._maxsize == _METADATA_CACHE_MAX

    def test_the_weight_counts_nested_and_wide_text(self) -> None:
        def weight(meta: dict) -> int:
            return metadata_entry_weight(((0, 0, 0, 0), 0, meta))

        empty = weight({})
        assert weight({"a": [{"b": {"c": "x" * 5_000}}]}) - empty > 5_000
        assert weight({"a": {"k" * 5_000: 1}}) - empty > 5_000
        assert weight({"a": ["\u4e2d" * 5_000]}) - empty > 10_000

    def test_no_log_holds_nothing(self) -> None:
        with history_first_lines.hold_first_lines(None):
            pass


class TestAClosedChatStaysClosed:
    @pytest.mark.parametrize("writer", ["this process", "another process"])
    @pytest.mark.asyncio
    async def test_closed_after_the_first_walk(self, state, tmp_path, monkeypatch, writer) -> None:
        def close(log: ConversationLog) -> None:
            if writer == "this process":
                log.update_metadata("dashboard:chat-100-100", {"closed": True})
                return
            spare = tmp_path / "spare"
            spare.mkdir()
            path = tmp_path / "dashboard_chat-100-100.jsonl"
            before = path.stat()
            fresh = _write_chat(spare, "chat-100-100", folder_id="f1", closed=True)
            replace_with_retry(fresh, path)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

        _build_index_first(state, monkeypatch, close)
        await _restore(state)
        assert set(state._slots) == {"chat-101-101"}

    @pytest.mark.asyncio
    async def test_closed_after_the_chats_were_judged(self, state, monkeypatch) -> None:
        real = cp.recent_candidates

        def judge_then_close(log, sessions, **k):
            kept = real(log, sessions, **k)
            log.update_metadata("dashboard:chat-100-100", {"closed": True})
            return kept

        monkeypatch.setattr(cp, "recent_candidates", judge_then_close)
        await _restore(state)
        assert set(state._slots) == {"chat-101-101"}

    @pytest.mark.parametrize("held", ["listed", "judged"])
    @pytest.mark.asyncio
    async def test_closed_while_a_walk_runs_and_not_saved_yet(
        self, state, monkeypatch, held
    ) -> None:
        """The close is recorded at once; its ``closed`` flag reaches the file later."""

        def close() -> None:
            channel_slots.note_slot_closed(state, "chat-100-100")

        _hold_walk(state, monkeypatch, held, close)
        await _restore(state)
        assert set(state._slots) == {"chat-101-101"}


def _hold_walk(
    state: DashboardState, monkeypatch: pytest.MonkeyPatch, held: str, act: Callable[[], None]
) -> None:
    """Run *act* on the loop while the walk *held* has its answer and has not returned it."""
    loop = asyncio.get_running_loop()
    owner, name = {
        "listed": (state.conversation_log, "list_sessions_status"),
        "judged": (cp, "recent_candidates"),
    }[held]
    real = getattr(owner, name)

    async def on_loop() -> None:
        act()

    def walk(*args, **kwargs):
        answer = real(*args, **kwargs)
        asyncio.run_coroutine_threadsafe(on_loop(), loop).result(timeout=30)
        return answer

    monkeypatch.setattr(owner, name, walk)


@pytest.mark.asyncio
async def test_a_chat_whose_reopen_fails_during_the_walk_comes_back(state, monkeypatch) -> None:
    """A reopen publishes its slot early and takes it back when it fails: no close."""
    _hold_walk(
        state, monkeypatch, "listed", lambda: state._slots.update({"chat-100-100": MagicMock()})
    )
    _hold_walk(state, monkeypatch, "judged", lambda: state._slots.pop("chat-100-100") and None)
    await _restore(state)
    assert set(state._slots) == {"chat-100-100", "chat-101-101"}
    assert not isinstance(state._slots["chat-100-100"], MagicMock)
