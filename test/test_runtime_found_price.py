"""Engine foundings and session claims draw on one room, and a reading never hands it out twice.

On an 8 GB host one shared engine ended and its ~20 sessions restarted at once: each
took one 128 MB budget slot from a reading that allowed 21, and the lease table founded
10 engines of 347-578 MiB in 25 s (4.7-5.3 GB) against 2,813 MiB free above the
reserve. MemAvailable fell to 81 MiB and the host was lost. The budget priced the
sessions, not the engines they founded, and each re-read rebuilt its width as in use
plus free, so memory granted but not yet resident counted as free again.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import math
import re
from types import SimpleNamespace

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import agent_budget, cpu_lane
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")


#: The 8 GB row's reading at 04:44:08Z: MemAvailable 4,861 MiB less the 2,048 reserve is
#: 2,813 MB, which the budget keeps as 21 whole 128 MB slots (2,688 MB).
EIGHT_GB_FREE_SLOTS = 21
#: The lowest free reading a 32 GB host's 1,000-worker row logged (cand-t8: 78 slots).
THIRTY_TWO_GB_FREE_SLOTS = 78
#: Event-loop passes a burst of immediate spawns needs to settle; a yield count, not time.
_SETTLE_PASSES = 200
_MB = agent_budget.SESSION_COST_MB


class _Runtime:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive


class _Budget:
    """A real ``AgentBudget`` on an injected clock and free reading."""

    def __init__(self, monkeypatch) -> None:
        self.now = 1000.0
        self.slots = EIGHT_GB_FREE_SLOTS
        self.budget = agent_budget.AgentBudget(
            read_free=lambda: self.slots,
            read_machine=lambda: 10_000,
            memory_lifted=lambda: False,
        )
        monkeypatch.setattr(agent_budget, "time", SimpleNamespace(monotonic=lambda: self.now))
        monkeypatch.setattr(agent_budget, "AGENT_BUDGET", self.budget)

    def read(self, slots: int, after: float = agent_budget.LIMIT_TTL_SECS + 1) -> None:
        """Take a new reading of *slots* free *after* seconds, as ``limit()`` would."""
        self.slots = slots
        self.now += after
        self.budget.limit()


@pytest.fixture
def table(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(rof, "_now", lambda: clock[0])
    monkeypatch.setattr(rof, "burst_processes", lambda: 1000)
    # Two starts a founding, nine engines a key: the 8 GB host's ceiling.
    monkeypatch.setattr(rof, "start_burst", lambda: 2)
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 9)
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


def _spawner(made: list[_Runtime], fail_first: int = 0):
    counter = itertools.count(1)

    async def spawn():
        n = next(counter)
        if n <= fail_first:
            raise RuntimeError("engine did not start")
        runtime = _Runtime(n)
        made.append(runtime)
        return runtime

    return spawn


def _start(key, session_key: str, spawn, priority=StartPriority.BACKGROUND, claim=False):
    """A session start: its budget claim (when *claim*), then its place on an engine."""

    async def run() -> ro.Acquisition:
        cpu_lane.set_priority(priority)
        if claim:
            await agent_budget.AGENT_BUDGET.acquire(session_key)
        return await ro.table().acquire(key, session_key, spawn, cap=64)

    return asyncio.get_running_loop().create_task(run(), context=contextvars.copy_context())


async def _settle() -> None:
    for _ in range(_SETTLE_PASSES):
        await asyncio.sleep(0)


def _respawn(made: list[_Runtime], n: int = 20, claim: bool = False) -> list[asyncio.Task]:
    """The 8 GB shape: *n* reset worker sessions on two keys restart at once."""
    spawn = _spawner(made)
    return [_start(f"k{i % 2}", f"subagent:w{i}", spawn, claim=claim) for i in range(n)]


async def _place_all(tasks: list[asyncio.Task]) -> list[ro.Acquisition]:
    """Finish every start in flight until all held starts have joined."""
    for _ in range(len(tasks) + 1):
        await _settle()
        for task in tasks:
            if task.done() and task.exception() is None:
                ro.table().mark_started(task.result().lease)
    return await finished(asyncio.gather(*tasks), "every start placed")


async def _founded_by_respawn(claim: bool = False) -> int:
    made: list[_Runtime] = []
    await _place_all(_respawn(made, claim=claim))
    return len(made)


def test_the_8gb_respawn_founds_inside_the_one_room_and_places_every_start(table, monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(EIGHT_GB_FREE_SLOTS)

    async def scenario():
        made: list[_Runtime] = []
        tasks = _respawn(made, claim=True)
        await _settle()
        b = budget.budget
        # One room: 4 engines and 9 whole claims are the reading's 21 slots exactly.
        assert len(made) == 4 and b.in_use == 9
        assert len(made) * rof.ENGINE_COST_MB + b.in_use * _MB == EIGHT_GB_FREE_SLOTS * _MB
        assert not any(t.done() and t.exception() is not None for t in tasks)
        # The first nine sessions run and end; their slots admit the rest, which join.
        for _ in range(3):
            for task in (t for t in tasks if t.done()):
                ro.table().mark_started(task.result().lease)
            await _settle()
        assert sum(t.done() for t in tasks) == 9 and len(made) == 4
        # Sessions that run end and give their slots back; the waiting claims take them
        # and join the four engines. Nobody is refused and no engine is founded.
        ended: set[int] = set()
        for _ in range(len(tasks)):
            for i, task in enumerate(tasks):
                if task.done() and i not in ended:
                    ro.table().mark_started(task.result().lease)
                    b.release(f"subagent:w{i}")
                    ended.add(i)
            await _settle()
        # Four ended sessions left room for one more engine, which the next start founded.
        assert len(ended) == 20 and len(made) == 4

    asyncio.run(scenario())


def test_the_room_is_host_wide(table, monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(6)  # 768 MB: the two first engines take it all

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        tasks = [_start(f"k{i % 2}", f"subagent:w{i}", spawn) for i in range(4)]
        await _settle()
        assert len(made) == 2 and budget.budget.founding_room_mb() == 0
        # k0 has room for no second engine although k1, not k0, took the memory.
        late = _start("k0", "subagent:late", spawn)
        await _settle()
        assert not late.done() and len(made) == 2
        late.cancel()
        for task in tasks:
            task.cancel()
        await finished(asyncio.gather(late, *tasks, return_exceptions=True), "the ended starts")

    asyncio.run(scenario())


def test_a_new_reading_still_carries_the_burst_until_warm_secs_pass(table, monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(40)  # 5,120 MB

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        founds = [_start(f"k{i}", f"subagent:f{i}", spawn) for i in range(4)]
        for i in range(8):
            await finished(budget.budget.acquire(f"subagent:c{i}"), "a claim")
        await _settle()
        assert len(made) == 4 and budget.budget.in_use == 8
        # 30 s later the host still shows 40 free: nothing granted is resident yet.
        budget.read(40)
        assert budget.budget.report()["free_mb"] == (40 - 12 - 8) * _MB
        assert budget.budget.founding_room_mb() == (40 - 12 - 8) * _MB
        budget.read(40, after=agent_budget.WARM_SECS)
        assert budget.budget.founding_room_mb() == 40 * _MB
        for task in founds:
            task.cancel()
        await finished(asyncio.gather(*founds, return_exceptions=True), "the ended starts")

    asyncio.run(scenario())


def test_a_grant_released_inside_warm_secs_takes_its_charge_with_it(monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(40)

    async def scenario():
        for i in range(8):
            await finished(budget.budget.acquire(f"subagent:c{i}"), "a claim")
        for i in range(8):
            budget.budget.release(f"subagent:c{i}")
        budget.read(40)
        assert budget.budget.in_use == 0
        assert budget.budget.founding_room_mb() == 40 * _MB

    asyncio.run(scenario())


def test_a_cold_start_with_no_room_founds_one_engine_and_places_everyone(table, monkeypatch):
    _Budget(monkeypatch).read(0)

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        placed = await _place_all([_start("k", f"subagent:w{i}", spawn) for i in range(6)])
        assert len(placed) == 6 and len(made) == 1

    asyncio.run(scenario())


def test_an_engine_ending_wakes_a_held_founding(table, monkeypatch):
    _Budget(monkeypatch).read(4)  # 512 MB: one founding

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        tasks = [_start("k", f"subagent:w{i}", spawn) for i in range(4)]
        await _settle()
        assert len(made) == 1 and sum(t.done() for t in tasks) == 2
        made[0].alive = False
        ro.table().join_place_free()  # any read that drops the dead engine
        await _settle()
        assert len(made) == 2
        for task in tasks:
            task.cancel()
        await finished(asyncio.gather(*tasks, return_exceptions=True), "the ended starts")

    asyncio.run(scenario())


def test_a_32gb_reading_founds_what_it_founds_today(table, monkeypatch):
    unpriced = asyncio.run(_founded_by_respawn())
    ro._reset_for_tests()
    _Budget(monkeypatch).read(THIRTY_TWO_GB_FREE_SLOTS)
    assert unpriced == 10
    assert asyncio.run(_founded_by_respawn(claim=True)) == unpriced


def test_with_no_reading_yet_nothing_is_held(table, monkeypatch):
    _Budget(monkeypatch)
    assert asyncio.run(_founded_by_respawn()) == 10


def test_with_the_budget_off_nothing_is_held(table, monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(0)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")  # the budget runs only with the fabric on
    assert budget.budget.founding_room_mb() is None


def test_a_persons_start_is_not_held_and_is_charged(table, monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(4)  # 512 MB: one founding

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        fg = StartPriority.FOREGROUND
        await finished(_start("k", "dashboard:chat-1-1", spawn, fg), "p1")
        await finished(_start("k", "dashboard:chat-2-1", spawn, fg), "p2 joins")
        assert len(made) == 1 and budget.budget.founding_room_mb() == 4 * _MB - rof.ENGINE_COST_MB
        # The room is spent and the class has an engine: a worker would wait, a person founds.
        await finished(_start("k", "dashboard:chat-3-1", spawn, fg), "p3")
        assert len(made) == 2
        assert budget.budget.founding_room_mb() == 4 * _MB - 2 * rof.ENGINE_COST_MB

    asyncio.run(scenario())


def test_a_founding_that_fails_to_spawn_gives_its_charge_back(table, monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(8)

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made, fail_first=1)
        with pytest.raises(RuntimeError):
            await finished(_start("k", "subagent:w0", spawn), "failed founding")
        assert budget.budget.founding_room_mb() == 8 * _MB
        await finished(_start("k", "subagent:w1", spawn), "next founding")
        assert budget.budget.founding_room_mb() == 8 * _MB - rof.ENGINE_COST_MB

    asyncio.run(scenario())


def test_a_registration_lease_is_not_a_founding(table, monkeypatch):
    """An unshared session's own engine runs before its lease is taken."""
    budget = _Budget(monkeypatch)
    budget.read(0)

    async def scenario():
        runtime = _Runtime(1)

        async def already_spawned():
            return runtime

        placed = await finished(
            ro.table().acquire(runtime, "dashboard:chat-1-1", already_spawned),
            "registration lease",
        )
        assert placed.runtime is runtime
        assert budget.budget.founding_room_mb() == agent_budget.MIN_SLOTS * _MB

    asyncio.run(scenario())


