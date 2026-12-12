"""The session-create window slows a create loop and never refuses it.

A create past ``dashboard.session_create_rate`` waits, in arrival order, until the
window has room. A create that opens the worker of an open, unbound item on the
caller's own work ledger is not counted at all. ``0`` turns the window off.
"""

from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew import limits_off, session_ledger
from kiro_crew import work_ledger as wl
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.dashboard import create_rate_limit as rl
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.session_control_parts import caller_access

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _FakeTime:
    """A clock that moves only when a waiter sleeps, so a wait costs no real time."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept = 0.0

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.delenv(limits_off.ENV, raising=False)
    _invalidate_config_cache()
    yield
    _invalidate_config_cache()


def _set_rate(tmp_path: Path, value: object) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(
        json.dumps({"dashboard": {"session_create_rate": value}}), encoding="utf-8"
    )
    _invalidate_config_cache()


def _lead(state, monkeypatch):
    caller = _slot(state, "chat-lead")
    caller.agent = "researcher"
    _agent_resolves(monkeypatch, "default")
    return caller


def test_a_hundred_creates_by_one_caller_wait_and_none_is_refused():
    fake = _FakeTime()

    async def loop() -> list[bool]:
        return [
            await rl.wait_for_create(
                rl.SESSION_CREATE, "chat-lead", clock=fake.clock, sleep=fake.sleep
            )
            for _ in range(100)
        ]

    assert asyncio.run(loop()) == [True] * 100
    # Slowed to the window's rate: 80 creates past the first window of 20.
    assert fake.slept >= rl.WINDOW_SECS * (100 // rl.MAX_SESSION_CREATES_PER_WINDOW - 1)


def test_concurrent_waiters_are_admitted_in_arrival_order():
    fake = _FakeTime()
    order: list[int] = []

    async def one(index: int) -> None:
        await rl.wait_for_create(rl.SESSION_CREATE, "chat-lead", clock=fake.clock, sleep=fake.sleep)
        order.append(index)

    async def run() -> None:
        await asyncio.gather(*(one(i) for i in range(30)))

    asyncio.run(run())
    assert order == list(range(30))


def test_a_woken_waiter_keeps_the_fifo_a_newcomer_queues_on():
    """release() frees the lock before the waiter it woke takes it; the caller's
    entry must outlive that gap, or a newcomer gets a fresh lock and runs beside
    the woken waiter instead of behind it."""
    from kiro_crew.testing.wait import async_wait_until, finished

    fake = _FakeTime()
    gates: list[asyncio.Event] = []

    async def sleep(seconds: float) -> None:
        gate = asyncio.Event()
        gates.append(gate)
        await gate.wait()
        fake.now += seconds

    async def one(order: list[str], name: str) -> None:
        await rl.wait_for_create(rl.SESSION_CREATE, "chat-lead", clock=fake.clock, sleep=sleep)
        order.append(name)

    async def settle() -> None:
        for _ in range(10):
            await asyncio.sleep(0)

    def fill(count: int) -> None:
        for _ in range(count):
            assert rl.allow_create(rl.SESSION_CREATE, "chat-lead", now=fake.now)

    async def run() -> list[str]:
        key = (id(asyncio.get_running_loop()), rl.SESSION_CREATE, "chat-lead")
        budget = rl.session_create_budget()
        fill(budget)
        order: list[str] = []
        first = asyncio.create_task(one(order, "a"))
        await async_wait_until(lambda: len(gates) == 1)
        second = asyncio.create_task(one(order, "b"))
        await settle()  # b queues on the caller's FIFO behind a
        # The window frees for one create only: a takes it, b wakes and waits again.
        fake.now += rl.WINDOW_SECS + 1
        fill(budget - 1)
        gates[0].set()
        await finished(first, "first")
        await async_wait_until(lambda: len(gates) == 2)
        third = asyncio.create_task(one(order, "c"))
        await settle()
        assert len(gates) == 2  # c queues behind b, not beside it
        fake.now += rl.WINDOW_SECS + 1
        gates[1].set()
        await finished(asyncio.gather(second, third), "second and third")
        assert key not in rl._waiters  # dropped at zero
        return order

    assert asyncio.run(run()) == ["a", "b", "c"]


def test_the_rate_is_a_setting_and_zero_turns_the_window_off(tmp_path):
    assert rl.session_create_budget() == rl.MAX_SESSION_CREATES_PER_WINDOW
    _set_rate(tmp_path, 5)
    assert rl.session_create_budget() == 5
    assert all(rl.allow_create(rl.SESSION_CREATE, "c") for _ in range(5))
    assert not rl.allow_create(rl.SESSION_CREATE, "c")
    _set_rate(tmp_path, 0)
    assert all(rl.allow_create(rl.SESSION_CREATE, "c") for _ in range(500))
    _set_rate(tmp_path, "lots")
    assert rl.session_create_budget() == rl.MAX_SESSION_CREATES_PER_WINDOW


def test_a_create_loop_through_the_verb_is_slowed_but_never_refused(tmp_path, monkeypatch):
    fake = _FakeTime()
    monkeypatch.setattr(
        rl,
        "wait_for_create",
        functools.partial(rl.wait_for_create, clock=fake.clock, sleep=fake.sleep),
    )
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)

    async def loop() -> list[dict]:
        return [await sc.create_session(state, caller_session_key=_key(lead)) for _ in range(30)]

    results = asyncio.run(loop())
    assert all(r.get("target") for r in results)
    assert fake.slept > 0


def test_a_thousand_ledger_workers_are_not_counted_against_the_window(tmp_path, monkeypatch):
    """The conductor's dispatches for its own open items never wait and none is refused."""
    monkeypatch.delenv(limits_off.MEMORY_GUARDS_ENV, raising=False)

    async def never(*_a, **_k):
        raise AssertionError("a ledger dispatch waited on the create window")

    monkeypatch.setattr(rl, "wait_for_create", never)
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    conductor = session_ledger.ledger_key(lead.key)
    wl.ensure_conductor(conductor, goal="drive the fleet")
    items = [
        wl.apply_conductor_action(
            conductor, "create", title=f"w{i}", acceptance={"kind": "human_approval"}
        )["item"].item_id
        for i in range(1000)
    ]

    async def dispatch() -> list[dict]:
        return [
            await sc.create_session(state, caller_session_key=_key(lead), ledger_item_id=item)
            for item in items
        ]

    assert all(r.get("target") for r in asyncio.run(dispatch()))


