"""A chat's early start and its first turn open one session, and the line counts them once.

Both claim the chat's place in the agent budget (``claims_fabric``). A worker's early start
takes a free place and never waits for one: with every place taken, the session is the first
turn's to open. One that has its place and finds the chat's turn claiming the session leaves
it too, and a turn that claims later joins it. What a person is about to wait on, a new chat's
early start and the focused chat's, waits in the line for its place. A person's turn does not
join a worker's early start, with the fabric on or off (``test_session_get_or_create``).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from eager_spawn_helpers import (  # noqa: F401 -- the fixtures run by being here
    _bindings,
    _fresh_eager_spawn_sem,
    _isolate_armed_registry,
    _mock_state,
    _native_resume_cfg,
    _pin_prewarm_allowance,
    _prime,
)
from session_helpers import _mock_provider_factory, cfg_fixture  # noqa: F401 -- used by name

from kiro_crew import agent_budget, claims_fabric, turn_class
from kiro_crew.agent_budget import (
    EVERY_SERVER_WEIGHT,
    PERSON_OVERDRAFT,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX
from kiro_crew.dashboard import chat_eager_spawn_fabric, chat_runner
from kiro_crew.dashboard.chat_runner import _eager_spawn
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.fabric_engine_capacity import MIN_SLOTS, ThrottleKey
from kiro_crew.messaging.link import canonical_key
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")

FG, BG = StartPriority.FOREGROUND, StartPriority.BACKGROUND
#: Who holds the budget's one place.
OTHER = "dashboard:other"


@pytest.fixture
def budget(monkeypatch: pytest.MonkeyPatch) -> AgentBudget:
    """The gateway's budget, one place wide, and that place taken."""
    planted = AgentBudget(
        read_free=lambda: 1000,
        read_machine=lambda: 1,
        floor=0,
        clock=lambda: 1000.0,
        cap_enabled=lambda: False,
        memory_lifted=lambda: False,
        engine_shares=lambda: True,
    )
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", planted)
    monkeypatch.setattr(claims_fabric, "AGENT_BUDGET", planted)
    planted.take_now(OTHER)
    return planted


class _Chat:
    """A worker's chat over the real session manager, and the sessions its engine was asked for."""

    def __init__(self, cfg: Any) -> None:
        self.opened: list[Any] = []
        #: Set: the sessions asked for have opened.
        self.engine = asyncio.Event()
        #: The sessions whose shared engine died while they opened (:meth:`engine_dies`).
        self.lost: list[Any] = []
        #: Set: the account check every claim makes after it has its place has ended. A turn
        #: made that check before it claimed, so it passes an early start that waits here.
        self.checked = asyncio.Event()
        #: Set: a start that was cancelled has cleaned up.
        self.unwound = asyncio.Event()
        made = _mock_provider_factory()

        def factory(session_key: Any = None, agent: Any = None, channel_id: Any = None, **kw: Any):
            provider = made(session_key, agent, channel_id, **kw)

            async def start() -> None:
                self.opened.append(provider)
                try:
                    await self.engine.wait()
                except asyncio.CancelledError:
                    await self.unwound.wait()
                    raise
                if provider in self.lost:
                    died = RuntimeError("the shared engine died")
                    setattr(died, claims_fabric.SHARED_ENGINE_DIED, True)
                    raise died

            provider.start = start
            return provider

        self.sessions = SessionManager(cfg, provider_factory=factory)
        self.sessions.identity_check_before_acquire = self.checked.wait
        self.slot = _ChatSlot("worker")
        self.state = _mock_state(self.slot)
        self.state.sessions = self.sessions
        self.key = effective_session_key(self.slot)
        self.tasks: list[asyncio.Task[Any]] = []

    def early_start(self, **how: Any) -> asyncio.Task[Any]:
        self.tasks.append(asyncio.create_task(_eager_spawn(self.state, self.slot, **how)))
        return self.tasks[-1]

    def claim(self, **how: Any) -> asyncio.Task[Any]:
        self.tasks.append(asyncio.create_task(self.sessions.get_or_create(self.key, **how)))
        return self.tasks[-1]

    def turn(self, priority: StartPriority = BG) -> asyncio.Task[Any]:
        """The claim the chat's first message makes."""
        return self.claim(start_priority=priority, identity_checked=True)

    def turn_joined(self) -> bool:
        """Whether a turn waits for the early start to open the session."""
        start = self.sessions._allocation_state.speculative_starts.get(self.key)
        return start is not None and start[0].claims_waiting > 0

    def engine_dies(self) -> None:
        """The engine the sessions are opening on dies; the next ones open on another."""
        self.lost = list(self.opened)
        self.engine.set()
        self.engine.clear()


