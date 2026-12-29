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

from kiro_crew import fabric_session_create as session_create_fabric
from kiro_crew import session_ledger
from kiro_crew import work_ledger as wl
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.dashboard import create_rate_limit as rl
from kiro_crew.dashboard import create_rate_limit_fabric as rlf
from kiro_crew.dashboard import session_control as sc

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
        budget = rlf.session_create_budget()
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
        assert key not in rlf._waiters  # dropped at zero
        return order

    assert asyncio.run(run()) == ["a", "b", "c"]


def test_the_rate_is_a_setting_and_zero_turns_the_window_off(tmp_path):
    assert rlf.session_create_budget() == rl.MAX_SESSION_CREATES_PER_WINDOW
    _set_rate(tmp_path, 5)
    assert rlf.session_create_budget() == 5
    assert all(rl.allow_create(rl.SESSION_CREATE, "c") for _ in range(5))
    assert not rl.allow_create(rl.SESSION_CREATE, "c")
    _set_rate(tmp_path, 0)
    assert all(rl.allow_create(rl.SESSION_CREATE, "c") for _ in range(500))
    _set_rate(tmp_path, "lots")
    assert rlf.session_create_budget() == rl.MAX_SESSION_CREATES_PER_WINDOW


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
            await session_create_fabric._ledger_dispatch_exempt(lead.key, item),
            await session_create_fabric._ledger_dispatch_exempt(lead.key, item),
            await session_create_fabric._ledger_dispatch_exempt(lead.key, "it_not_mine"),
        )

    assert asyncio.run(run()) == (True, False, False)


def test_a_refused_create_leaves_its_item_exempt_for_the_retry(tmp_path, monkeypatch):
    """A create a gate after the rate window refused (a cap, a paused crew) took the
    item's exemption with it, so the retry waited in the 20-per-5-minutes window."""
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import work_dispatch_batch as batch
    from kiro_crew.dashboard.session_control_parts import session_create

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


def _counting_window(monkeypatch) -> list[str]:
    counted: list[str] = []

    async def wait(_kind, key):
        counted.append(key)
        return True

    monkeypatch.setattr(rl, "wait_for_create", wait)
    return counted


def _open_item(state, monkeypatch):
    lead = _lead(state, monkeypatch)
    conductor = session_ledger.ledger_key(lead.key)
    wl.ensure_conductor(conductor, goal="g")
    item = wl.apply_conductor_action(
        conductor, "create", title="w", acceptance={"kind": "human_approval"}
    )["item"].item_id
    return lead, item


async def _create(state, lead, item, *, refused: bool) -> bool:
    """Spend the window as ``create_session`` does, then give back as its refusal does."""
    spent = await session_create_fabric.spend_create_rate(state, lead.key, item, False)
    if refused:
        await asyncio.sleep(0)  # a racing create runs its own spend first
        session_create_fabric.release_ledger_exempt(state, lead.key, item)
    return spent


def test_a_refused_create_that_took_the_exemption_gives_it_back(tmp_path, monkeypatch):
    counted = _counting_window(monkeypatch)
    state = _make_state(tmp_path)
    lead, item = _open_item(state, monkeypatch)

    async def run() -> None:
        await _create(state, lead, item, refused=True)
        await _create(state, lead, item, refused=False)

    asyncio.run(run())
    assert counted == []


def test_a_counted_refused_create_does_not_re_arm_a_used_exemption(tmp_path, monkeypatch):
    """The item's one exemption went to a create that succeeded; a later create was
    counted and refused, and gives back nothing, so the next one is counted too."""
    counted = _counting_window(monkeypatch)
    state = _make_state(tmp_path)
    lead, item = _open_item(state, monkeypatch)

    async def run() -> None:
        await _create(state, lead, item, refused=False)
        await _create(state, lead, item, refused=True)
        await _create(state, lead, item, refused=False)

    asyncio.run(run())
    assert counted == [lead.key, lead.key]


def test_two_creates_racing_on_one_item_exempt_one(tmp_path, monkeypatch):
    """Both spend before either settles: one is exempt, whichever wins; a later counted
    and refused create gives back nothing, so the item exempts nothing more."""
    counted = _counting_window(monkeypatch)
    state = _make_state(tmp_path)
    lead, item = _open_item(state, monkeypatch)

    async def run() -> list[bool]:
        raced = await asyncio.gather(
            _create(state, lead, item, refused=False), _create(state, lead, item, refused=False)
        )
        await _create(state, lead, item, refused=True)
        await _create(state, lead, item, refused=False)
        return raced

    assert asyncio.run(run()) == [True, True]
    assert counted == [lead.key, lead.key, lead.key]