def test_warm_secs_is_the_spawn_gates_settle_window():
    from kiro_crew.subagent_parts.run_limits import _SETTLE_AFTER_SECS

    assert agent_budget.WARM_SECS == _SETTLE_AFTER_SECS


class _Shifted:
    """One injected clock for the budget and the loop: it stands still until the test moves
    it on, then runs with real time, so a wait's own bound can still end it."""

    def __init__(self, monkeypatch, budget: _Budget) -> None:
        import time as real_time

        self.shift = 0.0
        self._real = real_time.monotonic
        self._stopped: float | None = self._real()
        monkeypatch.setattr(agent_budget, "time", SimpleNamespace(monotonic=self.now))
        budget.budget._limit_at = self.now()

    def now(self) -> float:
        real = self._real() if self._stopped is None else self._stopped
        return real + self.shift

    def advance(self, secs: float) -> None:
        self.shift += secs
        self._stopped = None

    def on(self, loop: asyncio.AbstractEventLoop, monkeypatch) -> None:
        monkeypatch.setattr(loop, "time", self.now)


def test_a_held_founding_looks_again_at_the_next_reading_with_no_place_event(table, monkeypatch):
    budget = _Budget(monkeypatch)
    reads = []
    budget.budget._read_free = lambda: reads.append(1) or budget.slots
    budget.read(4)  # 512 MB: one founding, then held
    clock = _Shifted(monkeypatch, budget)

    async def scenario():
        clock.on(asyncio.get_running_loop(), monkeypatch)
        made: list[_Runtime] = []
        spawn = _spawner(made)
        tasks = [_start("k", f"dashboard:worker-{i}", spawn) for i in range(3)]
        await _settle()
        assert len(made) == 1 and not tasks[2].done()
        seen = len(reads)
        await _settle()
        assert len(reads) == seen  # nothing changed: no look, no re-read, no spin
        # The founding's charge ages out; no lease, start or engine event happens.
        clock.advance(agent_budget.WARM_SECS + agent_budget.LIMIT_TTL_SECS)
        await finished(tasks[2], "the held founding")
        assert len(made) == 2 and len(reads) == seen + 1  # one look for the new reading

    asyncio.run(scenario())


