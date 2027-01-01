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
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from channel_turn_fakes import FakeSessions, ScriptedProvider
from channel_turns_helpers import (  # noqa: F401 -- three autouse stubs of a channel turn
    _answer,
    _asker,
    _turns,
    governance_fixture,
    published_fixture,
    spooled_fixture,
)
from chat_runner_coverage_helpers import _complete, _runner_state, _slot
from crew_pause_store import isolate_pause_store
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions
from test_chat_resume_all import _cut_long_turn
from work_ledger_helpers import (  # noqa: F401 -- _isolated_home is an autouse data-home pin
    CONDUCTOR,
    WORKER,
    _isolated_home,
    _new_item,
)

from kiro_crew import agent_budget, claims_fabric, crew_mode, crew_pause, turn_class
from kiro_crew import work_ledger as wl
from kiro_crew.acp import request_limit_gate as rlg
from kiro_crew.agent_budget import PRIORITY_CONDUCTOR, AgentBudget
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.chat_turn import request_limit_notice as notice
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY
from kiro_crew.dashboard.handlers import crew_pause as crew_pause_handler
from kiro_crew.dashboard.slot_queue_repository import (
    RESTORED_SEND_CHOSEN_KEY,
    durable_queue_entries,
    sanitize_restored_queue,
)
from kiro_crew.execution_context import execution_for_store
from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY, HUMAN_TURN_META_KEY
from kiro_crew.start_priority import StartPriority
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.usefixtures("budget_reads_planted_memory", "close_subagent_managers")