def test_a_refused_create_of_another_item_leaves_this_items_exemption_used(tmp_path, monkeypatch):
    """Item J's exemption went to a create that succeeded; item K's create, in the same
    context, was refused before it spent the window and gives back only K's own, so a
    further create of J is counted."""
    counted = _counting_window(monkeypatch)
    state = _make_state(tmp_path)
    lead, item_j = _open_item(state, monkeypatch)
    item_k = wl.apply_conductor_action(
        session_ledger.ledger_key(lead.key),
        "create",
        title="k",
        acceptance={"kind": "human_approval"},
    )["item"].item_id

    async def run() -> None:
        await _create(state, lead, item_j, refused=False)
        session_create_fabric.release_ledger_exempt(state, lead.key, item_k)
        await _create(state, lead, item_j, refused=False)

    asyncio.run(run())
    assert counted == [lead.key]


def test_a_create_refused_before_mains_spend_point_gives_its_window_back(tmp_path, monkeypatch):
    """A create the request's own checks refuse (a bad ``mcp_servers``) used no place
    in the window: main spends it only after those checks, at the rate guard. The
    route and a batch start give it back on the refusal (``release_ledger_exempt``)."""
    _set_rate(tmp_path, 1)
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)

    async def run() -> dict:
        with pytest.raises(sc.SessionControlError):
            await sc.create_session(state, caller_session_key=_key(lead), mcp_servers="bad")
        session_create_fabric.release_ledger_exempt(state, _key(lead), "")
        assert rl.has_create_budget(rl.SESSION_CREATE, lead.key)
        created = await sc.create_session(state, caller_session_key=_key(lead))
        # Past main's spend point the place stays spent, as on main.
        session_create_fabric.release_ledger_exempt(state, _key(lead), "")
        assert not rl.has_create_budget(rl.SESSION_CREATE, lead.key)
        return created

    assert asyncio.run(run()).get("target")


def _bucket(key: str) -> int:
    return len(rl._buckets.get((rl.SESSION_CREATE, key), ()))


def _refused_then_released(state, caller) -> None:
    """A create with a bad ``mcp_servers``, refused, then the route's release."""

    async def run() -> None:
        with pytest.raises(sc.SessionControlError):
            await sc.create_session(state, caller_session_key=_key(caller), mcp_servers="bad")
        session_create_fabric.release_ledger_exempt(state, _key(caller), "")

    asyncio.run(run())


def test_with_the_window_off_a_refused_create_gives_back_no_earlier_place(tmp_path, monkeypatch):
    """The window off appends no place, so there is none of this call's to give back;
    the places of the two creates that made sessions stay spent."""
    _set_rate(tmp_path, 2)
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    for _ in range(2):
        assert asyncio.run(sc.create_session(state, caller_session_key=_key(lead)))["target"]
    _set_rate(tmp_path, 0)
    for _ in range(2):
        _refused_then_released(state, lead)
    _set_rate(tmp_path, 2)
    assert _bucket(lead.key) == 2
    assert not rl.has_create_budget(rl.SESSION_CREATE, lead.key)


def test_a_rate_changed_between_the_spend_and_the_release_gives_back_only_its_own(
    tmp_path, monkeypatch
):
    _set_rate(tmp_path, 3)
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    assert asyncio.run(sc.create_session(state, caller_session_key=_key(lead)))["target"]

    async def run() -> None:
        with pytest.raises(sc.SessionControlError):
            await sc.create_session(state, caller_session_key=_key(lead), mcp_servers="bad")
        _set_rate(tmp_path, 0)
        session_create_fabric.release_ledger_exempt(state, _key(lead), "")

    asyncio.run(run())
    assert _bucket(lead.key) == 1


def test_two_callers_in_one_window_give_back_only_their_own_place(tmp_path, monkeypatch):
    _set_rate(tmp_path, 2)
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    other = _slot(state, "chat-other")
    other.agent = "researcher"
    assert asyncio.run(sc.create_session(state, caller_session_key=_key(other)))["target"]
    _refused_then_released(state, lead)
    assert (_bucket(lead.key), _bucket(other.key)) == (0, 1)


