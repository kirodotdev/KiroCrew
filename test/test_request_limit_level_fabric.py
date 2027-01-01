"""Which prompt goes first at Kiro's request limit gate with the runtime fabric on.

The gate lets waiting prompts go in the order interactive, normal, background. A person's
message is interactive on every channel, the turn of a worker that a conductor dispatched
is background, and so are that worker's sub-agents. Every other turn is normal
(``kiro_crew.request_limit_level_fabric``). With the switch off each turn keeps the level
main gives it. ``test_request_limit_gate.py`` covers the gate's own order and pace.
"""

from __future__ import annotations

import asyncio
import random
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from channel_turn_fakes import FakeSessions, ScriptedProvider
from channel_turns_helpers import (  # noqa: F401 -- three autouse stubs of a channel turn
    _answer,
    _asker,
    _turns,
    governance_fixture,
    published_fixture,
    spooled_fixture,
)
from chat_runner_coverage_helpers import _complete, _drive, _runner_state, _slot
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions
from work_ledger_helpers import (  # noqa: F401 -- _isolated_home is an autouse data-home pin
    CONDUCTOR,
    WORKER,
    _isolated_home,
    _new_item,
)

from kiro_crew import agent_budget, claims_fabric, turn_class
from kiro_crew import work_ledger as wl
from kiro_crew.acp import request_limit_gate as rlg
from kiro_crew.agent_budget import PRIORITY_CONDUCTOR, AgentBudget
from kiro_crew.dashboard.chat_turn import request_limit_notice as notice
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY
from kiro_crew.execution_context import execution_for_store
from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY, HUMAN_TURN_META_KEY
from kiro_crew.start_priority import StartPriority
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.usefixtures("budget_reads_planted_memory", "close_subagent_managers")

FIRST, MIDDLE, LAST = rlg.PRIORITY_INTERACTIVE, rlg.PRIORITY_NORMAL, rlg.PRIORITY_BACKGROUND
PERSON, AUTOMATION = StartPriority.FOREGROUND, StartPriority.BACKGROUND
CHAT, CONDUCTOR_CHAT, WORKER_CHAT = (
    "dashboard:chat-9-plain",
    f"dashboard:{CONDUCTOR}",
    f"dashboard:{WORKER}",
)
SLACK, CRON = "slack:1700000000.000100", "cron:nightly"


class _Gate(rlg.RequestLimitGate):
    """The real gate on a stepped clock, which notes the level each prompt asks with."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.levels: list[int] = []
        super().__init__(
            clock=lambda: self.now,
            wall=lambda: self.now,
            rng=random.Random(5),
            enabled=lambda: True,
        )

    async def admit(self, owner: object, backend: str, priority: int | None = None) -> rlg.Ticket:
        self.levels.append(rlg.current_priority())
        return await super().admit(owner, backend, priority)

    async def step(self, secs: float) -> None:
        """Move the clock, and let every waiter read the state at its new time."""
        self.now += secs
        self.poke()
        for _ in range(6):
            await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def gate():
    installed = _Gate()
    rlg.install(installed)
    yield installed
    rlg.uninstall()


@pytest.fixture(autouse=True)
def _roomy_budget(monkeypatch):
    """Room for every turn, so the gate is the one place a prompt waits."""
    budget = AgentBudget(read_free=lambda: 4096, floor=0)
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(claims_fabric, "AGENT_BUDGET", budget)


@pytest.fixture(autouse=True)
def _dispatched(request):
    """``WORKER`` is bound to an item of ``CONDUCTOR``'s ledger, as a dispatch binds it."""
    request.getfixturevalue("_isolated_home")  # the ledger goes in this test's own home
    _bind(WORKER)
    yield
    turn_class.forget()


def _bind(worker: str) -> None:
    item = _new_item(title=worker)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=worker)
    turn_class.forget()


async def _prompt() -> None:
    """Send one prompt, as the session handle does: ask the gate first."""
    (await rlg.admit(object(), "kas")).release()