@pytest_asyncio.fixture
async def chat(cfg, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
    monkeypatch.setattr(chat_eager_spawn_fabric, "_SEM", None)
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
    ):
        made = _Chat(cfg)
        yield made
        made.unwound.set()
        for task in made.tasks:
            task.cancel()
        await asyncio.gather(*made.tasks, return_exceptions=True)
        await made.sessions.close_all()


def _waiting(budget: AgentBudget) -> int:
    return budget.state()["waiting"]


def _claims(budget: AgentBudget, key: str) -> int:
    return budget._held[key].claims if budget.holds(key) else 0


class _EveryServer:
    """The price of a claim that keeps every server."""

    floor = EVERY_SERVER_WEIGHT

    def __call__(self) -> bool:
        return False


def _nobody_waits(budget: AgentBudget) -> None:
    budget.end_claim(OTHER)


def _another_harness_is_throttled(budget: AgentBudget) -> Any:
    _prime(True)  # so the worker's own harness is known
    theirs = ThrottleKey(backend=ACP_BACKEND_CODEX)
    budget.bind_throttle(OTHER, theirs)
    budget.note_throttle(key=OTHER)
    budget.end_claim(OTHER)
    return budget.acquire("dashboard:throttled", throttle=theirs)


def _a_heavy_claim_waits(budget: AgentBudget) -> Any:
    """Half the places are taken, which is as far as heavy claims may fill them."""
    budget._read_free = budget._read_machine = lambda: 2 * MIN_SLOTS
    for n in range(MIN_SLOTS - 1):
        budget.take_now(f"dashboard:w{n}")
    return budget.acquire("dashboard:heavy", own_engine=_EveryServer())


async def _fill_past_the_budget(budget: AgentBudget) -> None:
    """Take every place a person's turn may take over the full budget."""
    for n in range(PERSON_OVERDRAFT):
        await finished(budget.acquire(f"dashboard:p{n}", priority=PRIORITY_PERSON), "a place")


@pytest.mark.asyncio
async def test_with_every_place_taken_the_first_turn_opens_the_only_session(budget, chat):
    early = chat.early_start()
    await async_wait_until(lambda: early.done() or _waiting(budget))
    turn = chat.turn()
    await async_wait_until(lambda: budget.waits.on(chat.key))
    assert chat.opened == [] and not turn.done()

    budget.end_claim(OTHER)
    await async_wait_until(lambda: chat.opened)
    chat.checked.set()
    await async_wait_until(lambda: early.done() or len(chat.opened) > 1)
    chat.engine.set()
    provider, is_new, _ = await finished(turn, "the first turn")
    chat.sessions.release(chat.key)
    await finished(early, "the early start")

    assert chat.opened == [provider] and is_new
    assert not budget.holds(chat.key)


