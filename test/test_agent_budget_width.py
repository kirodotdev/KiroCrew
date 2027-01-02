"""The agent budget's width comes from the machine (``agent_budget.limit``).

No fixed ceiling: 1000 agent turns and more hold slots at once on a host with the
memory for them, a host short of memory queues before anything has a session, and
the width never passes what the whole machine buys. Each case fakes the readings
at the seams the budget reads through (``platform_compat`` and the
``kiro_crew.subagent`` facade), so it runs the same on every host.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import agent_budget, limits_off, platform_compat, subagent
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.agent_budget import (
    MIN_SLOTS,
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.testing.wait import finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture(autouse=True)
def _a_linux_memory_reading(_floor_monkeypatch):
    """These pins size the agent budget by its free-memory reading, which a Mac never
    takes (``agent_budget`` module doc: there the width is the machine's), so they read as
    Linux does on every host; a pin of the Mac's own width sets ``IS_MACOS`` itself."""
    from kiro_crew import platform_compat

    _floor_monkeypatch.setattr(platform_compat, "IS_MACOS", False)


_WAIT = 5.0


def _host(monkeypatch, *, total_gb: float, available_gb: float, mac: bool = False) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", mac)
    monkeypatch.setattr(platform_compat, "IS_LINUX", not mac)
    monkeypatch.setattr(platform_compat, "host_total_mib", lambda: int(total_gb * 1024))
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda **_k: float(available_gb))
    monkeypatch.setattr(subagent, "_container_cgroup_reading", lambda **_k: (None, -1.0))


def _default_path(monkeypatch) -> None:
    """A shared engine: ``HOST_MEMORY`` lifted."""
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    assert limits_off.lifted(limits_off.HOST_MEMORY)


def test_the_machine_buys_its_memory_less_the_reserve_at_one_session_each():
    machine_slots = agent_budget.machine_slots
    assert machine_slots(256 * 1024) == 2032
    assert machine_slots(16 * 1024) == 112
    assert machine_slots(0) == 0
    assert machine_slots(1024) == 0


@pytest.mark.asyncio
async def test_a_256_gb_linux_host_holds_1000_turns_at_once_by_default(monkeypatch):
    """1000 workers each in one long tool call stopped at
    ``in use 256 of 256, 755 waiting``. The line now holds all of them, and a
    person's turn started then is admitted on a slot of its own."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=256, available_gb=250)
    budget = AgentBudget()
    for n in range(1000):
        await finished(
            budget.acquire(f"worker-{n}", priority=PRIORITY_BACKGROUND),
            'budget.acquire(f"worker-{n}", priority=PRIORITY_BACKGROUND)',
        )
    assert budget.in_use == 1000 and budget.state()["waiting"] == 0
    await finished(
        budget.acquire("person", priority=PRIORITY_PERSON),
        'budget.acquire("person", priority=PRIORITY_PERSON)',
    )
    assert budget.holds("person") and budget.overdrawn == 0


def test_the_memory_read_path_has_no_fixed_ceiling_either(monkeypatch):
    """Where chats do not share (``HOST_MEMORY`` in force) memory is read as before,
    but the 256 clamp is gone: the machine is the ceiling."""
    monkeypatch.setattr(limits_off, "_shares", lambda: False)
    _host(monkeypatch, total_gb=256, available_gb=250)
    assert AgentBudget().limit() == (250 * 1024 - 2048) // 128 == 1984


def test_with_no_machine_reading_the_free_memory_alone_sizes_it():
    assert AgentBudget(read_free=lambda: 10_000, read_machine=lambda: 0).limit() == 10_000


@pytest.mark.asyncio
async def test_a_host_short_of_memory_queues_before_a_session_and_refuses_nothing(monkeypatch):
    """16 GB with 4 GB available buys 16 slots: the 17th agent turn waits in line,
    holding nothing, and goes in when one ends."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=16, available_gb=4)
    budget = AgentBudget()
    assert budget.limit() == 16
    for n in range(16):
        await finished(budget.acquire(f"turn-{n}"), 'budget.acquire(f"turn-{n}")')
    late = asyncio.create_task(budget.acquire("turn-16"))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not late.done() and budget.state()["waiting"] == 1
    budget.release("turn-0")
    await finished(late, "late")
    assert budget.holds("turn-16")