async def _turn(key: str, start: StartPriority, body: Any = _prompt) -> None:
    """One turn, as every channel runs it: claim the session, run *body*, give it back."""
    async with claims_fabric._budget_claim(key, start, cold_start=lambda: False):
        pass  # a claim that succeeds is held until the turn's release
    try:
        await body()
    finally:
        claims_fabric.end_turn_claim(asyncio.current_task(), key)


# ── The rule ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("person", "work", "level"),
    [
        (True, (None, None), FIRST),
        (True, (None, CONDUCTOR), FIRST),
        (True, (PRIORITY_CONDUCTOR, CONDUCTOR), FIRST),
        (False, (None, CONDUCTOR), LAST),
        (False, (PRIORITY_CONDUCTOR, CONDUCTOR), MIDDLE),
        (False, (None, None), MIDDLE),
    ],
)
def test_the_rule(person, work, level):
    from kiro_crew.request_limit_level_fabric import level_for

    assert level_for(person, work) == level


# ── A session claim sets its turn's level, on every channel ───────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "key",
    [SLACK, "discord:agentA:direct:userA", "telegram:agentA:direct:userA", CHAT, WORKER_CHAT],
)
async def test_a_persons_message_goes_first_on_every_channel(gate, key):
    await _turn(key, PERSON)
    assert gate.levels == [FIRST]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    ("key", "level"),
    [
        (WORKER_CHAT, LAST),
        (CONDUCTOR_CHAT, MIDDLE),
        (CRON, MIDDLE),
        (CHAT, MIDDLE),
        (SLACK, MIDDLE),
    ],
)
async def test_a_turn_nobody_typed_goes_last_only_in_a_workers_chat(gate, key, level):
    await _turn(key, AUTOMATION)
    assert gate.levels == [level]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_each_turn_of_one_task_has_its_own_level(gate):
    """A channel's queue drain runs one turn after another in the same task."""
    for key, start in (
        (SLACK, PERSON),
        (SLACK, AUTOMATION),
        (WORKER_CHAT, AUTOMATION),
        (CHAT, AUTOMATION),
        (SLACK, PERSON),
    ):
        await _turn(key, start)
    assert gate.levels == [FIRST, MIDDLE, LAST, MIDDLE, FIRST]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    ("key", "start", "level"), [(SLACK, PERSON, FIRST), (WORKER_CHAT, AUTOMATION, LAST)]
)
async def test_a_helpers_claim_inside_a_turn_leaves_the_turns_level(gate, key, start, level):
    async def helper_then_prompt() -> None:
        await _turn("_bg", AUTOMATION)
        await _prompt()

    await _turn(key, start, helper_then_prompt)
    assert gate.levels[-1] == level


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_task_a_workers_turn_starts_does_not_wait_behind_the_workers(gate):
    """A risk check or a title runs in a task of its own, and the worker can wait for it."""

    async def start_helper() -> None:
        await await_until(asyncio.ensure_future(_prompt()), what="the helper's prompt")

    await _turn(WORKER_CHAT, AUTOMATION, start_helper)
    assert gate.levels == [MIDDLE]


@pytest.mark.parametrize(
    ("key", "start", "on"),
    [
        ("weixin:agentA:direct:userA", PERSON, FIRST),
        ("weixin:agentA:direct:userA", AUTOMATION, MIDDLE),
    ],
)
def test_a_channels_own_turn_meets_the_gate_at_its_claims_level(
    gate, fabric_off_and_on, key, start, on
):
    """The whole channel turn: its session claim is the real one, its prompt asks the gate."""
    _answer(_turns(_ClaimedSessions(_Engine())), asker=_asker(key, start_priority=start))
    assert gate.levels == [on if fabric_off_and_on else MIDDLE]


class _Engine(ScriptedProvider):
    """An engine whose every prompt asks the gate first, as the session handle does."""

    async def stream(self, message: str) -> Any:
        await _prompt()
        async for event in super().stream(message):
            yield event