def test_below_the_floor_a_person_and_a_first_engine_still_found(table, monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(0)  # the floor: MIN_SLOTS slots, 512 MB

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        await finished(_start("k", "subagent:w0", spawn), "first engine")
        await finished(_start("k2", "subagent:v0", spawn), "first engine of another key")
        assert budget.budget.limit() < agent_budget.MIN_SLOTS
        await finished(_start("kp", "dashboard:chat-1-1", spawn, StartPriority.FOREGROUND), "p")
        assert len(made) == 3

    asyncio.run(scenario())


def test_the_incident_reader_with_the_charge_on_is_lower_by_the_charge_until_warm_secs(monkeypatch):
    """The reader of test_the_limit_adds_back_the_slots_held_and_keeps_its_floor_and_the_machine:
    each started session lowers free. With the charge on, the limit is lower by exactly the
    warm charge until WARM_SECS, then back to the pinned in use plus free, with no event."""
    budget = _Budget(monkeypatch)
    budget.read(20)

    async def scenario():
        for n in range(8):
            await finished(budget.budget.acquire(f"chat-{n}"), "a claim")
            budget.slots -= 1  # the session that just started uses its share
        budget.read(budget.slots)
        assert budget.budget.limit() == 20 - 8
        budget.read(budget.slots, after=agent_budget.WARM_SECS)
        assert budget.budget.limit() == 20

    asyncio.run(scenario())


def test_with_the_whole_room_warm_charged_a_person_is_granted_at_once(monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(6)

    async def scenario():
        for n in range(6):
            await finished(budget.budget.acquire(f"subagent:w{n}"), "a claim")
        budget.read(6)  # the host still shows 6: all six are warm-charged
        # No room left, and the floor holds: the width never reads below MIN_SLOTS.
        assert budget.budget.limit() == budget.budget.in_use == 6 >= agent_budget.MIN_SLOTS
        person = asyncio.ensure_future(
            budget.budget.acquire("dashboard:chat-1-1", priority=agent_budget.PRIORITY_PERSON)
        )
        await asyncio.sleep(0)
        assert person.done() and budget.budget.holds("dashboard:chat-1-1")

    asyncio.run(scenario())


def test_a_top_up_placeholders_charge_goes_with_the_release(monkeypatch):
    """``weigh_whole`` takes a placeholder slot that the claim then owns: its charge moves
    to the claim and goes with the claim's release."""
    budget = _Budget(monkeypatch)
    budget.read(20)
    b = budget.budget

    async def scenario():
        await finished(b.acquire("dashboard:chat-1-1"), "parent")
        b.note_parent("subagent:child", "dashboard:chat-1-1")
        await finished(b.acquire("subagent:child"), "lent child")
        await finished(b.weigh_whole("subagent:child", lambda _p: None, 1.0), "top-up")
        assert set(b._warm) == {"dashboard:chat-1-1", "subagent:child"}
        b.release("subagent:child")
        budget.read(20)
        assert b.founding_room_mb() == 19 * _MB  # only the parent's slot is still charged

    asyncio.run(scenario())


def test_no_founding_is_recorded_without_a_reading(table, monkeypatch):
    budget = _Budget(monkeypatch)
    # Below the ceiling, which counts every key's engines on an unread host.
    monkeypatch.setattr(rof, "engine_ceiling", lambda: 100)

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        fg = StartPriority.FOREGROUND
        for i in range(20):  # a gateway that only ever saw people's starts: no reading
            await finished(_start(f"p{i}", f"dashboard:chat-{i}-1", spawn, fg), "person")
        budget.slots = agent_budget.NOT_READ
        budget.read(agent_budget.NOT_READ)
        for i in range(20):
            await finished(_start(f"w{i}", f"subagent:w{i}", spawn), "unread host")
        assert len(made) == 40 and budget.budget._warm_founds == []

    asyncio.run(scenario())


@pytest.mark.parametrize("keys", [1, 4, 16, 40])
def test_with_the_room_short_one_floor_founding_goes_per_reading(table, monkeypatch, keys):
    budget = _Budget(monkeypatch)
    budget.read(4)  # the floor: 4 slots, all taken by claims below

    async def scenario():
        for i in range(4):
            await finished(budget.budget.acquire(f"subagent:c{i}"), "a claim")
        made: list[_Runtime] = []
        spawn = _spawner(made)
        tasks = [
            _start(f"k{k}", f"subagent:k{k}-{i}", spawn) for k in range(keys) for i in range(3)
        ]
        await _settle()
        assert len(made) == 1  # not one per key at once
        budget.read(4)
        ro.table()._wake_place_waiters()  # the timed look at the next reading
        await _settle()
        assert len(made) == min(2, keys)
        assert not any(t.done() and t.exception() is not None for t in tasks)
        for task in tasks:
            task.cancel()
        await finished(asyncio.gather(*tasks, return_exceptions=True), "the ended starts")

    asyncio.run(scenario())


def test_a_persons_start_is_not_held_by_the_one_floor_rule(table, monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(4)

    async def scenario():
        for i in range(4):
            await finished(budget.budget.acquire(f"subagent:c{i}"), "a claim")
        made: list[_Runtime] = []
        spawn = _spawner(made)
        await finished(_start("k0", "subagent:w0", spawn), "the reading's floor founding")
        fg = StartPriority.FOREGROUND
        await finished(_start("kp", "dashboard:chat-1-1", spawn, fg), "person")
        assert len(made) == 2

    asyncio.run(scenario())


def test_held_floor_foundings_never_park_for_ever(table, monkeypatch, caplog):
    """A cancelled held start, and a frozen reading (P3b, P4)."""
    budget = _Budget(monkeypatch)
    budget.read(4)
    clock = _Shifted(monkeypatch, budget)
    caplog.set_level("INFO", logger="kiro_crew.runtime_ownership")

    async def scenario():
        clock.on(asyncio.get_running_loop(), monkeypatch)
        for i in range(4):
            await finished(budget.budget.acquire(f"subagent:c{i}"), "a claim")
        made: list[_Runtime] = []
        spawn = _spawner(made)
        tasks = [_start(f"k{k}", f"subagent:k{k}", spawn) for k in range(3)]
        await _settle()
        assert len(made) == 1 and sum(t.done() for t in tasks) == 1
        tasks[2].cancel()  # a cancelled held start leaves no waiter behind
        await finished(asyncio.gather(tasks[2], return_exceptions=True), "the ended starts")
        await _settle()
        assert len(ro.table()._place_waiters) == 1
        for i in range(4):
            budget.budget.release(f"subagent:c{i}")
        clock.advance(agent_budget.LIMIT_TTL_SECS + 1)
        await finished(tasks[1], "the held start once the claims end")
        assert len(made) == 2 and ro.table()._place_waiters == []

    asyncio.run(scenario())
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("founding=")]
    assert sum(line.startswith("founding=held") for line in lines) == 2  # once per held start
    assert sum(line.startswith("founding=released_priced") for line in lines) == 1
    assert not any("k1" in line or "subagent" in line for line in lines)  # a digest only


def _room_short(budget: _Budget) -> None:
    """A reading of the floor (4 slots), all four taken by claims: room 0."""
    budget.read(4)
    for i in range(4):
        budget.budget.take_now(f"subagent:c{i}")


def _founding_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("founding=")]


def test_a_held_start_that_joins_through_the_step_pick_logs_its_release(table, monkeypatch, caplog):
    budget = _Budget(monkeypatch)
    _room_short(budget)
    caplog.set_level("INFO", logger="kiro_crew.runtime_ownership")

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        first = await finished(_start("k", "subagent:s0", spawn), "the floor founding")
        await finished(_start("k", "subagent:s1", spawn), "joins")
        third = _start("k", "subagent:s2", spawn)
        await _settle()
        assert not third.done()  # its engine is mid-burst and the room is short
        ro.table().mark_started(first.lease)
        placed = await finished(third, "the held step")
        assert placed.joined and len(made) == 1

    asyncio.run(scenario())
    outcomes = [line.split()[0] for line in _founding_lines(caplog)]
    assert outcomes == ["founding=floor", "founding=held", "founding=joined"]


def test_a_floor_founding_that_fails_spends_the_readings_floor(table, monkeypatch):
    """The cost: other keys wait one reading; the failed key itself looks again then."""
    budget = _Budget(monkeypatch)
    _room_short(budget)

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made, fail_first=1)
        with pytest.raises(RuntimeError):
            await finished(_start("k0", "subagent:a0", spawn), "failed floor founding")
        again = _start("k0", "subagent:a1", spawn)
        other = _start("k1", "subagent:b0", spawn)
        await _settle()
        assert not again.done() and not other.done() and made == []
        budget.read(4)
        ro.table()._wake_place_waiters()  # the timed look at the next reading
        await _settle()
        assert len(made) == 1 and again.done() != other.done()  # one floor founding again
        for task in (again, other):
            task.cancel()
        await finished(asyncio.gather(again, other, return_exceptions=True), "the ended starts")

    asyncio.run(scenario())