@pytest.mark.asyncio
async def test_an_early_start_with_no_place_leaves_quietly(budget, chat, caplog):
    """Nothing of it stays in the line, and nothing counts as a start that failed."""
    ended: list[Exception | None] = []
    with caplog.at_level(logging.INFO, logger="kiro_crew"):
        await finished(chat.early_start(on_ended=ended.append), "the early start")

    assert chat.opened == [] and ended == [None]
    assert _waiting(budget) == 0 and budget.waits.on(chat.key) == ""
    assert not budget.holds(chat.key)
    assert chat.slot._eager_spawn_failures == 0 and not chat.slot._eager_spawn_retry_at
    said = [r for r in caplog.records if r.name == chat_runner.logger.name]
    assert said and all(r.levelno < logging.WARNING for r in said)
    assert not [r for r in caplog.records if r.name == agent_budget.logger.name]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "line", [_nobody_waits, _another_harness_is_throttled, _a_heavy_claim_waits]
)
async def test_a_chat_with_no_message_yet_opens_early_while_there_is_room(budget, chat, line):
    """Also past someone who waits for something else than a place."""
    other = line(budget)
    if other is not None:
        chat.tasks.append(asyncio.create_task(other))
        await async_wait_until(lambda: _waiting(budget))
    chat.checked.set()
    chat.engine.set()
    await finished(chat.early_start(), "the early start")

    assert chat.opened == [chat.sessions.get_provider(chat.key)]
    assert not budget.holds(chat.key)  # an idle session takes no place


@pytest.mark.asyncio
async def test_a_conductors_chat_opens_early_past_a_worker_the_learned_cap_holds(
    budget, chat, monkeypatch
):
    """Places are free, and the cap never holds a conductor's own chat."""

    def classify_now(key: str, **_: Any) -> tuple[int | None, str | None]:
        return (PRIORITY_CONDUCTOR, "c") if key == canonical_key(chat.key) else (None, "c")

    monkeypatch.setattr(turn_class, "classify_now", classify_now)
    budget._read_free = budget._read_machine = lambda: 2 * MIN_SLOTS
    monkeypatch.setattr(budget, "_cap_on", lambda: True)
    for n in range(MIN_SLOTS - 1):
        await finished(budget.acquire(f"dashboard:w{n}"), "a worker's place")
    budget.note_throttle(key="dashboard:w0", per_account=True)
    chat.tasks.append(asyncio.create_task(budget.acquire("dashboard:late")))
    await async_wait_until(lambda: _waiting(budget))
    assert budget.learned_cap is not None
    chat.checked.set()
    chat.engine.set()
    await finished(chat.early_start(), "the early start")

    assert chat.opened == [chat.sessions.get_provider(chat.key)]
    assert _waiting(budget) == 1  # the worker still waits


@pytest.mark.asyncio
async def test_a_turn_joins_the_early_start_that_is_opening_the_session(budget, chat):
    budget.end_claim(OTHER)
    chat.checked.set()
    early = chat.early_start()
    await async_wait_until(lambda: chat.opened)
    turn = chat.turn()
    await async_wait_until(lambda: len(chat.opened) > 1 or chat.turn_joined())
    chat.engine.set()
    provider, is_new, _ = await finished(turn, "the first turn")
    await finished(early, "the early start")

    assert chat.opened == [provider] and is_new


@pytest.mark.asyncio
@pytest.mark.parametrize("lock_is_busy", [False, True])
async def test_a_turn_that_claims_right_after_the_early_starts_look_joins_it(
    budget, chat, monkeypatch, lock_is_busy
):
    """No other task runs between that look and the announcement the turn joins, or the
    early start waits there for the registry's lock, ahead of the turn."""
    look, turns = claims_fabric._turn_claims, []

    def turn_follows(key: str) -> bool:
        turns.append(chat.turn())  # its claim is made once the early start waits
        return look(key)

    monkeypatch.setattr(claims_fabric, "_turn_claims", turn_follows)
    budget.end_claim(OTHER)
    chat.checked.set()
    async with chat.sessions._allocation_boundary()._lock if lock_is_busy else nullcontext():
        early = chat.early_start()
        await async_wait_until(lambda: _claims(budget, chat.key) == 2)
    await async_wait_until(lambda: len(chat.opened) > 1 or chat.turn_joined())
    chat.engine.set()
    provider, is_new, _ = await finished(turns[0], "the first turn")
    await finished(early, "the early start")

    assert chat.opened == [provider] and is_new