class _ClaimedSessions(FakeSessions):
    async def get_or_create(self, key: str, *, start_priority: Any = None, **kw: Any) -> Any:
        async with claims_fabric._budget_claim(key, start_priority, cold_start=lambda: False):
            return await super().get_or_create(key, start_priority=start_priority, **kw)


# ── A dashboard turn: the message it belongs to ───────────────────────────


def _row(role: str, **meta: Any) -> dict:
    return {"role": role, "content": "words", "meta": meta}


TYPED = _row("user", **{HUMAN_TURN_META_KEY: True})
FROM_SLACK = _row("user", **{CHANNEL_ORIGIN_META_KEY: True})
CARD_ANSWER = _row("user", **{DECISION_CARD_ID_META_KEY: "card-1"})
FROM_CONDUCTOR = _row("user")
FROM_CRON = _row("inject", injectKind="cron")
CUT = [_row("assistant"), _row("error"), _row("inject", injectKind="recovery")]
#: What a hand-edited transcript may hold: a kind, or a whole meta, of another type.
ODD_KINDS = [_row("assistant", kind=["compaction"]), _row("inject", injectKind={"cron": 1})]
ODD_META = {"role": "user", "content": "words", "meta": "human"}
TYPES = {"_directive_user_origin": True}
GOES_ON = {"_synthetic_recovery_turn": True}
ROWLESS = {"_current_replay_message": None}
RESUME_ALL = {**TYPES, **GOES_ON, "_turn_start_background": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "start", "facts", "rows", "off", "on"),
    [
        pytest.param(CHAT, PERSON, TYPES, [TYPED], FIRST, FIRST, id="typed"),
        pytest.param(WORKER_CHAT, PERSON, TYPES, [TYPED], FIRST, FIRST, id="typed-to-a-worker"),
        pytest.param(CHAT, AUTOMATION, {}, [CARD_ANSWER], MIDDLE, FIRST, id="card-answered"),
        pytest.param(CHAT, AUTOMATION, {}, [FROM_CONDUCTOR], MIDDLE, MIDDLE, id="an-apps-words"),
        pytest.param(CHAT, AUTOMATION, {}, [TYPED, FROM_CRON], MIDDLE, MIDDLE, id="a-cron"),
        pytest.param(CHAT, AUTOMATION, ROWLESS, [TYPED], MIDDLE, MIDDLE, id="no-row-of-its-own"),
        pytest.param(WORKER_CHAT, AUTOMATION, {}, [FROM_CONDUCTOR], MIDDLE, LAST, id="a-worker"),
        # Nobody typed these: the gateway goes on with a turn that was cut.
        pytest.param(CHAT, AUTOMATION, GOES_ON, [TYPED, *CUT], MIDDLE, FIRST, id="cut-typed"),
        pytest.param(CHAT, AUTOMATION, GOES_ON, [FROM_SLACK, *CUT], MIDDLE, FIRST, id="cut-slack"),
        pytest.param(CHAT, AUTOMATION, GOES_ON, [CARD_ANSWER, *CUT], MIDDLE, FIRST, id="cut-card"),
        pytest.param(
            CHAT, AUTOMATION, GOES_ON, [TYPED, FROM_CRON, *CUT], MIDDLE, MIDDLE, id="cut-cron"
        ),
        pytest.param(
            WORKER_CHAT, AUTOMATION, GOES_ON, [FROM_CONDUCTOR, *CUT], MIDDLE, LAST, id="cut-worker"
        ),
        pytest.param(
            WORKER_CHAT, AUTOMATION, GOES_ON, [TYPED, *CUT], MIDDLE, FIRST, id="cut-typed-to-worker"
        ),
        pytest.param(CHAT, AUTOMATION, GOES_ON, CUT, MIDDLE, MIDDLE, id="cut-opener-not-loaded"),
        pytest.param(
            CHAT, AUTOMATION, GOES_ON, [TYPED, *ODD_KINDS, *CUT], MIDDLE, FIRST, id="cut-odd-kinds"
        ),
        pytest.param(
            CHAT, AUTOMATION, GOES_ON, [ODD_META, *CUT], MIDDLE, MIDDLE, id="cut-odd-meta"
        ),
        # One press for hundreds of chats: each goes on at its own message's level.
        pytest.param(CHAT, AUTOMATION, RESUME_ALL, [TYPED, *CUT], FIRST, FIRST, id="all-typed"),
        pytest.param(
            WORKER_CHAT,
            AUTOMATION,
            RESUME_ALL,
            [FROM_CONDUCTOR, *CUT],
            FIRST,
            LAST,
            id="all-worker",
        ),
    ],
)
async def test_a_dashboard_turn_has_the_level_of_the_message_it_belongs_to(
    gate, fabric_off_and_on, key, start, facts, rows, off, on
):
    slot = _slot(key.partition(":")[2])
    slot.messages.extend(rows)
    turn: Any = SimpleNamespace(
        slot=slot,
        _prompt_depth=0,
        _turn_emitted=False,
        _directive_user_origin=False,
        _turn_start_background=False,
        _synthetic_recovery_turn=False,
        _current_replay_message=rows[-1],
    )
    vars(turn).update(facts)

    async def stream() -> None:
        binding = notice._bind_request_limit(turn)
        await _prompt()
        notice._unbind_request_limit(binding)

    await _turn(key, start, stream)
    assert gate.levels == [on if fabric_off_and_on else off]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat", "typed", "off", "on"),
    [("chat-9-plain", True, FIRST, FIRST), (WORKER, False, MIDDLE, LAST)],
)
async def test_a_whole_dashboard_turn_reaches_the_gate_at_its_level(
    gate, fabric_off_and_on, tmp_path, chat, typed, off, on
):
    from kiro_crew.dashboard import chat_runner

    state, client = _runner_state(tmp_path)

    async def claim(key: str, *, start_priority: Any = AUTOMATION, **_kw: Any) -> Any:
        async with claims_fabric._budget_claim(key, start_priority, cold_start=lambda: False):
            return client, True, False

    async def stream(*_args: Any, **_kw: Any) -> Any:
        await _prompt()
        yield _complete()

    state.sessions.get_or_create = claim
    client.stream = MagicMock(side_effect=stream)
    slot = _slot(chat)
    if typed:
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "hello", _directive_user_origin=True)
    else:
        await _drive(state, slot, "hello")
    assert gate.levels[:1] == [on if fabric_off_and_on else off]