FIRST, MIDDLE, LAST = rlg.PRIORITY_INTERACTIVE, rlg.PRIORITY_NORMAL, rlg.PRIORITY_BACKGROUND
PERSON, AUTOMATION = StartPriority.FOREGROUND, StartPriority.BACKGROUND
PLAIN = "chat-9-plain"
CHAT, CONDUCTOR_CHAT, WORKER_CHAT = (
    f"dashboard:{PLAIN}",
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
def _roomy_budget(_floor_monkeypatch):
    """Room for every turn, so the gate is the one place a prompt waits."""
    budget = AgentBudget(read_free=lambda: 4096, floor=0)
    _floor_monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    _floor_monkeypatch.setattr(claims_fabric, "AGENT_BUDGET", budget)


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
EDITED_BY_HAND = {"role": "user", "content": "words", "meta": "no longer a dict"}
TYPES = {"_directive_user_origin": True}
ROWLESS = {"_current_replay_message": None}
#: A person's message that waits for its own turn can already show below this turn's.
A_CRON = {"_current_replay_message": FROM_CRON}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "start", "facts", "rows", "off", "on"),
    [
        pytest.param(CHAT, PERSON, TYPES, [TYPED], FIRST, FIRST, id="typed"),
        pytest.param(WORKER_CHAT, PERSON, TYPES, [TYPED], FIRST, FIRST, id="typed-to-a-worker"),
        pytest.param(WORKER_CHAT, AUTOMATION, TYPES, [FROM_CONDUCTOR], FIRST, FIRST, id="marked"),
        pytest.param(CHAT, AUTOMATION, {}, [CARD_ANSWER], MIDDLE, FIRST, id="card-answered"),
        pytest.param(CHAT, AUTOMATION, {}, [FROM_CONDUCTOR], MIDDLE, MIDDLE, id="an-apps-words"),
        pytest.param(CHAT, AUTOMATION, {}, [TYPED, FROM_CRON], MIDDLE, MIDDLE, id="a-cron"),
        pytest.param(CHAT, AUTOMATION, A_CRON, [FROM_CRON, TYPED], MIDDLE, MIDDLE, id="one-waits"),
        pytest.param(CHAT, AUTOMATION, ROWLESS, [TYPED], MIDDLE, MIDDLE, id="no-row-of-its-own"),
        pytest.param(CHAT, AUTOMATION, {}, [EDITED_BY_HAND], MIDDLE, MIDDLE, id="edited-by-hand"),
        pytest.param(WORKER_CHAT, AUTOMATION, {}, [FROM_CONDUCTOR], MIDDLE, LAST, id="a-worker"),
    ],
)
async def test_a_dashboard_turn_has_the_level_of_the_message_it_belongs_to(
    gate, fabric_off_and_on, key, start, facts, rows, off, on
):
    slot = _slot(key.partition(":")[2])
    slot.messages.extend(rows)
    turn: Any = SimpleNamespace(
        state=MagicMock(),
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


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """A dashboard whose turns claim their session for real and whose engine asks the gate
    before each prompt. ``levels``: what each chat's prompts asked with, its retries
    included. ``starts``: the class of each chat's start."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, client = _runner_state(tmp_path)
    state.subagents = None
    chats: dict[Any, str] = {}
    levels: dict[str, set[int]] = {}
    starts: dict[str, set[StartPriority]] = {}

    async def claim(key: str, *, start_priority: Any = AUTOMATION, **_kw: Any) -> Any:
        async with claims_fabric._budget_claim(key, start_priority, cold_start=lambda: False):
            chats[asyncio.current_task()] = key.partition(":")[2]
            starts.setdefault(chats[asyncio.current_task()], set()).add(start_priority)
            return client, True, False

    async def stream(*_args: Any, **_kw: Any) -> Any:
        levels.setdefault(chats[asyncio.current_task()], set()).add(rlg.current_priority())
        await _prompt()
        yield _complete()

    state.sessions.get_or_create = claim
    client.stream = MagicMock(side_effect=stream)
    return SimpleNamespace(state=state, levels=levels, starts=starts)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat", "typed", "off", "on"), [(PLAIN, True, FIRST, FIRST), (WORKER, False, MIDDLE, LAST)]
)
async def test_a_whole_dashboard_turn_reaches_the_gate_at_its_level(
    desk, fabric_off_and_on, chat, typed, off, on
):
    from kiro_crew.dashboard import chat_runner

    slot = desk.state.get_or_create_slot(chat)
    await chat_runner._run_chat(desk.state, slot, "hello", _directive_user_origin=typed)
    await _ended(slot)
    assert desk.levels == {chat: {on if fabric_off_and_on else off}}


# ── A turn that goes on after an interruption: the message it goes on with ──


STARTED, CUT = _row("assistant"), _row("error", kind="gateway_restart_interruption")
#: What joined the turn while it ran: a sub-agent's result, and a person's words, which
#: they can take back before the turn reads them.
RESULT_JOINED = _row("subagent", steer=True)
TYPED_INTO_IT = _row("user", steer=True, **{HUMAN_TURN_META_KEY: True})
TAKEN_BACK = _row("user", steer=True, steerState="retracted", **{HUMAN_TURN_META_KEY: True})
TAKEN_BACK["content"] = ""
#: What can run in the chat after the restart, before the person is back.
REMINDER, WEBHOOK = _row("user", inboxDeliveryId="sch_a_1"), _row("inject", injectKind="webhook")


def _chat(desk: Any, name: str, rows: list[dict]) -> Any:
    slot = desk.state.get_or_create_slot(name)
    slot._titled = True  # no title turn beside it
    for row in rows:
        slot.append(row["role"], row["content"], "msg", meta=dict(row["meta"]))
    return slot


async def _ended(*slots: Any) -> None:
    """Every turn of *slots* ended, the retries an empty answer leads to included."""
    await async_wait_until(lambda: not any(s.running or s.queue_depth for s in slots))


async def _resume_all(desk: Any, slot: Any, *, pressed: bool) -> None:
    """The sidebar's Resume of every cut chat, or what the gateway does after a restart."""
    from kiro_crew.dashboard.chat_resume_all import start_resume_all

    status, answer = start_resume_all(desk.state, {}, user_origin=pressed)
    assert status == 202, answer
    await async_wait_until(lambda: slot.key in desk.levels)
    await _ended(slot)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat", "rows", "on"),
    [
        pytest.param(PLAIN, [TYPED, STARTED, CUT], FIRST, id="cut"),
        pytest.param(PLAIN, [TYPED, STARTED, CUT, REMINDER, STARTED], FIRST, id="then-a-reminder"),
        pytest.param(PLAIN, [TYPED, STARTED, CUT, FROM_CRON, STARTED], FIRST, id="then-a-job"),
        pytest.param(PLAIN, [TYPED, STARTED, CUT, WEBHOOK, STARTED], FIRST, id="then-a-webhook"),
        pytest.param(
            PLAIN, [TYPED, STARTED, RESULT_JOINED, STARTED, CUT], FIRST, id="a-result-joined"
        ),
        pytest.param(WORKER, [FROM_CONDUCTOR, STARTED, CUT], LAST, id="a-worker"),
        pytest.param(WORKER, [TYPED, STARTED, CUT], FIRST, id="typed-to-a-worker"),
        pytest.param(
            WORKER,
            [TYPED, STARTED, CUT, REMINDER, STARTED],
            FIRST,
            id="typed-to-a-worker-then-a-reminder",
        ),
    ],
)
async def test_the_sidebars_resume_puts_people_first_and_workers_last(
    desk, fabric_off_and_on, chat, rows, on
):
    """One press sends on every chat that was cut. The person waits for their own chats,
    whatever ran there since, and for a worker's only when they wrote to it."""
    slot = _chat(desk, chat, rows)
    await _resume_all(desk, slot, pressed=True)
    assert desk.levels == {chat: {on if fabric_off_and_on else FIRST}}