@pytest.mark.asyncio
async def test_an_early_start_leaves_the_session_to_the_turn_that_passed_it(budget, chat):
    """It had its place at once; the turn claimed while it was in the account check."""
    budget.end_claim(OTHER)
    early = chat.early_start()
    await async_wait_until(lambda: budget.holds(chat.key))
    turn = chat.turn()
    await async_wait_until(lambda: chat.opened)
    chat.checked.set()
    await async_wait_until(lambda: early.done() or len(chat.opened) > 1)
    assert len(chat.opened) == 1 and _claims(budget, chat.key) == 1  # both the turn's
    chat.engine.set()
    provider, is_new, _ = await finished(turn, "the first turn")
    await finished(early, "the early start")

    assert chat.opened == [provider] and is_new
    assert chat.slot._eager_spawn_failures == 0


@pytest.mark.asyncio
async def test_an_early_start_whose_engine_died_leaves_the_session_to_the_turn(budget, chat):
    """The turn had joined it. Both start again on another engine, and the turn is first."""
    budget.end_claim(OTHER)
    chat.checked.set()
    early = chat.early_start()
    await async_wait_until(lambda: chat.opened)
    turn = chat.turn()
    await async_wait_until(chat.turn_joined)
    chat.checked.clear()
    chat.engine_dies()
    await async_wait_until(lambda: len(chat.opened) == 2)
    chat.checked.set()
    await async_wait_until(lambda: early.done() or len(chat.opened) > 2)
    chat.engine.set()
    provider, is_new, _ = await finished(turn, "the first turn")
    await finished(early, "the early start")

    assert chat.opened[1:] == [provider] and is_new
    assert chat.slot._eager_spawn_failures == 0


@pytest.mark.asyncio
async def test_a_start_that_replaced_another_does_not_take_it_for_a_turn(budget, chat):
    """A new agent pick cancels the chat's early start and makes the next one, which opens
    its session while the cancelled one still cleans up and holds its claim."""
    budget.end_claim(OTHER)
    chat.checked.set()
    replaced = chat.early_start()
    await async_wait_until(lambda: chat.opened)
    replaced.cancel()
    early = chat.early_start()
    await async_wait_until(lambda: early.done() or len(chat.opened) > 1)
    assert not replaced.done() and not early.done()
    chat.engine.set()
    await finished(early, "the early start")

    assert chat.sessions.get_provider(chat.key) is chat.opened[1]


@pytest.mark.asyncio
async def test_a_claim_left_by_a_task_that_ended_is_no_turns(budget, chat):
    async def leave_a_claim() -> None:
        claims_fabric._took(asyncio.current_task(), chat.key, 1)

    gone = asyncio.create_task(leave_a_claim())
    await finished(gone, "the task")
    budget.end_claim(OTHER)
    chat.checked.set()
    chat.engine.set()
    await finished(chat.early_start(), "the early start")

    assert claims_fabric._TAKEN[gone] and len(chat.opened) == 1


@pytest.mark.asyncio
async def test_a_persons_new_chat_opens_early_with_every_place_taken(budget, chat):
    chat.checked.set()
    chat.engine.set()
    await finished(chat.early_start(start_priority=FG), "the early start")

    assert chat.opened == [chat.sessions.get_provider(chat.key)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "how",
    [
        pytest.param({"start_priority": FG}, id="a-persons-new-chat"),
        pytest.param({"allow_resume": True, "focus_resume": True}, id="the-focused-chat"),
    ],
)
async def test_an_early_start_a_person_is_about_to_wait_on_keeps_its_place_in_line(
    budget, chat, how, monkeypatch
):
    await _fill_past_the_budget(budget)
    monkeypatch.setattr(chat.sessions, "resumable_hint", lambda _key: True)
    early = chat.early_start(**how)
    await async_wait_until(lambda: early.done() or _waiting(budget))

    assert not early.done() and budget.waits.on(chat.key)