def test_the_founding_line_names_a_key_by_a_stable_digest_only(caplog):
    from kiro_crew.acp.chat_runtime_sharing import ChatRuntimeKey

    fields = dict.fromkeys(
        ("work_dir", "agent", "model", "sandbox_mode", "spawn_sandbox_mode", "acp_backend"), ""
    )
    fields.update(work_dir="/home/someone/secret-project", agent="kirocrew-worker")
    fields.update(memory_mode="", mcp_gateway_overlay="", mcp_gateway_socket="")
    fields.update(reasoning_effort="", spawn_identity="", spec_generation="", launch_agent="")
    fields.update(harness_pin="", extra_env=(("TOKEN", "abc"),), tool_search=(True, 1, 2))
    fields.update(agent_env=(), forward_ssh_auth_sock=False, kas_telemetry=False)
    a, same = ChatRuntimeKey(**fields), ChatRuntimeKey(**fields)
    other = ChatRuntimeKey(**{**fields, "model": "another-model"})
    caplog.set_level("INFO", logger="kiro_crew.runtime_ownership")
    for key in (a, same, other):
        rof.FabricRuntimeOwnership._log_founding("priced", key, False, 1024.0)
    digests = [line.split()[1] for line in _founding_lines(caplog)]
    assert digests[0] == digests[1] != digests[2]
    text = "\n".join(_founding_lines(caplog))
    assert "secret-project" not in text and "kirocrew-worker" not in text and "abc" not in text
    assert "room_mb=1024.0 after_mb=640.0" in text