def test_an_item_exempts_one_create_only(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    conductor = session_ledger.ledger_key(lead.key)
    wl.ensure_conductor(conductor, goal="g")
    item = wl.apply_conductor_action(
        conductor, "create", title="w", acceptance={"kind": "human_approval"}
    )["item"].item_id

    async def run() -> tuple[bool, bool, bool]:
        return (
            await caller_access._ledger_dispatch_exempt(lead.key, item),
            await caller_access._ledger_dispatch_exempt(lead.key, item),
            await caller_access._ledger_dispatch_exempt(lead.key, "it_not_mine"),
        )

    assert asyncio.run(run()) == (True, False, False)


def test_a_refused_create_leaves_its_item_exempt_for_the_retry(tmp_path, monkeypatch):
    """A create a gate after the rate window refused (a cap, a paused crew) took the
    item's exemption with it, so the retry waited in the 20-per-5-minutes window."""
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import work_dispatch_batch as batch
    from kiro_crew.dashboard.session_control_parts import session_create

    monkeypatch.delenv(limits_off.MEMORY_GUARDS_ENV, raising=False)
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    conductor = session_ledger.ledger_key(lead.key)
    wl.ensure_conductor(conductor, goal="g")
    item = wl.apply_conductor_action(
        conductor, "create", title="w", acceptance={"kind": "human_approval"}
    )["item"].item_id
    refusals = [sc.SessionControlError("held", code="crew_paused", status=409)]
    real_gate = session_create._refuse_if_crew_paused

    def gate(*args, **kwargs):
        if refusals:
            raise refusals.pop()
        return real_gate(*args, **kwargs)

    monkeypatch.setattr(sc, "_refuse_if_crew_paused", gate)
    monkeypatch.setattr(batch, "_wait_for_a_seat", AsyncMock())
    (wl.conductor_dir(conductor) / batch.BATCH_DIR).mkdir(parents=True, exist_ok=True)

    async def never(*_a, **_k):
        raise AssertionError("the retry waited on the create window")

    monkeypatch.setattr(rl, "wait_for_create", never)
    write, bind = AsyncMock(), AsyncMock(return_value="")

    async def start() -> None:
        await batch._start_one(
            state,
            _key(lead),
            {},
            item,
            {"title": "w"},
            fence=None,
            write=write,
            bind=bind,
            sc=sc,
            record_setup_failure=AsyncMock(),
        )

    asyncio.run(start())
    assert write.await_count == 1 and "crew_paused" in write.await_args.args[1]["decision"]
    assert bind.await_count == 0
    asyncio.run(start())
    assert bind.await_count == 1