@pytest.mark.asyncio
async def test_a_persons_early_start_and_turn_that_waited_together_open_one_session(budget, chat):
    """Both stand in the line, so the place that opens lets both through in one pass."""
    await _fill_past_the_budget(budget)
    early = chat.early_start(start_priority=FG)
    await async_wait_until(lambda: len(budget._waiters) == 1)
    turn = chat.turn(FG)
    await async_wait_until(lambda: len(budget._waiters) == 2)
    budget.end_claim("dashboard:p0")
    await async_wait_until(lambda: chat.opened)
    chat.checked.set()
    await async_wait_until(lambda: early.done() or len(chat.opened) > 1)
    chat.engine.set()
    provider, _, _ = await finished(turn, "the first turn")

    assert chat.opened == [provider]


@pytest.mark.asyncio
async def test_a_speculative_claim_that_is_no_early_start_waits_as_any_other(budget, chat):
    """A compaction's restart and a Run click: no turn of the chat would open it instead."""
    chat.checked.set()
    chat.engine.set()
    first = chat.claim(speculative=True)
    await async_wait_until(lambda: first.done() or _waiting(budget))
    assert not first.done()
    budget.end_claim(OTHER)
    provider, _, _ = await finished(first, "the claim that waited for a place")

    again = chat.claim(speculative=True)  # while the session has a holder
    await async_wait_until(lambda: again.done() or _claims(budget, chat.key) == 2)
    chat.sessions.release(chat.key)
    assert (await finished(again, "the claim that waited for the session"))[0] is provider


@pytest.mark.asyncio
async def test_a_chat_counts_once_in_the_line_and_leaves_nothing_there(budget, chat, caplog):
    """Its early start and its turn both wait; the chat is closed, or the turn stopped."""
    await _fill_past_the_budget(budget)
    with caplog.at_level(logging.INFO, logger="kiro_crew.agent_budget"):
        early = chat.early_start(start_priority=FG)
        await async_wait_until(lambda: len(budget._waiters) == 1)
        turn = chat.turn(FG)
        await async_wait_until(lambda: len(budget._waiters) == 2)
        budget._recheck(asyncio.get_running_loop())
    lines = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.agent_budget"]
    assert _waiting(budget) == budget.report()["waiting"] == 1
    assert len(lines) == 3 and all("1 waiting" in line for line in lines)

    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    assert _waiting(budget) == 1 and budget.is_person(chat.key)  # the early start still waits
    early.cancel()
    await asyncio.gather(early, return_exceptions=True)
    assert _waiting(budget) == 0 and budget._waiters == []
    assert budget.waits.on(chat.key) == "" and not budget.is_person(chat.key)


@pytest.mark.asyncio
async def test_a_budget_claim_that_may_not_wait_is_refused_and_leaves_no_mark(budget):
    class NoPlace(Exception):
        pass

    with pytest.raises(NoPlace):
        await budget.acquire("dashboard:w", share="dashboard:lead", or_raise=NoPlace())
    assert budget._waiters == [] and budget._share_of == {} and not budget.holds("dashboard:w")

    waiter = asyncio.create_task(budget.acquire("dashboard:w", share="dashboard:lead"))
    await async_wait_until(lambda: _waiting(budget) == 1)
    with pytest.raises(NoPlace):
        await budget.acquire("dashboard:w", share="dashboard:lead", or_raise=NoPlace())
    assert budget._share_of == {"dashboard:w": "dashboard:lead"}  # the one that waits has it

    budget.end_claim(OTHER)
    await finished(waiter, "the claim that waited")
    await finished(budget.acquire("dashboard:w", or_raise=NoPlace()), "a claim on a held place")
    assert _claims(budget, "dashboard:w") == 2
    persons = budget.acquire("dashboard:p", priority=PRIORITY_PERSON, or_raise=NoPlace())
    await finished(persons, "a person's claim, which goes over the full budget")
    assert budget.holds("dashboard:p")