def test_a_moved_charge_leaves_with_its_taker_and_never_lands_on_an_unheld_one(monkeypatch):
    budget = _Budget(monkeypatch)
    budget.read(20)
    b = budget.budget
    b.take_now("subagent:x#whole")
    b._pop_held("subagent:x#whole", into="subagent:x")  # its taker is not held
    assert b._warm == {} and b._held == {}
    b.take_now("subagent:y")
    b.take_now("subagent:y#whole")
    b._pop_held("subagent:y#whole", into="subagent:y")
    assert set(b._warm) == {"subagent:y"} and b._warm["subagent:y"][1] == 2 * _MB
    b.release("subagent:y")
    assert b._warm == {}


def test_no_wait_in_acquire_outlasts_the_smallest_startup_deadline(
    monkeypatch, close_subagent_managers
):
    """A start held in ``acquire`` must not be reaped as ``startup_timeout``: each wait there
    is either paused (queue time, ``on_gate_queued`` / ``on_gate_acquired``) or bounded
    under the smallest deadline ``_startup_deadline`` computes (the clamped minimums)."""
    from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

    from kiro_crew import subagent
    from kiro_crew.config.sections_agent import AgentConfig
    from kiro_crew.config.sections_limits import SESSION_START_TIMEOUT_MIN
    from kiro_crew.subagent import SubagentManager

    # The settings' floors: config/loader_builders.py clamps start_collect at 10 s.
    smallest = AgentConfig(
        session_start_timeout_secs=SESSION_START_TIMEOUT_MIN,
        start_collect_timeout_secs=10,  # flake-ok: a config floor read, not a wait
    )
    monkeypatch.setattr(subagent.live, "snapshot", lambda: SimpleNamespace(agent=smallest))
    sessions, ctx = _mock_sessions(), _mock_ctx_builder_auto_spawn()
    deadline = SubagentManager(sessions=sessions, ctx_builder=ctx)._startup_deadline
    assert deadline == 405  # 2 x (90 + 90) + 10 + 5 + 30
    # Paused on the start clock (test_every_pause_of_the_start_clock_is_resumed_on_every_way_out):
    # the hold past the room, including a no-engine key's floor pacing, a wait for a start
    # place, and the engine-ceiling and mid-burst waits. Bounded under the deadline, not paused:
    bounded = {"the reap of a dead runtime (_await_reap)": rof.REAP_BOUND_SECS}
    assert all(bound < deadline for bound in bounded.values()), bounded
    # The floor pacing is paused queue time, so its bound answers to the 1,800 s start-queue cap
    # instead: past it the start would be ended as start_queue_saturated.
    from kiro_crew.subagent_manager.monitoring import _START_QUEUE_MAX_SECS

    reading = agent_budget.LIMIT_TTL_SECS + agent_budget._RECHECK_MIN_SECS  # reading_due_in's most
    assert (rof.FabricRuntimeOwnership.FLOOR_HOLD_READINGS + 1) * reading < _START_QUEUE_MAX_SECS
    # And it paces up to 40 no-engine kinds one a reading before any founds anyway: a short
    # bound only founds the rest together, the wave that lost the 8 GB host.
    assert rof.FabricRuntimeOwnership.FLOOR_HOLD_READINGS * agent_budget.LIMIT_TTL_SECS >= 40 * 30
    # Not paused and not bounded here: waiting on a launch in flight (``founding.done``) is the
    # founder's own spawn, which its own handshake timeouts bound; the joiner runs on that engine.


def test_rf_row_55_keys_past_the_bound_found_a_few_a_reading(table, monkeypatch, caplog):
    budget = _Budget(monkeypatch)
    _room_short(budget)
    caplog.set_level("INFO", logger="kiro_crew.runtime_ownership")
    keys = rof.FabricRuntimeOwnership.FLOOR_HOLD_READINGS + 10
    reading = agent_budget.LIMIT_TTL_SECS + 1  # _Budget.read's step
    bound = math.ceil(
        rof.FabricRuntimeOwnership.FLOOR_HOLD_READINGS * agent_budget.LIMIT_TTL_SECS / reading
    )

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        tasks = [_start(f"k{k}", f"subagent:k{k}", spawn) for k in range(keys)]
        await _settle()
        person = _start("kp", "dashboard:chat-1-1", spawn, StartPriority.FOREGROUND)
        await finished(person, "a person is never held")
        founded_by_reading = [sum(t.done() for t in tasks)]
        for _ in range(bound + 3):
            budget.read(4)
            ro.table()._wake_place_waiters()  # the timed look at the reading
            await _settle()
            founded_by_reading.append(sum(t.done() for t in tasks))
        assert founded_by_reading[bound - 1] < keys  # paced while under the bound
        # Past it the ten left go a few at a reading, never all at once, and none parks.
        steps = [b - a for a, b in zip(founded_by_reading, founded_by_reading[1:])]
        assert max(steps) <= rof.FabricRuntimeOwnership.OVERDUE_FOUNDINGS
        assert founded_by_reading[-1] == keys
        assert all(t.exception() is None for t in tasks)
        assert ro.table()._place_waiters == []

    asyncio.run(scenario())
    outcomes = [line.split()[0] for line in _founding_lines(caplog)]
    assert "founding=person" in outcomes and "founding=released_bound" in outcomes