def test_a_held_slot_read_again_as_free_never_passes_the_machine(monkeypatch):
    """A turn admitted whose session has not yet taken its memory is still read as
    free: held plus free would double it. The machine caps it."""
    # This reader sees every grant resident at once, so nothing is warm-charged.
    monkeypatch.setattr("kiro_crew.agent_budget.WARM_SECS", 0.0)
    free = [2000]
    budget = AgentBudget(read_free=lambda: free[0], read_machine=lambda: 2032, floor=0)
    for n in range(2000):
        budget.take_now(f"turn-{n}")
    budget._limit = None  # force a re-read
    assert budget.limit() == 2032


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["workflow", "sub_agents"])
async def test_a_16_gb_laptop_runs_a_64_wide_workflow_or_64_sub_agents_unqueued(monkeypatch, shape):
    """Normal use is not narrowed: 12 GB available buys 80 slots, past a person's
    turn plus a 64-wide workflow, or plus 64 sub-agents (32 run at once by the
    sub-agent cap; all 64 asked here)."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=16, available_gb=12)
    budget = AgentBudget()
    assert budget.limit() == 80
    await finished(
        budget.acquire("chat", priority=PRIORITY_PERSON),
        'budget.acquire("chat", priority=PRIORITY_PERSON)',
    )
    parent = "chat"
    if shape == "workflow":
        parent = agent_budget.workflow_run_key("r1")
        budget.note_parent(parent, "chat")
        await finished(budget.acquire(parent), "budget.acquire(parent)")
    for n in range(64):
        budget.note_parent(f"{shape}-{n}", parent)
        await finished(budget.acquire(f"{shape}-{n}"), 'budget.acquire(f"{shape}-{n}")')
    assert budget.state()["waiting"] == 0 and budget.overdrawn == 0


@pytest.mark.parametrize("total_gb, width", [(8, 48), (16, 112), (64, 496)])
def test_a_mac_by_default_is_as_wide_as_the_machine_whatever_it_reads(monkeypatch, total_gb, width):
    """A Mac's available reading (0.3 GB on a busy one) sizes nothing by default."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=total_gb, available_gb=0.3, mac=True)
    assert AgentBudget().limit() == width


def test_a_mac_with_the_guards_on_is_as_wide_as_the_machine_too(monkeypatch):
    """The guards on (as on a Claude or Codex gateway) leave a Mac's width the
    machine's: the reading held a Mac with memory to spare at four slots."""
    monkeypatch.setattr(limits_off, "_shares", lambda: False)
    _host(monkeypatch, total_gb=16, available_gb=0.3, mac=True)
    assert AgentBudget().limit() == 112
    _host(monkeypatch, total_gb=16, available_gb=60, mac=True)
    assert AgentBudget().limit() == 112


# A reading that could not be taken is not a low one. On the default path the base
# answered 256 without reading anything; an unread host must not fall to the floor.


@pytest.mark.parametrize("mac", [False, True])
def test_an_unread_host_with_a_readable_machine_is_as_wide_as_the_machine(monkeypatch, mac):
    """No probe on this platform, or a failed read: ``_available_memory_gb`` -1.0."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=256, available_gb=-1.0, mac=mac)
    assert AgentBudget().limit() == 2032


def test_a_reader_that_raises_took_no_reading(monkeypatch):
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=16, available_gb=12)

    def broken(**_k):
        raise OSError("no /proc")

    monkeypatch.setattr(subagent, "_available_memory_gb", broken)
    assert AgentBudget().limit() == 112


@pytest.mark.asyncio
@pytest.mark.parametrize("mac", [False, True])
async def test_with_neither_reading_taken_there_is_no_width_limit(monkeypatch, mac):
    """The pinned floor (``MIN_SLOTS``) of this case changed: with no reading the base
    ran 256, and no number is known, so nothing sizes the line."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=0, available_gb=-1.0 if not mac else 0.3, mac=mac)
    budget = AgentBudget()
    assert budget.limit() == limits_off.UNLIMITED
    for n in range(1000):
        await finished(budget.acquire(f"turn-{n}"), 'budget.acquire(f"turn-{n}")')
    assert budget.in_use == 1000 and budget.state()["waiting"] == 0


