"""Turn classes: a person first, then a conductor's own turns, then workers, with
workers shared fairly between conductors.

Before, a conductor's wake and patrol turns and its dispatched workers were all
background work, first come first served, so a 1000-worker fleet queued ahead of
its own conductor and of another conductor's workers.
"""

from __future__ import annotations

import asyncio

import pytest
from work_ledger_helpers import _isolated_home  # noqa: F401 -- autouse data-home pin

from kiro_crew import turn_class
from kiro_crew import work_ledger as wl
from kiro_crew.agent_budget import (
    PRIORITY_BACKGROUND,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.testing.wait import async_wait_until, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")


_BOUND_SECS = 10.0


async def _full(budget: AgentBudget) -> None:
    for i in range(budget.limit()):
        await finished(budget.acquire(f"running-{i}"), 'budget.acquire(f"running-{i}")')


@pytest.mark.asyncio
async def test_a_conductor_turn_runs_before_workers_that_queued_first():
    budget = AgentBudget(read_free=lambda: 4, floor=0)
    await _full(budget)
    workers = [
        asyncio.create_task(budget.acquire(f"w-{i}", priority=PRIORITY_BACKGROUND, share="c-a"))
        for i in range(5)
    ]
    await async_wait_until(lambda: budget.state()["waiting"] == 5)
    conductor = asyncio.create_task(budget.acquire("c-b", priority=PRIORITY_CONDUCTOR))
    person = asyncio.create_task(budget.acquire("p", priority=PRIORITY_PERSON))
    await finished(person, "person")
    budget.release("running-0")
    await finished(conductor, "conductor")
    assert not any(w.done() for w in workers)
    for w in workers:
        w.cancel()
    await asyncio.gather(*workers, return_exceptions=True)


@pytest.mark.asyncio
async def test_workers_are_shared_between_conductors():
    """Conductor A's fleet holds three slots and queued first; B's worker still
    runs next, so one 1000-worker fleet cannot starve another conductor's."""
    budget = AgentBudget(read_free=lambda: 4, floor=0)
    for i in range(3):
        await budget.acquire(f"a-run-{i}", priority=PRIORITY_BACKGROUND, share="c-a")
    await budget.acquire("other", priority=PRIORITY_BACKGROUND)
    a_next = asyncio.create_task(budget.acquire("a-w", priority=PRIORITY_BACKGROUND, share="c-a"))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    b_next = asyncio.create_task(budget.acquire("b-w", priority=PRIORITY_BACKGROUND, share="c-b"))
    await async_wait_until(lambda: budget.state()["waiting"] == 2)
    budget.release("other")
    await finished(b_next, "b_next")
    assert not a_next.done()
    budget.release("a-run-0")
    await finished(a_next, "a_next")


def test_a_session_owning_a_ledger_is_a_conductor_and_its_worker_names_it():
    from work_ledger_helpers import CONDUCTOR, WORKER

    wl.ensure_conductor(CONDUCTOR, goal="g")
    item = wl.apply_conductor_action(
        CONDUCTOR, "create", title="t", acceptance={"kind": "human_approval"}
    )["item"].item_id
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    turn_class.forget()
    assert turn_class.classify_now(CONDUCTOR) == (PRIORITY_CONDUCTOR, CONDUCTOR)
    assert turn_class.classify_now(WORKER) == (None, CONDUCTOR)
    assert turn_class.classify_now("chat-9-plain") == (None, None)


def _origin_of(entries):
    from kiro_crew.call_origin import ORIGIN_ENV

    for entry in entries:
        for env in entry.get("env") or []:
            if env.get("name") == ORIGIN_ENV:
                return env.get("value")
    return ""


def test_a_ledger_owner_on_any_spec_is_a_conductor_to_the_mcp_queue():
    """The MCP call queue named a conductor by spec name only, so a conductor on
    another spec, or one whose session came back by session/load, queued as a worker."""
    from work_ledger_helpers import CONDUCTOR

    from kiro_crew.call_origin import stamp_session_origin
    from kiro_crew.mcp_caller import ORIGIN_CONDUCTOR
    from kiro_crew.start_priority import StartPriority

    wl.ensure_conductor(CONDUCTOR, goal="g")
    turn_class.forget()
    stub = [{"name": "kirocrew-core", "command": "x", "env": []}]
    out = asyncio.run(stamp_session_origin(stub, "kirocrew", StartPriority.BACKGROUND, CONDUCTOR))
    assert _origin_of(out) == ORIGIN_CONDUCTOR
    plain = asyncio.run(
        stamp_session_origin(stub, "kirocrew", StartPriority.BACKGROUND, "chat-9-plain")
    )
    assert _origin_of(plain) == ""


def test_both_session_starts_stamp_the_origin():
    from pathlib import Path

    import kiro_crew.acp.fabric_runtime_session_create as fabric_create
    import kiro_crew.acp.runtime_session_create as create
    import kiro_crew.acp.runtime_session_load as load

    for module in (create, load):
        assert "placed_pooled_servers(" in Path(module.__file__).read_text(encoding="utf-8")
    assert "stamp_session_origin(" in Path(fabric_create.__file__).read_text(encoding="utf-8")


def test_a_conductors_start_goes_to_the_peoples_engines():
    """A conductor's own turn ran 2.43 s against 0.96 s alone while 50 workers
    started: its session, resumed by a background wake, joined the engines
    the workers were connecting on. A conductor's start takes the person class."""
    from work_ledger_helpers import CONDUCTOR

    from kiro_crew import cpu_lane
    from kiro_crew.acp.mcp_start_wait import person_waits
    from kiro_crew.claims_fabric import _budget_claim
    from kiro_crew.start_priority import StartPriority

    wl.ensure_conductor(CONDUCTOR, goal="g")
    turn_class.forget()
    seen: list[object] = []

    async def run(key: str) -> None:
        async with _budget_claim(key, StartPriority.BACKGROUND) as start:
            seen.append((cpu_lane.PRIORITY.get(), start, person_waits(start)))

    asyncio.run(run(CONDUCTOR))
    asyncio.run(run("chat-9-plain"))
    # The start a session open goes on with: a conductor's is one a person waits on
    # (each Crew server answers its own handshake), any other background start not.
    fg, bg = StartPriority.FOREGROUND, StartPriority.BACKGROUND
    assert seen == [(fg, fg, True), (bg, bg, False)]


def test_holds_binding_reads_one_stat_of_the_binding_file():
    """Bound and unbound by the binding file alone: what the return gate's held-kind
    check asks (``session_handle_kas._held_kind``)."""
    from kiro_crew import session_ledger

    assert turn_class.holds_binding("r-9") is False
    path = wl.binding_path(session_ledger.ledger_key("r-9"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    assert turn_class.holds_binding("r-9") is True


@pytest.mark.parametrize(
    "error", [OSError("unreadable"), wl.WorkLedgerError("refused", code="invalid_key")]
)
def test_holds_binding_reads_an_unreadable_store_as_unbound(monkeypatch, error):
    def _refuse(_key):
        raise error

    monkeypatch.setattr(wl, "binding_path", _refuse)
    assert turn_class.holds_binding("r-9") is False


class _EvictedMeanwhile(dict):
    """A table whose oldest key another classify thread evicts just as this one reads
    it: two threads trimming at once, made deterministic."""

    def __iter__(self):
        first = next(super().__iter__())
        super().__delitem__(first)
        return iter([first])


def test_a_trim_raced_by_another_thread_still_answers(_floor_monkeypatch):
    full = _EvictedMeanwhile(
        {f"k{i}": (0.0, (None, None)) for i in range(turn_class._CACHE_MAX + 1)}
    )
    _floor_monkeypatch.setattr(turn_class, "_CACHE", full)
    assert turn_class.classify_now("dashboard:chat-1-1") == (None, None)
    assert len(full) <= turn_class._CACHE_MAX


def test_every_shipped_conductor_is_named_a_conductor_to_a_shared_server():
    from kiro_crew.call_origin import CONDUCTOR_AGENTS
    from kiro_crew.crew_mode import CONDUCTOR_TEMPLATES

    assert CONDUCTOR_TEMPLATES <= CONDUCTOR_AGENTS
