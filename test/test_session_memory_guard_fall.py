"""The memory guard's ``fall`` trigger, shared-runtime owner, and kernel OOM notices.

rfc-host-memory-guard.md §4.1 point 4, §4.2 and §4.4: on ``fall`` the guard measures
every candidate twice and stops the one that grew, not the largest, and stops
nothing when none grew; on a runtime several chats share, a tree whose root carries
one sharer's ACP session id is that sharer's (notice plus report), else every sharer
is told and no report is filed; a kernel OOM kill of a member a pass saw is told to
its chat and reported on its item, by pid and ``comm`` from the kernel log, or as the
most likely one when only the kill count rose. Fake process views throughout.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_session_memory_guard import (
    GATEWAY,
    FakeHost,
    FakeManager,
    _pytest_tree,
    _runtime,
    _shell_tree,
    _status,
)

from kiro_crew import session_memory_guard, session_memory_guard_hold, session_memory_guard_oom
from kiro_crew.kernel_oom_log import OomKill
from kiro_crew.resource_status import POSTURE_AMPLE, ResourceStatus
from kiro_crew.session_memory_guard import (
    GROWTH_TREE_MIN_MB,
    SEEN_TTL_SECS,
    Candidate,
    MemoryGuardState,
    ProcessView,
    owners,
    pick_growing,
    remember,
)
from kiro_crew.testing.clock import ManualClock


def _ample(gb: float = 40.0) -> ResourceStatus:
    return ResourceStatus(
        available_gb=gb,
        cpu_count=8,
        load_per_cpu=0.5,
        posture=POSTURE_AMPLE,
        pressure_gb=4.0,
        critical_gb=2.0,
    )


class _Host(FakeHost):
    """A FakeHost whose processes grow, or gain children, before the guard's second scan."""

    def __init__(self) -> None:
        super().__init__()
        self.session_ids: dict[int, str] = {}
        self.grow: dict[int, float] = {}
        self.scans = 0
        self.before_second_scan: list[tuple[int, bytes, float, int]] = []

    def view(self) -> ProcessView:
        self.scans += 1
        if self.scans == 2:
            for pid, cmd, mb, parent in self.before_second_scan:
                self.add(pid, cmd, mb, parent)
        grown = self.scans >= 2
        base = super().view()
        return ProcessView(
            children=base.children,
            cmdline=base.cmdline,
            rss_mb=lambda pid: base.rss_mb(pid) + (self.grow.get(pid, 0.0) if grown else 0.0),
            start_id=base.start_id,
            leftovers=base.leftovers,
            parent_of=base.parent_of,
            verifies_parents=True,
            is_shell_tool=base.is_shell_tool,
            session_id=lambda pid: self.session_ids.get(pid),
        )


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> _Host:
    fake = _Host()

    def view_off_the_loop() -> ProcessView:
        assert threading.current_thread() is not threading.main_thread()
        return fake.view()

    monkeypatch.setattr(session_memory_guard, "host_view", view_off_the_loop)
    monkeypatch.setattr(session_memory_guard, "GROWTH_REMEASURE_SECS", 0.0)
    monkeypatch.setattr(session_memory_guard, "FALL_CONFIRM_SECS", 0.0)
    # The one builder of the pass's inputs reads the pid there.
    monkeypatch.setattr(session_memory_guard_hold, "os", SimpleNamespace(getpid=lambda: GATEWAY))
    monkeypatch.setattr(session_memory_guard, "can_stop_trees", lambda: True)
    return fake


@pytest.fixture
def stops(monkeypatch: pytest.MonkeyPatch) -> list[Candidate]:
    stopped: list[Candidate] = []

    def fake_stop(candidate: Candidate, _protected: frozenset[int]) -> tuple[int, str]:
        stopped.append(candidate)
        return candidate.procs, "TERM"

    monkeypatch.setattr(session_memory_guard, "stop", fake_stop)
    return stopped