def test_a_cgroup_level_with_unreadable_usage_is_left_out_on_the_default_path(monkeypatch):
    """Linux: a finite cgroup limit whose usage cannot be read counts as zero
    headroom unless ``measured_only`` (``host_memory._container_cgroup_reading``);
    the default path asks for what was measured, the host's 60 GB here."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=64, available_gb=0.0)
    monkeypatch.setattr(
        subagent,
        "_available_memory_gb",
        lambda *, measured_only=False: 60.0 if measured_only else 0.0,
    )
    assert AgentBudget().limit() == (60 * 1024 - 2048) // 128 == 464


@pytest.mark.asyncio
async def test_a_measured_reading_of_nothing_free_still_queues(monkeypatch):
    """0.0 measured (a full cgroup) is a reading, not a missing one."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=256, available_gb=0.0)
    budget = AgentBudget()
    assert budget.limit() == MIN_SLOTS
    for n in range(MIN_SLOTS):
        await finished(budget.acquire(f"turn-{n}"), 'budget.acquire(f"turn-{n}")')
    late = asyncio.create_task(budget.acquire("late"))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not late.done()
    budget.release("turn-0")
    await finished(late, "late")


@pytest.mark.parametrize(
    "reader",
    [
        lambda **_k: -1.0,  # no probe, failed read
        lambda *, measured_only=False: 60.0 if measured_only else 0.0,  # cgroup unread
        None,  # raises
    ],
)
def test_with_the_guards_on_an_unread_host_holds_the_floor_as_before(monkeypatch, reader):
    monkeypatch.setattr(limits_off, "_shares", lambda: False)
    _host(monkeypatch, total_gb=256, available_gb=250)
    if reader is None:

        def reader(**_k):
            raise OSError("no /proc")

    monkeypatch.setattr(subagent, "_available_memory_gb", reader)
    assert AgentBudget().limit() == MIN_SLOTS


def test_a_container_limit_below_the_host_is_the_machine(monkeypatch):
    _host(monkeypatch, total_gb=256, available_gb=250)
    monkeypatch.setattr(subagent, "_container_cgroup_reading", lambda **_k: (16 * 1024**3, 14.0))
    assert AgentBudget().limit() == 112


def test_a_cap_on_the_gateway_alone_is_not_the_machine(monkeypatch):
    """A 3 GiB service limit on a gateway whose agents run in a slice outside it."""
    _host(monkeypatch, total_gb=256, available_gb=250)

    def reading(*, scope="own", **_k):
        return (3 * 1024**3, 1.0) if scope != subagent.CGROUP_SCOPE_AGENTS else (None, -1.0)

    monkeypatch.setattr(subagent, "_container_cgroup_reading", reading)
    assert AgentBudget().limit() == 1984


@pytest.mark.asyncio
async def test_order_holds_at_the_machine_width_person_then_child_then_background(monkeypatch):
    """The width changes; the line does not. Full at the machine's 2032, a person is
    overdrawn at once, a child goes before background work that queued first."""
    _default_path(monkeypatch)
    _host(monkeypatch, total_gb=256, available_gb=250)
    budget = AgentBudget()
    for n in range(2032):
        budget.take_now(f"worker-{n}")
    background = asyncio.create_task(budget.acquire("bg", priority=PRIORITY_BACKGROUND))
    child = asyncio.create_task(budget.acquire("child", priority=PRIORITY_CHILD))
    for _ in range(5):
        await asyncio.sleep(0)
    await finished(
        budget.acquire("person", priority=PRIORITY_PERSON),
        'budget.acquire("person", priority=PRIORITY_PERSON)',
    )
    assert budget.holds("person") and budget.overdrawn == 1
    budget.release("worker-0")
    await finished(child, "child")
    assert not background.done()
    budget.release("worker-1")
    await finished(background, "background")


@pytest.mark.asyncio
async def test_the_slots_in_use_count_matches_the_holders_through_lends_and_orphans():
    """``in_use`` is a count the line keeps, equal to the holders' slots."""
    budget = AgentBudget(read_free=lambda: 3, read_machine=lambda: 0, floor=0)

    def summed() -> int:
        return sum(h.slots for h in budget._held.values() if not h.overdraft)

    await budget.acquire("chat", priority=PRIORITY_PERSON)
    budget.note_parent("sub-1", "chat")
    budget.note_parent("sub-2", "chat")
    await budget.acquire("sub-1")  # borrows chat's slot
    await budget.acquire("sub-2")  # a slot of its own
    await budget.acquire("other")
    over = asyncio.create_task(budget.acquire("person-2", priority=PRIORITY_PERSON))
    await finished(over, "over")  # overdrawn past the full budget
    assert budget.overdrawn == 1 and budget.in_use == summed() == 3
    budget.release("chat")  # sub-1 outlives its lender and takes the slot as its own
    assert budget.in_use == summed() == 3
    for key in ("sub-1", "sub-2", "other", "person-2"):
        budget.release(key)
    assert budget.in_use == summed() == 0