def test_a_held_start_that_joins_a_launch_in_flight_logs_joined(table, monkeypatch, caplog):
    budget = _Budget(monkeypatch)
    _room_short(budget)
    caplog.set_level("INFO", logger="kiro_crew.runtime_ownership")

    async def scenario():
        made: list[_Runtime] = []
        gate = asyncio.Event()
        counter = itertools.count(1)

        async def spawn():
            n = next(counter)
            if n == 2:
                await gate.wait()  # the second launch stays in flight
            made.append(_Runtime(n))
            return made[-1]

        await finished(_start("x", "dashboard:worker-x", spawn), "this reading's floor founding")
        held = [_start("k", f"dashboard:worker-{i}", spawn) for i in range(2)]
        await _settle()
        assert not any(t.done() for t in held)  # no engine, the reading's floor spent
        budget.read(0)
        ro.table()._wake_place_waiters()  # one founds, the other joins its launch
        await _settle()
        gate.set()
        placed = await finished(asyncio.gather(*held), "the founder and the joiner")
        assert sorted(a.joined for a in placed) == [False, True] and len(made) == 2

    asyncio.run(scenario())
    outcomes = [line.split()[0] for line in _founding_lines(caplog)]
    assert outcomes.count("founding=held") == 2
    assert "founding=released_floor" in outcomes and outcomes[-1] == "founding=joined"


def test_a_key_with_an_engine_waits_on_the_room_past_the_hold_bound(table, monkeypatch, caplog):
    """The bound lifts only the one-floor pacing of keys with no engine."""
    budget = _Budget(monkeypatch)
    _room_short(budget)
    caplog.set_level("INFO", logger="kiro_crew.runtime_ownership")

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        await finished(_start("k", "dashboard:worker-0", spawn), "the key's engine")
        await finished(_start("k", "dashboard:worker-1", spawn), "fills its start places")
        held = _start("k", "dashboard:worker-2", spawn)
        for _ in range(10):
            budget.read(0)  # the claims are resident: the host shows nothing more free
            ro.table()._wake_place_waiters()
            await _settle()
            assert not held.done() and len(made) == 1  # mid-burst engine, room short: waits
        for i in range(4):
            budget.budget.release(f"subagent:c{i}")  # the room grows
        ro.table()._wake_place_waiters()
        placed = await finished(held, "the held start once the room grew")
        assert not placed.joined and len(made) == 2

    asyncio.run(scenario())
    outcomes = [line.split()[0] for line in _founding_lines(caplog)]
    assert "founding=released_bound" not in outcomes and outcomes[-1] == "founding=released_priced"


class _Clock:
    """A start's two queue callbacks, recording each pause (q) and resume (a)."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def pair(self) -> tuple:
        return (lambda queue: self.events.append("q"), lambda ms, queue: self.events.append("a"))

    def balanced(self) -> bool:
        return (
            self.events.count("q") == self.events.count("a")
            and "".join(self.events).replace("qa", "") == ""
        )


def _clocked(key, session_key: str, spawn, clock, cap: int = 64):
    async def run() -> ro.Acquisition:
        cpu_lane.set_priority(StartPriority.BACKGROUND)
        return await ro.table().acquire(key, session_key, spawn, cap=cap, clock=clock)

    return asyncio.get_running_loop().create_task(run(), context=contextvars.copy_context())


def _place_waits(monkeypatch) -> list[float]:
    """Every wait :func:`rof._note_place_wait` counts as start queue time, in ms."""
    from kiro_crew import turn_timing_fabric

    seen: list[float] = []
    monkeypatch.setattr(turn_timing_fabric, "place_wait", seen.append)
    return seen


_WAYS_OUT = ["founded", "joined", "cancelled", "raised", "timed_out", "failed"]


@pytest.mark.parametrize("way_out", _WAYS_OUT)
def test_every_pause_of_the_start_clock_is_resumed_on_every_way_out(table, monkeypatch, way_out):
    """And each pause is counted once as start queue time (``place_wait``): the turn line's
    ``start_place_wait_ms``, which left out a wait past the room or at the ceiling."""
    budget = _Budget(monkeypatch)
    _room_short(budget)
    clock = _Clock()
    seen = _place_waits(monkeypatch)
    # timed_out: the first wait ends at its bound, the next one at a place event.
    bounds = iter([0.0] if way_out == "timed_out" else [])
    monkeypatch.setattr(budget.budget, "reading_due_in", lambda: next(bounds, 3600.0))

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made, fail_first=2 if way_out == "raised" else 0)
        if way_out == "raised":
            spawn_ok = _spawner(made)
            first = await finished(_start("k", "dashboard:worker-0", spawn_ok), "engine")
        else:
            first = await finished(_start("k", "dashboard:worker-0", spawn), "engine")
        await finished(_start("k", "dashboard:worker-1", spawn), "fills its start places")
        held = _clocked("k", "dashboard:worker-2", spawn, clock.pair())
        await _settle()
        assert not held.done() and clock.events[-1] == "q"  # paused while held
        if way_out in ("joined", "timed_out"):
            ro.table().mark_started(first.lease)
        elif way_out == "cancelled":
            held.cancel()
        elif way_out == "failed":  # the wait itself raises
            for waiter in list(ro.table()._place_waiters):
                waiter.set_exception(RuntimeError("place wait failed"))
        else:  # founded / raised: the claims end, the charges age out, and it founds
            for i in range(4):
                budget.budget.release(f"subagent:c{i}")
            budget.read(4, after=agent_budget.WARM_SECS)
            ro.table()._wake_place_waiters()
        await finished(asyncio.gather(held, return_exceptions=True), "the ended starts")
        assert clock.balanced(), clock.events
        assert ro.table()._place_waiters == []

    asyncio.run(scenario())
    pauses = clock.events.count("q")
    assert pauses == (2 if way_out == "timed_out" else 1), clock.events
    assert len(seen) == pauses and all(ms >= 0.0 for ms in seen), seen


@pytest.mark.parametrize("way_out", ["joined", "cancelled"])
def test_a_start_held_with_no_clock_still_counts_its_wait(table, monkeypatch, way_out):
    """A wait inside ``acquire`` is the start's queue time whether or not it brought a clock."""
    budget = _Budget(monkeypatch)
    _room_short(budget)
    seen = _place_waits(monkeypatch)

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        first = await finished(_start("k", "dashboard:worker-0", spawn), "engine")
        await finished(_start("k", "dashboard:worker-1", spawn), "fills its start places")
        held = _clocked("k", "dashboard:worker-2", spawn, None)
        await _settle()
        assert not held.done() and len(ro.table()._place_waiters) == 1
        if way_out == "joined":
            ro.table().mark_started(first.lease)
        else:
            held.cancel()
        await finished(asyncio.gather(held, return_exceptions=True), "the ended start")

    asyncio.run(scenario())
    assert len(seen) == 1