def test_a_waiter_takes_a_place_given_back_without_sleeping_out_the_window():
    """A create queued behind a full window takes a place a refused create gives back
    within one re-check, never the whole window: the fake sleep frees one place on the
    first nap, as ``release_ledger_exempt`` does."""
    fake = _FakeTime()
    naps: list[float] = []

    async def sleep(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 1:
            with rl._lock:
                rl._buckets[(rl.SESSION_CREATE, "chat-lead")].pop()
        await fake.sleep(seconds)

    async def run() -> bool:
        for _ in range(rlf.session_create_budget()):
            assert rl.allow_create(rl.SESSION_CREATE, "chat-lead", now=fake.now)
        return await rl.wait_for_create(
            rl.SESSION_CREATE, "chat-lead", clock=fake.clock, sleep=sleep
        )

    assert asyncio.run(run())
    assert len(naps) == 1 and naps[0] <= rlf._RECHECK_SECS < rl.WINDOW_SECS, naps


def test_a_refused_create_whose_caller_closed_still_gives_its_place_back(tmp_path, monkeypatch):
    """The place goes back under the key it was taken under: once the caller's tab is
    closed its session key resolves to no slot, and the place must come back all the same."""
    _set_rate(tmp_path, 1)
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    caller = _key(lead)

    async def run() -> None:
        with pytest.raises(sc.SessionControlError):
            await sc.create_session(state, caller_session_key=caller, mcp_servers="bad")
        assert _bucket(lead.key) == 1
        del state._slots[lead.key]
        session_create_fabric.release_ledger_exempt(state, caller, "")

    asyncio.run(run())
    assert _bucket(lead.key) == 0


@pytest.mark.parametrize("ahead", [0.0, 250.0], ids=["room too late", "room in time"])
def test_a_tool_calls_create_never_waits_past_the_call(ahead):
    """A session opened after its ``session_create`` call ended has nobody who knows it:
    room the call cannot live to see is refused at once, nearer room is waited for."""
    fake = _FakeTime()

    async def run() -> bool:
        for _ in range(rlf.session_create_budget()):
            assert rl.allow_create(rl.SESSION_CREATE, "chat-lead", now=fake.now)
        fake.now += ahead
        session_create_fabric.wait_as_a_tool_call()
        return await rl.wait_for_create(
            rl.SESSION_CREATE, "chat-lead", clock=fake.clock, sleep=fake.sleep
        )

    assert asyncio.run(run()) is bool(ahead)
    assert fake.slept <= rlf.TOOL_CALL_WAIT_SECS and bool(fake.slept) is bool(ahead)


@pytest.mark.parametrize("age", [0.0, 250.0], ids=["room too late", "room in time"])
def test_a_dry_run_answers_as_the_create_it_previews_would(tmp_path, monkeypatch, age):
    """The folder walk writes folders once the preview passed, so a preview that a create
    is then refused after would leave them empty. Asking takes no place."""
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    now = rlf.time.monotonic()
    for _ in range(rlf.session_create_budget()):
        assert rl.allow_create(rl.SESSION_CREATE, lead.key, now=now - age)
    before = _bucket(lead.key)

    async def preview() -> dict:
        session_create_fabric.wait_as_a_tool_call()
        return await sc.create_session(state, caller_session_key=_key(lead), dry_run=True)

    if age:
        assert asyncio.run(preview()) == {"dry_run": True}
    else:
        with pytest.raises(sc.SessionControlError) as refused:
            asyncio.run(preview())
        assert refused.value.code == "create_rate_limited"
    assert _bucket(lead.key) == before


def test_the_wait_fits_the_post_and_the_post_fits_the_tool_call():
    from kiro_crew.dashboard_tools_fabric import CREATE_TIMEOUT_SECS
    from kiro_crew.validation_parts.input_bounds import KIRO_CLI_MCP_TIMEOUT_MS

    assert rlf.TOOL_CALL_WAIT_SECS < CREATE_TIMEOUT_SECS < KIRO_CLI_MCP_TIMEOUT_MS / 1000


def test_a_tool_calls_create_is_not_queued_behind_a_workflows_longer_wait():
    """One caller's FIFO: a workflow's open waits the window out on it, and the tool
    call behind it must neither wait with it nor take a place after its caller left."""
    from kiro_crew.testing.wait import async_wait_until, finished

    fake, parked = _FakeTime(), []

    async def sleep(_seconds: float) -> None:
        gate = asyncio.Event()
        parked.append(gate)
        await gate.wait()
        fake.now += rl.WINDOW_SECS + 1

    def wait(sleeper) -> asyncio.Future[bool]:
        return asyncio.ensure_future(
            rl.wait_for_create(rl.SESSION_CREATE, "chat-lead", clock=fake.clock, sleep=sleeper)
        )

    async def run() -> tuple[bool, bool]:
        for _ in range(rlf.session_create_budget()):
            assert rl.allow_create(rl.SESSION_CREATE, "chat-lead", now=fake.now)
        workflow = wait(sleep)
        await async_wait_until(lambda: bool(parked))
        session_create_fabric.wait_as_a_tool_call()
        tool = await finished(wait(sleep), "the tool call's create")
        parked[0].set()
        return tool, await finished(workflow, "the workflow's create")

    assert asyncio.run(run()) == (False, True)


def test_a_tool_calls_create_past_its_deadline_takes_no_place(monkeypatch):
    """Room opened, but only after the wait this call may make: nothing is spent."""
    fake = _FakeTime()

    async def late(seconds: float) -> None:
        fake.now += rlf.TOOL_CALL_WAIT_SECS + rl.WINDOW_SECS

    async def run() -> bool:
        for _ in range(rlf.session_create_budget()):
            assert rl.allow_create(rl.SESSION_CREATE, "chat-lead", now=fake.now)
        fake.now += rl.WINDOW_SECS - 30
        session_create_fabric.wait_as_a_tool_call()
        return await rl.wait_for_create(
            rl.SESSION_CREATE, "chat-lead", clock=fake.clock, sleep=late
        )

    assert asyncio.run(run()) is False


def test_only_the_session_window_can_be_turned_off(monkeypatch):
    """Zero is the owner's setting for session creates; any other verb's zero admits none."""
    monkeypatch.setitem(rl._BUDGETS, rl.WEBHOOK_SEND, 0)
    assert not rl.allow_create(rl.WEBHOOK_SEND, "token")