@pytest.mark.asyncio
async def test_the_sidebars_resume_of_a_turn_longer_than_the_loaded_rows(desk, fabric_off_and_on):
    """The rows a restart loads hold no message of the turn. The press still counts."""
    slot = _cut_long_turn(desk.state, {HUMAN_TURN_META_KEY: True})
    slot._titled = True
    await _resume_all(desk, slot, pressed=True)
    assert desk.levels == {slot.key: {FIRST}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat", "rows", "on"),
    [
        pytest.param(PLAIN, [TYPED, STARTED, CUT], FIRST, id="typed"),
        pytest.param(PLAIN, [FROM_SLACK, STARTED, CUT], FIRST, id="from-slack"),
        pytest.param(PLAIN, [CARD_ANSWER, STARTED, CUT], FIRST, id="a-card-answer"),
        pytest.param(
            PLAIN, [TYPED, STARTED, RESULT_JOINED, STARTED, CUT], FIRST, id="a-result-joined"
        ),
        pytest.param(PLAIN, [TYPED, STARTED, FROM_CRON, STARTED, CUT], MIDDLE, id="a-job"),
        pytest.param(PLAIN, [STARTED, CUT], MIDDLE, id="message-not-loaded"),
        pytest.param(WORKER, [FROM_CONDUCTOR, STARTED, CUT], LAST, id="a-worker"),
        pytest.param(WORKER, [TYPED, STARTED, CUT], FIRST, id="typed-to-a-worker"),
        pytest.param(WORKER, [FROM_CONDUCTOR, TYPED_INTO_IT, CUT], FIRST, id="typed-into-its-turn"),
        pytest.param(WORKER, [FROM_CONDUCTOR, TAKEN_BACK, CUT], LAST, id="typed-and-taken-back"),
        pytest.param(WORKER, [TYPED, STARTED, FROM_CONDUCTOR, CUT], LAST, id="typed-before-it"),
    ],
)
async def test_a_turn_the_gateway_goes_on_with_has_its_messages_level(
    desk, fabric_off_and_on, chat, rows, on
):
    """Nobody pressed: the start after a restart goes on with the turns it cut."""
    slot = _chat(desk, chat, rows)
    await _resume_all(desk, slot, pressed=False)
    assert desk.levels == {chat: {on if fabric_off_and_on else MIDDLE}}


@pytest.mark.asyncio
async def test_resume_all_on_the_board_puts_the_workers_last(
    desk, fabric_off_and_on, tmp_path, monkeypatch
):
    """One press sends the whole crew on. Nobody waits for any one worker's turn, so each
    starts as background work and waits at the gate behind the people and the jobs. A member
    that no item names, and one that drives workers of its own, wait behind the people too."""
    isolate_pause_store(monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    monkeypatch.setattr(crew_pause_handler, "_gate", AsyncMock(return_value=None))
    asked, typed = [f"chat-{n}-w" for n in range(20, 24)], "chat-30-w"
    for name in (*asked, typed):
        _bind(name)
    opened, reopened, leads = "chat-31-m", "chat-32-m", "chat-33-c"
    _bind(leads)
    wl.ensure_conductor(leads, goal="drive a part")
    turn_class.forget()
    members = (*asked, opened, reopened, leads)
    slots = [_chat(desk, name, [FROM_CONDUCTOR, STARTED]) for name in members]
    for slot, stamp in zip(slots[-3:], ("_created_by", "_saved_created_by", "_created_by")):
        setattr(slot, stamp, CONDUCTOR)
    slots += [_chat(desk, name, [TYPED, STARTED]) for name in (typed, CONDUCTOR)]
    crew_pause.pause(CONDUCTOR, [*members, typed], [*members, typed, CONDUCTOR])

    app = web.Application()
    app["state"] = desk.state
    press = make_mocked_request("POST", "/x", app=app, match_info={"slot": CONDUCTOR})
    assert (await crew_pause_handler.api_crew_resume(press)).status == 200
    await async_wait_until(lambda: len(desk.levels) == len(slots))
    await _ended(*slots)

    worker, other = (LAST, MIDDLE) if fabric_off_and_on else (FIRST, FIRST)
    assert desk.levels == {
        **dict.fromkeys(asked, {worker}),
        **dict.fromkeys((opened, reopened, leads), {other}),
        **dict.fromkeys((typed, CONDUCTOR), {FIRST}),
    }
    start = AUTOMATION if fabric_off_and_on else PERSON
    assert desk.starts == dict.fromkeys((*members, typed, CONDUCTOR), {start})


@pytest.mark.asyncio
@pytest.mark.parametrize("chat", [PLAIN, WORKER])
async def test_words_a_restart_restored_wait_with_the_jobs(desk, fabric_off_and_on, chat):
    """A restored entry does not say that a person wrote it, so the button that sends it does
    not make it a person's turn, and a worker's chat does not send it behind the workers."""
    slot = _chat(desk, chat, [FROM_CONDUCTOR, STARTED])
    slot.queue_append("please also do this", directive_user_origin=True)
    slot._queue[:] = sanitize_restored_queue(durable_queue_entries(slot._queue))
    slot._queue[0][RESTORED_SEND_CHOSEN_KEY] = True  # as the card's own button does
    assert await chat_handlers._start_next_queued_turn(desk.state, slot)
    await async_wait_until(lambda: chat in desk.levels)
    await _ended(slot)
    assert desk.levels == {chat: {MIDDLE}}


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