def test_a_pre_warm_wait_for_a_place_change_is_no_start_queue_time(table, monkeypatch):
    """``chat_eager_spawn_fabric`` builds and cancels one of these every round while it waits
    for a founding permit: counted, each round would add a ``queue_wait`` line."""
    seen = _place_waits(monkeypatch)

    async def scenario():
        woken = asyncio.ensure_future(ro.table().wait_for_place_change())
        cancelled = asyncio.ensure_future(ro.table().wait_for_place_change())
        await _settle()
        assert len(ro.table()._place_waiters) == 2
        cancelled.cancel()
        await finished(asyncio.gather(cancelled, return_exceptions=True), "the cancelled wait")
        ro.table()._wake_place_waiters()
        await finished(woken, "the woken wait")
        assert ro.table()._place_waiters == []

    asyncio.run(scenario())
    assert seen == []


class _Monotonic:
    """``rof.time`` on an injected clock: a wait for a place lasts what the test advances."""

    def __init__(self, monkeypatch) -> None:
        self.now = 1000.0
        monkeypatch.setattr(rof, "time", SimpleNamespace(monotonic=lambda: self.now))

    def advance(self, ms: float) -> None:
        self.now += ms / 1000.0


#: Where a worker's start waits for a place in ``acquire``: past the budget's room, at the
#: host's engine ceiling, or behind a key's engines all mid-burst (``_wait_for_a_place``).
_SITES = ["room", "ceiling", "burst"]


def _hold_at(site: str, monkeypatch, budget: _Budget) -> None:
    """Hold the third start of a key whose one engine has both its start places taken."""
    monkeypatch.setattr(rof, "PLACE_RECHECK_SECS", FALLBACK_TIMEOUT_SECS)
    if site == "room":
        _room_short(budget)
        monkeypatch.setattr(budget.budget, "reading_due_in", lambda: FALLBACK_TIMEOUT_SECS)
        return
    budget.read(EIGHT_GB_FREE_SLOTS)
    if site == "ceiling":
        monkeypatch.setattr(rof, "engine_ceiling", lambda: 1)
    else:
        monkeypatch.setattr(rof, "burst_processes", lambda: 1)


def _start_place_lines(caplog) -> list[tuple[float, int]]:
    """``(wait_ms, waits)`` of each ``queue=start_place`` line."""
    lines = [r.getMessage() for r in caplog.records if "queue=start_place" in r.getMessage()]
    parsed = [re.search(r"wait_ms=([0-9.]+) waits=([0-9]+)$", line) for line in lines]
    assert all(parsed), lines
    return [(float(m.group(1)), int(m.group(2))) for m in parsed if m]


@pytest.mark.parametrize("way_out", ["joined", "cancelled", "timed_out", "raised"])
@pytest.mark.parametrize("site", ["ceiling", "burst"])
def test_a_wait_at_the_ceiling_or_mid_burst_is_counted_once_on_every_way_out(
    table, monkeypatch, caplog, site, way_out
):
    """The engine-ceiling and mid-burst waits, as the room's above: each pause of the start
    clock is resumed and counted once (``place_wait``), and the start logs one line."""
    budget = _Budget(monkeypatch)
    _hold_at(site, monkeypatch, budget)
    mono = _Monotonic(monkeypatch)
    seen = _place_waits(monkeypatch)
    caplog.set_level("INFO", logger="kiro_crew.runtime_ownership")
    clock = _Clock()
    pair = clock.pair()
    # Mid-burst, a wait that ends at its bound founds at once; at the ceiling it looks again.
    founds = (site, way_out) == ("burst", "timed_out")
    if way_out == "timed_out":
        # The first wait ends at its bound; the bound is read before the pause it sets.
        monkeypatch.setattr(rof, "PLACE_RECHECK_SECS", 0.0)

        def queued(queue, record=pair[0]):
            record(queue)
            monkeypatch.setattr(rof, "PLACE_RECHECK_SECS", FALLBACK_TIMEOUT_SECS)

        pair = (queued, pair[1])

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        first = await finished(_start("k", "dashboard:worker-0", spawn), "engine")
        await finished(_start("k", "dashboard:worker-1", spawn), "fills its start places")
        held = _clocked("k", "dashboard:worker-2", spawn, pair)
        await _settle()
        if not founds:
            assert not held.done() and clock.events[-1] == "q" and len(made) == 1
            mono.advance(125.0)
        if way_out in ("joined", "timed_out"):
            ro.table().mark_started(first.lease)
        elif way_out == "cancelled":
            held.cancel()
        else:  # the wait itself raises
            for waiter in list(ro.table()._place_waiters):
                waiter.set_exception(RuntimeError("place wait failed"))
        await finished(asyncio.gather(held, return_exceptions=True), "the ended start")
        assert clock.balanced(), clock.events
        assert ro.table()._place_waiters == []
        assert len(made) == (2 if founds else 1)

    asyncio.run(scenario())
    pauses = clock.events.count("q")
    assert pauses == (2 if (site, way_out) == ("ceiling", "timed_out") else 1), clock.events
    assert len(seen) == pauses and sum(seen) == (0.0 if founds else 125.0), seen
    assert _start_place_lines(caplog) == ([] if founds else [(125.0, pauses)])