# ── A sub-agent: the chat it works for ────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("facts", "on"),
    [
        pytest.param({"parent_session_key": CHAT}, MIDDLE, id="a-persons-chat"),
        pytest.param({"parent_session_key": SLACK}, MIDDLE, id="a-slack-thread"),
        pytest.param({"parent_session_key": CONDUCTOR_CHAT}, MIDDLE, id="a-conductor"),
        pytest.param({"parent_session_key": CRON}, MIDDLE, id="a-cron"),
        pytest.param({}, MIDDLE, id="no-chat"),
        pytest.param({"parent_session_key": WORKER_CHAT}, LAST, id="a-worker"),
        pytest.param(
            {"parent_session_key": WORKER_CHAT, "person_child": True},
            MIDDLE,
            id="asked-for-in-a-workers-chat",
        ),
        pytest.param(
            {"parent_session_key": "subagent:above", "root_session_key": WORKER_CHAT},
            LAST,
            id="a-workers-sub-agents-own",
        ),
        pytest.param(
            {"parent_session_key": "subagent:above", "root_session_key": CHAT},
            MIDDLE,
            id="a-chats-sub-agents-own",
        ),
    ],
)
async def test_a_sub_agent_has_the_level_of_the_chat_it_works_for(
    gate, fabric_off_and_on, facts, on
):
    _info, run = _sub_agent(facts)
    await await_until(run, what="the run ends")
    assert gate.levels == [on if fabric_off_and_on else LAST]