class TestFall:
    def test_the_growing_tree_is_stopped_not_the_largest(
        self, host: _Host, stops: list[Candidate], caplog: Any
    ) -> None:
        _runtime(host, 100)
        _pytest_tree(host, 100, 110, 3000.0)  # 6 GB of test workers, steady
        _runtime(host, 200)
        _shell_tree(host, 200, 210, 1000.0)  # 1 GB tool, growing
        host.grow[211] = 2048.0
        manager = FakeManager({"chat-a": 100, "chat-b": 200})
        caplog.set_level(logging.WARNING, logger="kiro_crew.session_memory_guard")
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert [c.root_pid for c in stops] == [210]
        key, notice, summary = manager.told[0]
        assert key == "chat-b"
        assert "falling fast" in notice and "falling ~5.0 GB/s" in notice
        assert summary is not None and "falling ~5.0 GB/s" in summary
        line = next(r.getMessage() for r in caplog.records if "Memory guard:" in r.getMessage())
        assert "trigger=fall" in line and "grew_mb=2048" in line and "fall_gb_per_s=5.00" in line

    def test_nothing_is_stopped_when_no_tree_grew(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        _runtime(host, 100)
        _pytest_tree(host, 100, 110, 3000.0)
        host.grow[111] = GROWTH_TREE_MIN_MB - 1.0
        manager = FakeManager({"chat-a": 100})
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert stops == []
        assert manager.told == []
        # The pass still saw the tree, so a kernel kill of it can be named later.
        assert 111 in manager._memory_guard.seen

    def test_a_tree_that_grows_by_starting_children_is_stopped(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        _runtime(host, 100)
        _pytest_tree(host, 100, 110, 3000.0)
        _runtime(host, 200)
        _shell_tree(host, 200, 210, 600.0)
        # A parallel build starts a 2 GB child during the guard's wait.
        host.before_second_scan.append((215, b"/usr/bin/cc1plus\x00x.cc", 2048.0, 210))
        manager = FakeManager({"chat-a": 100, "chat-b": 200})
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert [c.root_pid for c in stops] == [210]
        assert (215, "s215") in stops[0].targets  # the stop reaches the new child

    def test_a_fall_that_levelled_off_by_the_remeasure_stops_nothing(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        # Chat A's build made memory fall, then levelled off; chat B's small build
        # grows by one compiler in the re-measure second. B is not the cause.
        _runtime(host, 100)
        _shell_tree(host, 100, 110, 50_000.0)
        _runtime(host, 200)
        _shell_tree(host, 200, 210, 700.0)
        host.grow[211] = 400.0
        manager = FakeManager({"chat-a": 100, "chat-b": 200})
        asked_at: list[int] = []
        on_loop: list[bool] = []
        last: list[bool] = []

        def levelled(is_last: bool) -> bool:
            asked_at.append(host.scans)
            on_loop.append(threading.current_thread() is threading.main_thread())
            last.append(is_last)
            return False

        manager._memory_guard.fall_continues = levelled
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 3.4, "fall"))
        assert stops == [] and manager.told == []
        # Asked after the second scan, not before, then once a second for the
        # retries; only the last read re-arms the watch.
        retries = session_memory_guard.FALL_CONFIRM_RETRIES
        assert asked_at == [2] * (1 + retries)
        assert last == [False] * retries + [True]
        assert on_loop == [False] * (1 + retries)  # it reads procfs: never on the loop
        # Unknown, not "found nothing": the idle pressure recycle must not read a
        # pass whose trigger went away as leave to reset an idle session.
        assert manager._memory_guard.last_found is None

    def test_a_tree_still_growing_at_the_remeasure_is_stopped(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        _runtime(host, 200)
        _shell_tree(host, 200, 210, 1000.0)
        host.grow[211] = 2048.0
        manager = FakeManager({"chat-b": 200})
        manager._memory_guard.fall_continues = lambda _last: True
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert [c.root_pid for c in stops] == [210]
        assert host.scans == 2  # confirmed at once: no third scan

    def test_a_confirm_that_gives_up_ends_the_pass_at_once(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        # The guard turned off, free memory rose or sits under critical: no retry,
        # so the single-flight pass frees the guard as soon as it would have before.
        _runtime(host, 200)
        _shell_tree(host, 200, 210, 1000.0)
        host.grow[211] = 2048.0
        manager = FakeManager({"chat-b": 200})
        calls: list[bool] = []

        def gives_up(last: bool) -> bool | None:
            calls.append(last)
            return None

        manager._memory_guard.fall_continues = gives_up
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert stops == [] and calls == [False]
        assert manager._memory_guard.last_found is None

    def test_a_guard_turned_off_during_the_retries_stops_nothing(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        _runtime(host, 200)
        _shell_tree(host, 200, 210, 1000.0)
        host.grow[211] = 2048.0
        manager = FakeManager({"chat-b": 200})
        answers: list[bool | None] = [False, None]  # slowed, then the guard is off
        manager._memory_guard.fall_continues = lambda _last: answers.pop(0)
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert stops == [] and answers == []

    def test_a_fall_that_resumes_on_a_retry_is_stopped_on_its_growth_since_the_first_scan(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        # The runaway paused for the re-measure second (it grew nothing), so the
        # first confirm and one retry find the fall slowed; the next retry finds it
        # falling again. The pass stops the tree then, measured over the whole wait.
        _runtime(host, 200)
        _shell_tree(host, 200, 210, 1000.0)
        manager = FakeManager({"chat-b": 200})
        answers = [False, False, True]

        def resumes(_last: bool) -> bool:
            goes = answers.pop(0)
            if goes:
                host.grow[211] = 2048.0
            return goes

        manager._memory_guard.fall_continues = resumes
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert answers == []
        assert host.scans == 3  # re-scanned after the retry that confirmed
        assert [c.root_pid for c in stops] == [210]

    def test_a_tree_still_under_the_floor_is_never_picked(self) -> None:
        before = Candidate("k", 1, "tool", 2, "s2", "node", 100, 1, ((2, "s2"),))
        after = Candidate("k", 1, "tool", 2, "s2", "node", 400, 1, ((2, "s2"),))
        assert pick_growing([before], [after]) is None


def test_a_critical_pass_keeps_what_it_saw(host: _Host, stops: list[Candidate]) -> None:
    _runtime(host, 100)
    _pytest_tree(host, 100, 110, 100.0)  # under the floor: seen, not stopped
    manager = FakeManager({"chat-a": 100})
    asyncio.run(session_memory_guard.pressure_reclaim(manager, _status(), None, "critical"))
    assert stops == []
    assert {110, 111, 112} <= set(manager._memory_guard.seen)


def test_a_stopped_tree_is_forgotten(host: _Host, stops: list[Candidate]) -> None:
    _runtime(host, 100)
    _pytest_tree(host, 100, 110, 3000.0)
    manager = FakeManager({"chat-a": 100})
    asyncio.run(session_memory_guard.pressure_reclaim(manager, _status(), None, "critical"))
    assert [c.root_pid for c in stops] == [110]
    assert not {110, 111, 112} & set(manager._memory_guard.seen)


class TestSharedOwner:
    def test_the_root_session_id_names_the_one_sharer(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        _runtime(host, 100)
        _shell_tree(host, 100, 110, 3000.0)
        host.session_ids[110] = "sess-b"
        manager = FakeManager({"chat-a": 100, "chat-b": 100})
        for key, acp in (("chat-a", "sess-a"), ("chat-b", "sess-b")):
            manager._sessions[key].provider.client.session_id = acp
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _status(), None, "critical"))
        assert [c.root_pid for c in stops] == [110]
        assert [(key, summary is not None) for key, _n, summary in manager.told] == [
            ("chat-b", True)
        ]

    def test_an_id_no_sharer_has_tells_every_sharer_and_files_nothing(self) -> None:
        assert owners(["chat-a", "chat-b"], "sess-x", {"chat-a": "sess-a"}) == [
            "chat-a",
            "chat-b",
        ]
        assert owners(["chat-a", "chat-b"], None, {"chat-a": "sess-a"}) == ["chat-a", "chat-b"]
        # Two sharers with the same id are not one owner.
        assert owners(["a", "b"], "s", {"a": "s", "b": "s"}) == ["a", "b"]


class TestRemember:
    def test_views_expire_after_the_ttl(self) -> None:
        state = MemoryGuardState()
        member = session_memory_guard.Member(7, "s7", ("kas-rs",), 900)
        cand = Candidate("k", 1, "tool", 7, "s7", "kas-rs", 900, 1, ((7, "s7"),), (member,))
        remember(state, [cand], 0.0)
        remember(state, [], SEEN_TTL_SECS - 1)
        assert 7 in state.seen
        remember(state, [], SEEN_TTL_SECS)
        assert state.seen == {}


def _seen_manager(sessions: dict[str, int], at: float | None = None) -> FakeManager:
    """A manager whose guard saw ``kas-rs`` (pid 4242) in chat-a's tree on runtime 100."""
    manager = FakeManager(sessions)
    tenants: dict[int, list[str]] = {}
    for key, pid in sessions.items():
        tenants.setdefault(pid, []).append(key)
    member = session_memory_guard.Member(4242, "s4242", ("kas-rs",), 900)
    cand = Candidate(
        "chat-a", 100, "tool", 4200, "s4200", "bash", 900, 2, ((4242, "s4242"),), (member,)
    )
    remember(
        manager._memory_guard,
        [cand],
        time.monotonic() if at is None else at,
        tenants,
        None,
        {"chat-a": "it_a"},
    )
    return manager


class TestKernelOom:
    def test_a_named_kill_is_told_and_reported_once(self, caplog: Any) -> None:
        manager = _seen_manager({"chat-a": 100})
        caplog.set_level(logging.WARNING, logger="kiro_crew.session_memory_guard")
        kill = OomKill(4242, "kas-rs", 152000)
        asyncio.run(session_memory_guard_oom.note_kernel_oom(manager, [kill], 0))
        assert len(manager.told) == 1
        key, notice, summary = manager.told[0]
        assert key == "chat-a"
        assert "out-of-memory killer ended `kas-rs` (148.4 GB)" in notice
        assert summary == (
            "kernel OOM killer: killed kas-rs (148.4 GB) this worker started; the worker "
            "keeps running"
        )
        assert manager.told_items == ["it_a"]  # fenced to the item bound when seen
        assert any("session=chat-a" in r.getMessage() for r in caplog.records)
        # Told once: the same kill read again names nobody.
        asyncio.run(session_memory_guard_oom.note_kernel_oom(manager, [kill], 0))
        assert len(manager.told) == 1

    def test_a_kill_of_another_comm_on_the_same_pid_is_not_ours(self, caplog: Any) -> None:
        manager = _seen_manager({"chat-a": 100})
        caplog.set_level(logging.WARNING, logger="kiro_crew.session_memory_guard")
        asyncio.run(
            session_memory_guard_oom.note_kernel_oom(manager, [OomKill(4242, "java", 9000)], 0)
        )
        assert manager.told == []
        assert any("session=-" in r.getMessage() for r in caplog.records)

    def test_a_count_rise_alone_tells_no_chat(self, caplog: Any) -> None:
        manager = _seen_manager({"chat-a": 100})
        caplog.set_level(logging.WARNING, logger="kiro_crew.session_memory_guard")
        asyncio.run(session_memory_guard_oom.note_kernel_oom(manager, [], 2))
        assert manager.told == []
        assert any("killed 2 process(es)" in r.getMessage() for r in caplog.records)
        assert 4242 in manager._memory_guard.seen  # kept for a later named kill

    def test_an_expired_view_names_nobody(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = ManualClock()
        clock.install(monkeypatch, session_memory_guard_oom)
        manager = _seen_manager({"chat-a": 100}, at=clock.monotonic())
        clock.advance(SEEN_TTL_SECS)
        asyncio.run(
            session_memory_guard_oom.note_kernel_oom(manager, [OomKill(4242, "kas-rs", 900)], 0)
        )
        assert manager.told == []

    def test_a_chat_unbound_when_seen_gets_the_notice_and_no_report(self) -> None:
        manager = _seen_manager({"chat-a": 100})
        for item in manager._memory_guard.seen.values():
            object.__setattr__(item, "item", None)
        asyncio.run(
            session_memory_guard_oom.note_kernel_oom(manager, [OomKill(4242, "kas-rs", 900)], 0)
        )
        assert [summary for _k, _n, summary in manager.told] == [None]

    def test_a_pass_records_each_owners_bound_item(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        _runtime(host, 100)
        _pytest_tree(host, 100, 110, 100.0)  # under the floor: seen, not stopped
        manager = FakeManager({"chat-a": 100})
        manager.memory_guard_binding = lambda key: {"chat-a": "it_7"}.get(key)
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _status(), None, "critical"))
        assert {item.item for item in manager._memory_guard.seen.values()} == {"it_7"}

    def test_a_chat_first_seen_on_the_second_scan_keeps_its_item(
        self, host: _Host, stops: list[Candidate]
    ) -> None:
        _runtime(host, 100)
        _shell_tree(host, 100, 110, 600.0)
        host.grow[111] = 2048.0  # chat-a grows fastest and is stopped
        _runtime(host, 200)
        host.before_second_scan.append((210, b"/bin/bash\x00-c\x00make", 5.0, 200))
        host.before_second_scan.append((211, b"/usr/bin/node\x00b.js", 100.0, 210))
        manager = FakeManager({"chat-a": 100, "chat-b": 200})
        manager.memory_guard_binding = lambda key: {"chat-a": "it_a", "chat-b": "it_b"}[key]
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert [c.root_pid for c in stops] == [110]
        assert manager._memory_guard.seen[211].item == "it_b"

    def test_a_memory_cgroup_kill_names_the_limit_not_the_host(self) -> None:
        manager = _seen_manager({"chat-a": 100})
        kill = OomKill(4242, "kas-rs", 152000, memcg=True)
        asyncio.run(session_memory_guard_oom.note_kernel_oom(manager, [kill], 0))
        _key, notice, summary = manager.told[0]
        assert notice.startswith("Crew's agent memory limit was reached")
        assert summary is not None and "at a memory cgroup limit" in summary

    def test_the_owner_is_the_one_seen_even_after_it_left_the_runtime(self) -> None:
        manager = FakeManager({"chat-a": 100, "chat-b": 100})
        member = session_memory_guard.Member(4242, "s4242", ("kas-rs",), 900)
        cand = Candidate(
            "chat-a",
            100,
            "tool",
            4200,
            "s4200",
            "bash",
            900,
            2,
            ((4242, "s4242"),),
            (member,),
            "sess-b",
        )
        remember(
            manager._memory_guard,
            [cand],
            time.monotonic(),
            {100: ["chat-a", "chat-b"]},
            {"chat-a": "sess-a", "chat-b": "sess-b"},
        )
        del manager._sessions["chat-b"]  # chat-b reset before the kill was read
        asyncio.run(
            session_memory_guard_oom.note_kernel_oom(manager, [OomKill(4242, "kas-rs", 900)], 0)
        )
        assert [key for key, _n, _s in manager.told] == ["chat-b"]

    def test_a_shared_runtime_kill_tells_each_sharer_and_reports_nothing(self) -> None:
        manager = _seen_manager({"chat-a": 100, "chat-c": 100})
        asyncio.run(
            session_memory_guard_oom.note_kernel_oom(manager, [OomKill(4242, "kas-rs", 900)], 0)
        )
        assert sorted(key for key, _n, _s in manager.told) == ["chat-a", "chat-c"]
        assert all(summary is None for _k, _n, summary in manager.told)


def test_views_past_the_cap_are_dropped_and_said(
    monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    monkeypatch.setattr(session_memory_guard, "SEEN_MAX", 1)
    caplog.set_level(logging.WARNING, logger="kiro_crew.session_memory_guard")
    state = MemoryGuardState()
    members = tuple(session_memory_guard.Member(p, f"s{p}", ("x",), 1) for p in (7, 8))
    cand = Candidate("k", 1, "tool", 7, "s7", "x", 2, 2, ((7, "s7"), (8, "s8")), members)
    remember(state, [cand], 0.0)
    assert len(state.seen) == 1
    assert any("1 tree member view(s) dropped" in r.getMessage() for r in caplog.records)