@pytest.mark.parametrize("site", _SITES)
def test_a_start_held_across_place_events_logs_its_waits_once(table, monkeypatch, caplog, site):
    """A place event on any key wakes every parked start; a line a wait wrote one per held
    start and event (20 held starts, 5 events: 100 lines), where main logs one a start."""
    budget = _Budget(monkeypatch)
    _hold_at(site, monkeypatch, budget)
    mono = _Monotonic(monkeypatch)
    seen = _place_waits(monkeypatch)
    caplog.set_level("INFO", logger="kiro_crew.runtime_ownership")

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        first = await finished(_start("k", "dashboard:worker-0", spawn), "engine")
        second = await finished(_start("k", "dashboard:worker-1", spawn), "its start places")
        held = [_clocked("k", f"dashboard:worker-h{i}", spawn, None) for i in range(3)]
        await _settle()
        for _ in range(4):
            mono.advance(125.0)
            ro.table()._wake_place_waiters()  # a release or a start on another key
            await _settle()
            assert not any(h.done() for h in held) and len(made) == 1
        assert _start_place_lines(caplog) == []  # nothing until a start leaves
        held[2].cancel()
        await finished(asyncio.gather(held[2], return_exceptions=True), "the cancelled start")
        ro.table().mark_started(first.lease)
        ro.table().mark_started(second.lease)
        placed = await finished(asyncio.gather(*held[:2]), "the held starts")
        assert all(p.joined for p in placed) and len(made) == 1

    asyncio.run(scenario())
    lines = _start_place_lines(caplog)
    assert [ms for ms, _ in lines] == [500.0, 500.0, 500.0], lines
    assert sum(waits for _, waits in lines) == len(seen) and sum(seen) == 1500.0


def _subagent_clock(manager, info) -> tuple:
    return (manager._gate_wait_mark(info), manager._gate_exit_reset(info))


def test_a_sub_agent_held_behind_full_engines_is_not_reaped_and_starts_when_a_lease_ends(
    table, monkeypatch, close_subagent_managers
):
    """The room short and every engine of its key full: the hold is queue time, so the
    startup watchdog does not reap it however long it lasts; a lease ending lets it in."""
    import time as real_time

    from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    budget = _Budget(monkeypatch)
    _room_short(budget)
    manager = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn())
    info = SubagentInfo(execution_context=execution_for_store(""), id="s1", task="t")
    info._exec_started, info._exec_started_mono = real_time.time(), real_time.monotonic()
    deadline = float(manager._monitor._stamped_startup_deadline(info))

    async def scenario():
        made: list[_Runtime] = []
        spawn = _spawner(made)
        leases = [
            await finished(_clocked("k", f"subagent:w{i}", spawn, None, cap=2), "fills")
            for i in range(2)
        ]
        held = _clocked("k", "subagent:late", spawn, _subagent_clock(manager, info), cap=2)
        await _settle()
        assert not held.done() and len(made) == 1  # full engine, room short: held
        later = info._exec_started + deadline + 100.0
        assert (
            manager._is_startup_stalled(info, later, info._exec_started_mono + deadline + 100.0)
            is False
        )
        await ro.table().release(leases[0].lease)  # a lease ends
        placed = await finished(held, "the held sub-agent")
        assert placed.joined and len(made) == 1
        assert info._gate_wait_started_mono is None  # the clock runs again past the lease table

    asyncio.run(scenario())
    # A start past the lease table that then stalls is still reaped at its deadline.
    far = info._exec_started_mono + deadline + 100.0
    assert manager._is_startup_stalled(info, info._exec_started + deadline + 100.0, far) is True


def test_the_real_provider_hands_both_start_queue_callbacks_to_its_placement():
    """``ChatSharePlacement`` reads them by name with ``getattr``; a rename must go red here."""
    from chat_runtime_sharing_helpers import make_placement

    from kiro_crew.providers.acp import AcpProvider

    def queued(queue):
        return None

    def acquired(ms, queue):
        return None

    provider = AcpProvider(acp_backend="kas", on_gate_queued=queued, on_gate_acquired=acquired)
    assert make_placement(provider=provider)._clock == (queued, acquired)


def test_every_start_caller_of_acquire_passes_a_start_clock():
    """A start with no clock would sit up to FLOOR_HOLD_READINGS readings (~1,240 s) on its
    startup clock and be reaped; every start's call site must pass ``clock=``."""
    import ast
    from pathlib import Path

    import kiro_crew

    src = Path(kiro_crew.__file__).parent
    calls = {}
    for path in src.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            func = getattr(node, "func", None)
            if isinstance(func, ast.Attribute) and func.attr == "acquire":
                owner = func.value
                if isinstance(owner, ast.Call):  # ``table().acquire``
                    owner = owner.func
                if getattr(owner, "id", None) in ("RUNTIME_OWNERSHIP", "table"):
                    site = f"{path.relative_to(src).as_posix()}:{node.lineno}"
                    calls[site] = any(k.arg == "clock" for k in node.keywords)
    # The registration lease records a session on a runtime already running: it never waits.
    registration = [s for s in calls if s.startswith("acp/session_provider_lifecycle.py")]
    # Main's preview placement (``providers/chat_share.py``, main's bytes) runs only with
    # the fabric off, where the lease table has no start clock; the fabric's passes one.
    mains = [s for s in calls if s.startswith("providers/chat_share.py:")]
    assert calls and len(registration) == 1, calls
    assert all(calls[s] for s in calls if s not in registration + mains), calls