def _sub_agent(facts: dict) -> tuple[SubagentInfo, asyncio.Future[None]]:
    """A sub-agent's run on a process of its own, whose session claim is the real one."""
    sessions = _mock_sessions()
    provider = sessions.get_or_create.return_value[0]

    async def claim(key: str, **_kw: Any) -> Any:
        async with claims_fabric._budget_claim(key, AUTOMATION, cold_start=lambda: False):
            return provider, True, False

    async def stream(*_args: Any, **_kw: Any) -> Any:
        await _prompt()
        return
        yield

    sessions.get_or_create = claim
    provider.stream = MagicMock(side_effect=stream)
    manager = SubagentManager(sessions=sessions, ctx_builder=_mock_ctx_builder_auto_spawn())
    info = SubagentInfo(
        execution_context=execution_for_store(""), id="run-1", task="t", agent="", **facts
    )
    manager._log_spawned(info)
    return info, asyncio.ensure_future(manager._run(info))


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("parent", [CHAT, WORKER_CHAT])
async def test_a_sub_agents_wait_at_the_gate_still_stops_its_start_clock(gate, parent):
    """Its own session claim leaves in place what the run asked the gate to report."""
    gate.note_throttle()
    info, run = _sub_agent({"parent_session_key": parent})
    await async_wait_until(lambda: info._request_limit_waiting or run.done())
    assert info._request_limit_waiting is True
    await gate.step(gate.cool_remaining() + 1.0)
    await await_until(run, what="the run ends")
    assert info._request_limit_waiting is False


# ── What the gate does with them ──────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_people_go_first_and_the_workers_that_came_first_go_last(gate):
    workers = [f"chat-{n}-w" for n in range(20, 26)]
    for name in workers:
        _bind(name)
    gate.note_throttle()
    sent: list[str] = []

    async def turn(key: str, start: StartPriority) -> None:
        async def prompt() -> None:
            ticket = await rlg.admit(object(), "kas")
            sent.append(key)
            ticket.release()

        await _turn(key, start, prompt)

    fleet = [asyncio.ensure_future(turn(f"dashboard:{name}", AUTOMATION)) for name in workers]
    await async_wait_until(lambda: gate.snapshot()["waiting"]["background"] == len(workers))
    cron = asyncio.ensure_future(turn(CRON, AUTOMATION))
    await async_wait_until(lambda: gate.snapshot()["waiting"]["normal"] == 1)
    person = asyncio.ensure_future(turn(SLACK, PERSON))
    await async_wait_until(lambda: gate.snapshot()["waiting"]["interactive"] == 1)

    everyone = [*fleet, cron, person]
    while not all(task.done() for task in everyone):
        await gate.step(0.5)
        assert gate.now < 1060.0, gate.snapshot()
    assert sent[:2] == [SLACK, CRON]
    assert sorted(sent[2:]) == sorted(f"dashboard:{name}" for name in workers)


@pytest.mark.asyncio
async def test_workers_that_go_last_still_all_go_while_people_talk(gate):
    """A person writes every 4 s and the answers alone fill the cap the gate learned.
    Every worker still goes: the cap grows for as long as it holds work back."""
    gate.note_throttle()  # with nothing in flight the gate learns its lowest cap
    answers: list[tuple[float, rlg.Ticket]] = []
    sent: list[int] = []

    async def prompt(level: int) -> None:
        ticket = await gate.admit(object(), "kas", level)
        sent.append(level)
        answers.append((gate.now + 12.0, ticket))

    workers = [asyncio.ensure_future(prompt(LAST)) for _ in range(60)]
    people: list[asyncio.Future[None]] = []
    while sent.count(LAST) < len(workers):
        if len(people) * 4.0 <= gate.now - 1000.0:
            people.append(asyncio.ensure_future(prompt(FIRST)))
        await gate.step(0.5)
        for answer in [done for done in answers if done[0] <= gate.now]:
            answers.remove(answer)
            answer[1].release()
        assert gate.now < 1120.0, gate.snapshot()
    await gate.step(30.0)  # past any cool-down: a person's last message goes too
    await await_until(asyncio.gather(*workers, *people), what="every prompt goes")
