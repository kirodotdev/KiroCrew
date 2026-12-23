"""A restart with many archived chats: one read per first line, and heavy walks wait.

The startup restore needs every transcript's metadata line three times (the tab-id
index, the listing, the choice of recent chats). These tests pin that each line is read
from disk once, that a chat closed between two of those walks still stays closed, and
that the search warm-up and the owner-only sweep start after the chats are back yet
always run. Every wait is bounded.
"""

from __future__ import annotations

import asyncio
import builtins
import inspect
import json
import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import history_first_lines, history_index_worker
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import saved_chats_gate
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
    _floor_monkeypatch.setattr(srv.cautious_boot, "pause_before", AsyncMock(return_value=None))
    _floor_monkeypatch.setattr(srv.chat, "restore_open_slots_async", AsyncMock(return_value=0))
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
    """Stand in for an open tab's restore: its chained read builds the tab-id index."""

    async def _open(st: DashboardState, **_kwargs: object) -> int:
        assert st.conversation_log is not None
        await asyncio.to_thread(st.conversation_log._rebuild_tab_id_index)
        if then is not None:
            then(st.conversation_log)
        return 0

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

    @pytest.mark.asyncio
    async def test_a_line_unreadable_at_first_look_still_comes_back(
        self, state, monkeypatch
    ) -> None:
        log = state.conversation_log
        real = log.get_metadata_status
        busy = ["dashboard_chat-100-100"]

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
        "listed": (state.conversation_log, "list_sessions_indexed"),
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


@pytest.fixture
def walks(monkeypatch) -> list[str]:
    """The two history walks, recorded instead of run."""
    ran: list[str] = []

    class _Supervisor:
        gave_up = True

        def __init__(self, _sessions_dir: object) -> None:
            pass

        def start(self) -> None:
            ran.append("indexer")

        def request_stop(self) -> None:
            pass

        def reap(self) -> None:
            pass

    monkeypatch.setattr(history_index_worker, "SessionIndexWorkerSupervisor", _Supervisor)
    monkeypatch.setattr(srv, "tighten_data_home", lambda *_a, **_k: ran.append("sweep"))
    monkeypatch.setattr(ConversationLog, "warm_listing_index", lambda *_a: ran.append("listing"))
    monkeypatch.setattr(ConversationLog, "warm_search", lambda *_a: ran.append("search"))
    return ran


def _kick(state: DashboardState, after: asyncio.Event | None) -> asyncio.Future:
    srv._kick_session_search_index(state, after=after)
    srv._kick_owner_only_sweep(state, after=after)
    tasks = list(state._background_tasks)
    # Not the restore's to cancel: these are the tasks under test.
    state._background_tasks.clear()
    return asyncio.gather(*tasks)


_ALL = ["indexer", "listing", "search", "sweep"]


class TestTheWalksWait:
    @pytest.mark.asyncio
    async def test_they_start_once_the_chats_are_back(self, state, walks, monkeypatch) -> None:
        during: list[list[str]] = []
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _open(_st, **_kwargs: object) -> int:
            entered.set()
            await release.wait()
            during.append([w for w in walks if w != "indexer"])
            return 0

        monkeypatch.setattr(srv.chat, "restore_open_slots_async", _open)
        done = _kick(state, state.startup_tabs_rebuilt)
        restore = asyncio.ensure_future(_restore(state))
        await await_until(entered)
        release.set()
        await await_until(restore)
        await await_until(done)
        assert during == [[]]
        assert sorted(walks) == _ALL

    @pytest.mark.asyncio
    async def test_they_run_when_the_restore_fails(self, state, walks, monkeypatch) -> None:
        monkeypatch.setattr(
            srv.chat, "restore_open_slots_async", AsyncMock(side_effect=RuntimeError("boom"))
        )
        done = _kick(state, state.startup_tabs_rebuilt)
        with pytest.raises(RuntimeError, match="boom"):
            await _restore(state)
        await await_until(done)
        assert sorted(walks) == _ALL

    @pytest.mark.asyncio
    async def test_they_run_when_the_restore_is_stopped(self, state, walks, monkeypatch) -> None:
        entered = asyncio.Event()

        async def _open(_st, **_kwargs: object) -> int:
            entered.set()
            await asyncio.Event().wait()
            return 0

        monkeypatch.setattr(srv.chat, "restore_open_slots_async", _open)
        done = _kick(state, state.startup_tabs_rebuilt)
        restore = asyncio.ensure_future(srv._restore_dashboard_sessions(state, _cfg()))
        await await_until(entered)
        restore.cancel()
        await asyncio.gather(restore, return_exceptions=True)
        assert restore.cancelled()
        await await_until(done)
        assert sorted(walks) == _ALL

    @pytest.mark.asyncio
    async def test_they_run_beside_a_restore_that_hangs(
        self, state, walks, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(saved_chats_gate, "RESTORE_WAIT_SECS", 0.0)
        await await_until(_kick(state, state.startup_tabs_rebuilt))
        assert not state.startup_tabs_rebuilt.is_set()
        assert sorted(walks) == _ALL
        waited = [r.args[1] for r in caplog.records if "still being restored" in str(r.msg)]
        assert sorted(waited) == ["the owner-only file sweep", "the search warm-up"]

    @pytest.mark.asyncio
    async def test_an_entrypoint_with_no_restore_waits_for_nothing(self, state, walks) -> None:
        await await_until(_kick(state, None))
        assert sorted(walks) == _ALL

    def test_only_the_dashboard_entrypoint_waits(self) -> None:
        kicks = ("_kick_session_search_index(state", "_kick_owner_only_sweep(state")
        dashboard = inspect.getsource(srv.start_dashboard)
        headless = inspect.getsource(srv.start_api_server)
        assert [f"{k}, after=state.startup_tabs_rebuilt)" in dashboard for k in kicks] == [
            True,
            True,
        ]
        assert [f"{k})" in headless for k in kicks] == [True, True]
