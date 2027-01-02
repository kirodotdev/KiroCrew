"""At a gateway start the bound/unbound file check never runs on the event loop,
and the same workers are scheduled as before."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import (
    chat_resume_all,
    transient_resume,
    work_dispatch_batch,
    worker_closes_fabric,
    worker_orphans,
)
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.handlers import work_batch_create_fabric, work_unrecorded_fabric

N = 6


@pytest.mark.parametrize("hop_fails", [False, True])
def test_start_checks_bound_off_the_loop_and_hands_each_path_its_own(
    monkeypatch, hop_fails: bool
) -> None:
    monkeypatch.setattr("kiro_crew.edition_locks.runtime_fabric_on", lambda: True)
    names = [(f"chat-{i}", f"key-{i}") for i in range(N)]
    slots = [(name, SimpleNamespace(key=name)) for name, _ in names]
    keys = dict(names)
    loop_thread: list[int] = []
    checked: list[tuple[str, int]] = []
    scheduled: list[str] = []
    unbound_seen: list[list[tuple[str, str]]] = []

    async def settled(state) -> None:
        return None

    async def no_orphans(state) -> int:
        return 0

    async def start_pass(state) -> int:
        return 0

    async def nothing_owed(state) -> None:
        return None

    async def resched(state, got) -> None:
        unbound_seen.append(list(got))

    class _Rec:
        def schedule(self, name, *_a) -> None:
            scheduled.append(name)

    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", settled)

    def collect(_state, **asked):
        # The gateway's own resume takes the newest turn only, as main's does.
        assert asked == {"crew_mode": False, "modes": None, "below_wakes": False}
        return slots

    monkeypatch.setattr(chat_resume_all, "collect_interrupted_idle", collect)
    monkeypatch.setattr(wr, "_session_key", lambda slot: keys[slot.key])
    monkeypatch.setattr(
        wr,
        "is_bound",
        lambda key: checked.append((key, threading.get_ident())) or int(key[-1]) % 2 == 0,
    )
    monkeypatch.setattr(wr, "open_item", lambda key: (key, "i", None))
    monkeypatch.setattr(wr, "recovery", lambda state: _Rec())
    monkeypatch.setattr(worker_orphans, "report_orphans", no_orphans)
    monkeypatch.setattr(work_dispatch_batch, "restart_unstarted", start_pass)
    for owed in (work_unrecorded_fabric, worker_closes_fabric, work_batch_create_fabric):
        monkeypatch.setattr(owed, "resume", nothing_owed)
    monkeypatch.setattr(transient_resume, "reschedule_after_start", resched)

    real_to_thread = asyncio.to_thread
    hops: list[int] = []

    async def to_thread(fn, *args, **kwargs):
        hops.append(1)
        if hop_fails and len(hops) == 1:  # the classification hop
            raise RuntimeError("no thread")
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(wr.asyncio, "to_thread", to_thread)

    async def run() -> None:
        loop_thread.append(threading.get_ident())
        state = SimpleNamespace(_slots=dict(slots))
        await wr.resume_after_start(state)
        for task in list(getattr(state, "_bg", []) or []):
            await task
        await asyncio.sleep(0)

    asyncio.run(run())
    if hop_fails:  # no stat on the loop: every chat reads unbound and keeps its resume
        assert checked == [] and scheduled == [] and unbound_seen == [names]
        return
    assert len(checked) == N  # once per worker, not once per path
    assert all(tid != loop_thread[0] for _, tid in checked)
    assert scheduled == ["chat-0", "chat-2", "chat-4"]
    assert unbound_seen == [[("chat-1", "key-1"), ("chat-3", "key-3"), ("chat-5", "key-5")]]


def test_transient_reschedule_does_no_binding_check(monkeypatch) -> None:
    def boom(key) -> bool:
        raise AssertionError("the binding check belongs to the caller, off the loop")

    monkeypatch.setattr(wr, "is_bound", boom)
    state = SimpleNamespace(_slots={"chat-9": SimpleNamespace(key="chat-9", messages=[])})

    async def no_window(slot) -> None:
        return None

    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", no_window)
    asyncio.run(transient_resume.reschedule_after_start(state, [("chat-9", "key-9")]))
