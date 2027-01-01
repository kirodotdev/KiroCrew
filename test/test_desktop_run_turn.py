"""The fast desktop run inside the desktop chat's turn: who may start one, and what follows.

The turns are real ``_run_chat`` turns on virtual time (``turn_harness``) in the desktop
chat. ``loop.run`` is a stand-in that records what it was given and ends as a test says,
so these tests hold the hand-off around it; the loop itself is held in
``test_computer_use_desktop_fast_run.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from turn_harness import SlotSpec, TurnContext, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_CLEAR_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.computer_use.desktop_agent import hold, identity, loop
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.dashboard import desktop_run
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.dashboard.slot_queue_repository import PUT_BACK_KEY
from kiro_crew.dashboard.state import SlotOrigin, _ChatSlot
from kiro_crew.decisions import gate
from kiro_crew.decisions.provider import Capabilities
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

REPLY = AcpEvent(kind=EVENT_TEXT_CHUNK, text="from the agent")
END = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
WORDS = "in Calculator, 12 plus 30"
PERSON = {"_directive_owner_origin": True, "_directive_user_origin": True, "_from_composer": True}
FRONT = AppName("Mail", "com.apple.mail", running=True)
IN_FRONT = panel.FrontApp("Mail", "com.apple.mail")
NOT_BEGUN = "I did not start this. "
SEND = "desktop-1"
#: The seat the panel's ask makes, by its pending-context source.
REQUEST = "desktop agent"


class Gate:
    """The decision gate as the turn asks it: is the point armed, and how fast is it."""

    def __init__(self) -> None:
        self.on = True
        self.latency_ms = 150
        self.asked: "list[str]" = []

    def is_enabled(self, point: str, *, session_key: "str | None" = None, **_: Any) -> bool:
        self.asked.append(point)
        return self.on

    def capabilities(self, *_: Any) -> Capabilities:
        return Capabilities(max_in_flight=1, latency_ms=self.latency_ms)


@pytest.fixture
def armed(monkeypatch: pytest.MonkeyPatch) -> Gate:
    fake = Gate()
    monkeypatch.setattr(gate, "is_enabled", fake.is_enabled)
    monkeypatch.setattr(gate, "capabilities", fake.capabilities)
    return fake


@pytest.fixture
def idle() -> "dict[str, float]":
    return {"secs": 3600.0}


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch, idle: "dict[str, float]") -> Iterator[hold.Hold]:
    fresh = hold.Hold(
        idle_reader=lambda _type: idle["secs"], frontmost=lambda _pid: False, clock=lambda: 1000.0
    )
    monkeypatch.setattr(hold, "_HOLD", fresh)
    monkeypatch.setattr(panel, "preview_on", lambda: True)
    monkeypatch.setattr(panel, "_allowed_now", lambda _front: True)
    yield fresh
    fresh.reset()
    identity.clear_lookups()


class Runs:
    """Stands where ``loop.run`` does: what it was given, and how it ends."""

    def __init__(self) -> None:
        self.given: "list[tuple[str, Any]]" = []
        self.outcome = loop.Outcome(loop.DONE, app="Calculator", done=("Pressed 1",), result='"42"')
        self.act: Any = None
        self.began = hold.RunState()
        self.turns: "list[int]" = []

    async def __call__(
        self, request: str, front: Any, env: Any, *, began: hold.RunState, at: float
    ) -> loop.Outcome:
        self.given.append((request, front))
        self.began, self.turns = began, [*self.turns, env.turn]
        if self.act is not None:
            await self.act(env)
        return self.outcome


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> Runs:
    fake = Runs()
    monkeypatch.setattr(loop, "run", fake)
    return fake


def _entry(source: str, content: str = "x") -> "dict[str, Any]":
    return {"source": source, "content": content, "ephemeral": True, "injectedAt": time.time()}


def _sources(slot: Any) -> "list[str]":
    return [str(entry["source"]) for entry in slot._pending_context]


def _builds_prompts(ctx: TurnContext) -> None:
    """The harness has no context builder, and only a built prompt carries context."""
    from kiro_crew.context import ContextBuilder

    ctx.state.context_builder = ContextBuilder()


def _asked(*, leave: bool = True, also: Any = None, **ask: Any) -> Any:
    """A setup that makes the slot the desktop chat with the panel's ask before it."""

    def setup(ctx: TurnContext) -> None:
        ctx.slot._origin = SlotOrigin.DESKTOP_AGENT
        agent = panel.DesktopAgent(ctx.state)
        agent.read_facts = lambda: panel.Facts(computer_use_on=True)
        if leave:
            at = asyncio.get_running_loop().time()
            made = {"send_id": SEND, "seen": (hold.get_hold().snapshot().stops, 0), "at": at}
            ctx.slot._desktop_ask = desktop_run.Ask(agent, **{**made, "front": IN_FRONT, **ask})
        if also is not None:
            also(ctx)

    return setup


async def _turn(
    *,
    setup: Any = None,
    message: str = WORDS,
    send_id: str = SEND,
    user_row: bool = True,
    fails_with: "BaseException | None" = None,
    **kwargs: Any,
) -> Any:
    kwargs.setdefault(
        "_current_message", {"role": "user", "content": message, "meta": {"sendId": send_id}}
    )
    return await run_turn(
        TurnScript(
            events=[REPLY, END],
            message=message,
            setup=setup or _asked(),
            user_row=user_row,
            allocation_error=fails_with,
            run_kwargs={**PERSON, **kwargs},
        ),
        slot=SlotSpec(key="desk-1"),
    )


def _replies(record: Any) -> "list[str]":
    return [str(row["content"]) for row in record.window if row.get("role") == "assistant"]


# ── who may start one ──


@pytest.mark.asyncio
async def test_the_persons_ask_runs_and_no_agent_session_starts(held, armed, runs) -> None:
    record = await _turn()
    assert runs.given == [(WORDS, FRONT)]
    assert _replies(record) == ['Done in Calculator. It shows "42".']
    assert not [row for row in record.window if "ending" in (row.get("meta") or {})]
    assert record.provider_calls == ()
    assert (held.snapshot().state, held.snapshot().reason) == (hold.RUN_IDLE, hold.REASON_DONE)


@pytest.mark.asyncio
async def test_an_app_the_settings_refuse_by_now_goes_to_no_fast_run_and_no_prompt(
    held, armed, runs, monkeypatch
) -> None:
    monkeypatch.setattr(panel, "_allowed_now", lambda _front: False)
    record = await _turn(setup=_asked(also=_builds_prompts))
    assert runs.given == []
    prompt = str(record.provider_calls)
    assert panel.DESKTOP_AGENT_NO_LONGER_ALLOWED in prompt and "Mail" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"_directive_owner_origin": False},
        {"_directive_owner_origin": False, "_directive_teammate_origin": True},
        {"_directive_user_origin": False},
        {"_from_composer": False},
        {"_turn_actor": "cron"},
        {"_text_injected": True},
        {"_turn_provenance_restored": True},
        {"_card_origin": True},
        {"_outside_text": True},
        {"_attachments": ["/tmp/a.png"]},
        {"_message_is_typed": False},
    ],
    ids=lambda kw: next(iter(kw)),
)
async def test_a_turn_that_is_not_the_persons_own_words_starts_none(
    held, armed, runs, kwargs: Any
) -> None:
    await _turn(**kwargs)
    assert runs.given == []


@pytest.mark.asyncio
async def test_a_message_with_no_ask_from_the_panel_starts_none(held, armed, runs) -> None:
    await _turn(setup=_asked(leave=False))
    assert runs.given == []


@pytest.mark.asyncio
async def test_a_run_starts_with_the_turn_of_its_words(held, armed, runs) -> None:
    before: "list[hold.RunState]" = []
    during: "list[hold.RunState]" = []

    async def look(_env: Any) -> None:
        during.append(held.snapshot())

    runs.act = look
    await _turn(setup=_asked(also=lambda _ctx: before.append(held.snapshot())))
    assert [run.state for run in before] == [hold.RUN_IDLE]
    assert during == [runs.began] and runs.began.state == hold.RUN_RUNNING


@pytest.mark.asyncio
async def test_each_run_is_a_computer_use_turn_of_its_own_and_uses_it_up(held, armed, runs) -> None:
    from kiro_crew.computer_use.live_source import driving

    agents: "list[int]" = []
    keys: "list[str]" = []

    def after_an_agent_turn(ctx: TurnContext) -> None:
        keys.append(effective_session_key(ctx.slot))
        agents.append(driving().turn_began(keys[-1]))

    await _turn(setup=_asked(also=after_an_agent_turn))
    await _turn(setup=_asked(also=after_an_agent_turn))
    first, second = runs.turns
    # A late call of the agent's own turn, or of the run before, is neither's.
    assert agents[0] < first < agents[1] < second < driving().turn_of(keys[-1])


@pytest.mark.asyncio
async def test_a_long_message_starts_none(held, armed, runs) -> None:
    """No fast one: the agent does it, in the run that the words started."""
    record = await _turn(message="in Calculator " * 40)
    assert runs.given == [] and _replies(record) == ["from the agent"]
    assert held.snapshot().reason == hold.REASON_DONE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words",
    [
        {"send_id": "send-2"},
        {"send_id": ""},
        {"_directive_owner_origin": False},
        {"_directive_owner_origin": False, "_directive_teammate_origin": True},
        {"_directive_user_origin": False},
    ],
    ids=["another message", "no id", "not the owner", "a teammate", "not a person"],
)
async def test_an_ask_is_only_for_the_owners_own_words(held, armed, runs, words: Any) -> None:
    slots: "list[Any]" = []
    record = await _turn(setup=_asked(also=lambda ctx: slots.append(ctx.slot)), **words)
    # No run and no request entry, and the ask waits on. Words under its id are no ordinary
    # turn of the chat either.
    assert runs.given == [] and held.snapshot().run_id == 0
    [reply] = _replies(record)
    assert reply.startswith("from the agent" if "send_id" in words else NOT_BEGUN)
    assert slots[0]._desktop_ask.send_id == SEND


def test_an_ask_is_found_in_its_own_chat_only() -> None:
    mine, other = _ChatSlot("desk-1"), _ChatSlot("desk-2")
    mine._desktop_ask = desktop_run.Ask(None, SEND, (0, 0), 0.0)
    row = {"meta": {"sendId": SEND}}

    def words(slot: Any) -> Any:
        return SimpleNamespace(slot=slot, _current_replay_message=row, **PERSON)

    assert desktop_run._asked(words(other)) is None
    assert desktop_run._asked(words(mine)) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("newer", [False, True])
async def test_an_ask_stays_on_its_chat_until_its_run_has_started(
    held, armed, runs, monkeypatch: pytest.MonkeyPatch, newer: bool
) -> None:
    """Who looks meanwhile sees that a request is about to work. A newer ask stays."""
    slots: "list[Any]" = []
    seen: "list[Any]" = []
    judged = panel.DesktopAgent.judged

    async def looks(agent: Any, ask: Any) -> Any:
        seen.append(slots[0]._desktop_ask)
        if newer:
            slots[0]._desktop_ask = desktop_run.Ask(None, "desktop-2", (0, 0), 0.0)
        return await judged(agent, ask)

    monkeypatch.setattr(panel.DesktopAgent, "judged", looks)
    await _turn(setup=_asked(also=lambda ctx: slots.append(ctx.slot)))
    assert seen[0].send_id == SEND and held.snapshot().run_id == 1
    assert (slots[0]._desktop_ask is not None) is newer


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["stopped", "paused", "turned off", "unreadable"])
async def test_words_whose_run_does_not_start_are_answered_and_reach_no_agent(
    held, armed, runs, why: str
) -> None:
    """A Stop between the ask and its words: they are no ordinary message of the chat."""

    def meanwhile(ctx: TurnContext) -> None:
        agent = ctx.slot._desktop_ask.agent
        if why == "stopped":
            held.stop()
        elif why == "paused":
            held.pause()
        elif why == "turned off":
            agent.read_facts = panel.Facts
        else:
            agent.read_facts = lambda: 1 / 0

    record = await _turn(setup=_asked(also=meanwhile))
    [line] = _replies(record)
    assert line.startswith(NOT_BEGUN) and "Ask me again" in line
    [row] = [row for row in record.window if row.get("content") == line]
    assert row["meta"]["ending"] == "not-done"
    assert runs.given == [] and record.provider_calls == ()
    assert not held.snapshot().turn_open


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "how", ["sent", "queued", "a Regenerate", "a saved prompt's own turn", "after a sign-in"]
)
async def test_words_of_the_panel_with_no_ask_left_are_no_ordinary_message(
    held, armed, runs, how: str
) -> None:
    """A second client's ask took its place, or the gateway restarted."""
    row = {"content": WORDS, "role": "user", "meta": {"sendId": "desktop-0"}}
    given: Any = {
        "sent": {},
        "queued": {"_from_composer": False},
        "a Regenerate": {"regenerate_hint": "x"},
        "a saved prompt's own turn": {"_prompt_depth": 1},
        "after a sign-in": {"_queued_entries": ({PUT_BACK_KEY: "group"},)},
    }
    record = await _turn(_current_message=row, **given[how])
    [reply] = _replies(record)
    assert reply.startswith(NOT_BEGUN if how in ("sent", "queued") else "from the agent")


@pytest.mark.asyncio
async def test_a_stopped_request_is_not_run_as_a_command_either(
    held, armed, runs, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_runner

    commands: "list[str]" = []

    async def gate(turn: Any) -> Any:
        commands.append(turn.message)
        return None

    monkeypatch.setattr(chat_runner, "_turn_slash_gate", gate)
    record = await _turn(message="/clear", setup=_asked(also=lambda _ctx: held.stop()))
    assert commands == [] and _replies(record)[0].startswith(NOT_BEGUN)


@pytest.mark.asyncio
async def test_a_clicked_answer_starts_its_run_for_the_agent(held, armed, runs) -> None:
    began: "list[hold.RunState]" = []
    held.set_listener(began.append)
    record = await _turn(setup=_asked(fast=False))
    assert runs.given == [] and _replies(record) == ["from the agent"]
    assert [run.state for run in began] == [hold.RUN_RUNNING, hold.RUN_IDLE]


@pytest.mark.asyncio
@pytest.mark.parametrize(("send_id", "started"), [(SEND, 1), ("send-2", 0)])
async def test_the_id_is_read_off_the_chats_own_row(
    held, armed, runs, send_id: str, started: int
) -> None:
    """A composer's send appends its row and hands the turn none."""

    def sent(ctx: TurnContext) -> None:
        ctx.slot.append("user", WORDS, "msg msg-u", meta={"sendId": send_id})

    await _turn(setup=_asked(also=sent), _current_message=None, user_row=False)
    assert len(runs.given) == started


@pytest.mark.asyncio
async def test_a_message_without_an_id_starts_none(held, armed, runs) -> None:
    await _turn(_current_message={"role": "user", "content": WORDS, "meta": {}})
    assert runs.given == []


@pytest.mark.asyncio
async def test_without_consent_the_turn_is_the_agents(held, armed, runs) -> None:
    armed.on = False
    record = await _turn()
    assert (armed.asked, runs.given) == (["computer.task"], [])
    assert _replies(record) == ["from the agent"]


@pytest.mark.asyncio
@pytest.mark.parametrize("latency_ms", [501, 1000, 8000])
async def test_a_slower_model_is_not_even_asked_for_consent(
    held, armed, runs, latency_ms: int
) -> None:
    armed.latency_ms = latency_ms
    record = await _turn()
    assert (armed.asked, runs.given) == ([], [])
    assert _replies(record) == ["from the agent"]


@pytest.mark.asyncio
async def test_no_run_starts_when_the_persons_input_cannot_be_read(held, armed, runs, idle) -> None:
    idle["secs"] = float("nan")
    await _turn()
    assert runs.given == []


# ── what follows ──


@pytest.mark.asyncio
async def test_a_request_that_does_not_fit_is_the_agents_with_nothing_said(
    held, armed, runs
) -> None:
    runs.outcome = loop.Outcome(loop.UNFIT, "unclear")
    record = await _turn()
    assert len(runs.given) == 1
    assert _replies(record) == ["from the agent"]
    assert "[Desktop run]" not in str(record.provider_calls)


PART = loop.Outcome(loop.HANDOVER, "stuck", "Calculator", ('Pressed button "1"',))


@pytest.mark.asyncio
@pytest.mark.parametrize("waiting", [0, 50])
async def test_an_unfinished_run_goes_on_with_the_agent_who_is_told_what_was_done(
    held, armed, runs, waiting: int
) -> None:
    """In this turn's own prompt, also while the chat's context queue has no seat left."""

    slots: "list[Any]" = []

    def fill(ctx: TurnContext) -> None:
        _builds_prompts(ctx)
        slots.append(ctx.slot)
        for n in range(waiting):
            ctx.slot.append_pending_context(_entry(f"app-{n}"))

    runs.outcome = PART
    record = await _turn(setup=_asked(also=fill))
    assert _replies(record) == ["from the agent"]
    prompt = str(record.provider_calls)
    assert prompt.count("[Desktop run]") == 1
    assert "Pressed button" in prompt and "do not repeat" in prompt
    assert slots[0]._desktop_run == ()


@pytest.mark.asyncio
async def test_what_may_have_happened_is_told_even_with_nothing_surely_done(
    held, armed, runs
) -> None:
    runs.outcome = loop.Outcome(loop.HANDOVER, "refused", "Notes", maybe='Pressed button "New"')
    record = await _turn(setup=_asked(also=_builds_prompts))
    prompt = str(record.provider_calls)
    assert "may have happened" in prompt and "Pressed button" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["screened", "no-context-in-the-prompt"])
async def test_an_unfinished_run_the_agent_cannot_be_told_of_ends_where_the_person_sees_it(
    held, armed, runs, monkeypatch, why: str
) -> None:
    if why == "screened":
        monkeypatch.setattr(desktop_run, "summary", lambda *_a: f"key {SAMPLE_SLACK_BOT_TOKEN}")
    runs.outcome = PART
    slots: "list[Any]" = []

    def before(ctx: TurnContext) -> None:
        if why == "screened":
            _builds_prompts(ctx)
        slots.append(ctx.slot)
        for source in (REQUEST, "some app"):
            ctx.slot.append_pending_context(_entry(source, "older"))

    record = await _turn(setup=_asked(also=before))
    # The next message of the chat does not inherit the request that just ended.
    assert _sources(slots[0]) == ["some app"]
    [words] = _replies(record)
    assert words.startswith("I stopped part way in Calculator")
    [row] = [row for row in record.window if row.get("content") == words]
    assert row["meta"]["ending"] == "not-done"
    assert record.provider_calls == ()


@pytest.mark.asyncio
async def test_a_stop_during_the_run_takes_the_request_with_it(held, armed, runs) -> None:
    async def stopped(_env: Any) -> None:
        raise asyncio.CancelledError

    slots: "list[Any]" = []

    def before(ctx: TurnContext) -> None:
        slots.append(ctx.slot)
        for source in (REQUEST, "some app"):
            ctx.slot.append_pending_context(_entry(source, "older"))

    runs.act = stopped
    with contextlib.suppress(asyncio.CancelledError):
        await _turn(setup=_asked(also=before))
    assert runs.given
    assert _sources(slots[0]) == ["some app"]


@pytest.mark.asyncio
async def test_a_turn_whose_agent_does_not_start_keeps_what_was_done_for_the_next(
    held, armed, runs
) -> None:
    slots: "list[Any]" = []

    def before(ctx: TurnContext) -> None:
        _builds_prompts(ctx)
        slots.append(ctx.slot)

    runs.outcome = PART
    await _turn(setup=_asked(also=before), fails_with=RuntimeError("no agent"))
    assert "Pressed button" in slots[0]._desktop_run[-1]["content"]


@pytest.mark.asyncio
async def test_a_finished_run_is_kept_after_an_untold_one_and_uses_up_the_request_they_answered(
    held, armed, runs
) -> None:
    slots: "list[Any]" = []

    def before(ctx: TurnContext) -> None:
        slots.append(ctx.slot)
        ctx.slot._desktop_run = (_entry("desktop run", "older"),)
        for source in (REQUEST, "some app"):
            ctx.slot.append_pending_context(_entry(source, "older"))

    await _turn(setup=_asked(also=before))
    assert _sources(slots[0]) == ["some app"]
    older, newer = slots[0]._desktop_run
    assert older["content"] == "older" and "Pressed 1" in newer["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("lands", [True, False])
async def test_a_summary_stays_until_the_agent_kept_a_prompt_that_carried_it(
    held, armed, runs, monkeypatch, lands: bool
) -> None:
    from kiro_crew.dashboard import chat_runner

    slots: "list[Any]" = []

    def before(ctx: TurnContext) -> None:
        _builds_prompts(ctx)
        slots.append(ctx.slot)
        ctx.slot._desktop_run = (_entry("desktop run", "told"),)

    monkeypatch.setattr(chat_runner, "_merge_cards_reached_the_model", lambda _turn: lands)
    record = await _turn(setup=_asked(also=before, leave=False), send_id="send-1")
    assert "told" in str(record.provider_calls)
    assert (slots[0]._desktop_run == ()) is lands


def test_a_newer_summary_is_not_taken_for_the_one_delivered() -> None:
    slot = _ChatSlot("desk-1")
    older, newer = _entry("desktop run", "older"), _entry("desktop run", "newer")
    slot._desktop_run = (older,)
    turn: Any = SimpleNamespace(slot=slot, _desktop_run_told=())
    assert desktop_run.tell(turn) == (older,)
    slot._desktop_run = (older, newer)
    desktop_run.delivered(turn)
    assert slot._desktop_run == (newer,)


@pytest.mark.asyncio
async def test_a_clear_takes_what_the_runs_did_with_the_conversation() -> None:
    slots: "list[Any]" = []

    def before(ctx: TurnContext) -> None:
        slots.append(ctx.slot)
        ctx.slot._desktop_run = (_entry("desktop run", "older"),)

    script = TurnScript(
        events=[AcpEvent(kind=EVENT_CLEAR_STATUS), END], message="hello", setup=before
    )
    await run_turn(script, slot=SlotSpec(key="desk-1"))
    assert slots[0]._desktop_run == ()


def test_only_the_newest_runs_are_kept() -> None:
    slot = _ChatSlot("desk-1")
    for n in range(desktop_run.MAX_KEPT + 2):
        done = loop.Outcome(loop.DONE, app="Calculator", done=(f"Pressed {n}",))
        assert desktop_run._keep(slot, "x", done)
    assert len(slot._desktop_run) == desktop_run.MAX_KEPT
    assert "Pressed 2" in slot._desktop_run[0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [PART, loop.Outcome(loop.UNFIT, "unclear")])
async def test_a_request_the_agent_goes_on_with_keeps_its_entry(
    held, armed, runs, outcome: Any
) -> None:
    def before(ctx: TurnContext) -> None:
        _builds_prompts(ctx)

    runs.outcome = outcome
    record = await _turn(setup=_asked(also=before))
    assert "Front app: Mail" in str(record.provider_calls)


@pytest.mark.asyncio
async def test_a_password_field_ends_the_turn_and_never_reaches_the_agent(
    held, armed, runs
) -> None:
    runs.outcome = loop.Outcome(loop.NEEDS_YOU, "password_field", "Mail", done=("Pressed New",))
    record = await _turn()
    [words] = _replies(record)
    assert words.startswith("I stopped in Mail because the window has a password field.")
    # The panel shows it as neither done nor failed.
    [row] = [row for row in record.window if row.get("content") == words]
    assert row["meta"]["ending"] == "needs-you"
    assert record.provider_calls == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("done", [("Pressed New",), ()])
async def test_the_agent_goes_on_from_a_step_that_was_not_made(
    held, armed, runs, done: "tuple[str, ...]"
) -> None:
    runs.outcome = loop.Outcome(
        loop.HANDOVER, "hard_to_undo", "Mail", left='button "Send"', done=done
    )
    record = await _turn(setup=_asked(also=_builds_prompts))
    told = str(record.provider_calls)
    assert all(line in told for line in done)
    assert "Send" in told and "Go on from here" in told
    assert _replies(record) == ["from the agent"]


@pytest.mark.asyncio
async def test_a_run_that_got_no_answer_says_nothing_of_it(held, armed, runs) -> None:
    for outcome in (
        loop.Outcome(loop.UNFIT, "no_answer"),
        loop.Outcome(loop.HANDOVER, "no_answer", "Calculator"),
    ):
        runs.outcome = outcome
        record = await _turn()
        assert _replies(record) == ["from the agent"]
        assert [row for row in record.window if row.get("role") in ("tool", "error")] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("latency_ms", "warmed"), [(150, ["computer.task"]), (1000, [])])
async def test_a_summon_readies_only_a_fast_enough_model(
    armed, monkeypatch, latency_ms: int, warmed: "list[str]"
) -> None:
    asked: "list[str]" = []

    async def warm(point: str, *, session_key: "str | None" = None) -> bool:
        asked.append(point)
        return True

    monkeypatch.setattr(gate, "warm", warm)
    armed.latency_ms = latency_ms
    await desktop_run.warm("desk")
    assert asked == warmed


@pytest.mark.asyncio
async def test_a_failure_of_the_run_itself_leaves_the_turn_to_the_agent(held, armed, runs) -> None:
    async def fail(_env: Any) -> None:
        raise RuntimeError("no")

    runs.act = fail
    record = await _turn()
    assert _replies(record) == ["from the agent"]


@pytest.mark.asyncio
async def test_each_step_is_a_tool_row_the_panel_reads(held, armed, runs) -> None:
    async def two_steps(env: Any) -> None:
        env.step_ended(
            env.step_started("computer_click", {"app": "Calculator", "element_index": 3}), error=""
        )
        env.step_ended(
            env.step_started("computer_type_text", {"app": "Notes", "text": "hello"}),
            error="Error: Paused by the person.",
        )

    runs.act = two_steps
    record = await _turn()
    rows = [row for row in record.window if row.get("role") == "tool"]
    assert [row["meta"]["tool_name"] for row in rows] == [
        "computer_click",
        "computer_type_text",
    ]
    assert all(row["meta"]["done"] is True for row in rows)
    assert '"app": "Calculator"' in rows[0]["meta"]["input"]
    assert [row["meta"]["output"].split(":")[0] for row in rows] == ["Done.", "Error"]
    assert len(record.frames("tool_call")) == len(record.frames("tool_result")) == 2
    # The panel names a step by the tool's own name.
    assert rows[0]["content"].endswith("@kirocrew-computer/computer_click")


@pytest.mark.asyncio
async def test_a_stopped_run_ends_quietly_and_the_next_turn_knows(held, armed, runs) -> None:
    runs.outcome = loop.Outcome(loop.STOPPED, app="Calculator", done=("Pressed 1",))
    record = await _turn()
    assert _replies(record) == []
    assert record.provider_calls == ()


def test_the_summary_says_who_goes_on() -> None:
    def ending(kind: str) -> str:
        return desktop_run.summary("do it", loop.Outcome(kind, app="Notes")).splitlines()[-1]

    assert "has to fill it in" in ending(loop.NEEDS_YOU)
    assert "Do not go on" in ending(loop.STOPPED)
    assert "Go on from here" in ending(loop.HANDOVER)


def test_a_cancelled_run_seats_what_was_done(held, armed) -> None:
    slot = _ChatSlot("desk-1")
    turn: Any = SimpleNamespace(session_key="desk", state=None, slot=slot, message=WORDS)
    env = desktop_run._Env(turn, 150)
    env.stopped(loop.Outcome(loop.STOPPED, app="Calculator", done=("Pressed 1",)))
    told = slot._desktop_run[-1]["content"]
    assert "Pressed 1" in told and "Do not go on" in told
    env.stopped(loop.Outcome(loop.STOPPED, app="Calculator"))
    assert slot._desktop_run[-1]["content"] == told
    env.stopped(loop.Outcome(loop.STOPPED, app="Calculator", maybe="Pressed 2"))
    assert "This may have happened, so look first: Pressed 2" in slot._desktop_run[-1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setting", "words", "asked", "said"),
    [
        ("ja", WORDS, "", "Calculator で完了しました。"),
        ("", "在计算器里算十二加三十", "ja", "已在 Calculator 中完成。"),
        ("de", "在计算器里算十二加三十", "zh-CN", "In Calculator erledigt."),
        ("", "Pausa la música", "es", "Listo en Calculator."),
        ("", "在計算機裡算十二加三十", "zh-CN", "已在 Calculator 中完成。 顯示"),
        ("", "暫停", "zh-CN", "已在 Calculator 中完成。 顯示"),
        ("", "先算三加五，然後乘以二", "zh-CN", "已在 Calculator 中完成。 顯示"),
        ("", "输入“乾隆即位后改元乾隆”", "zh-CN", "已在 Calculator 中完成。 显示"),
        ("", "在计算器里算十二加三十", "zh-CN", "已在 Calculator 中完成。 显示"),
        ("zh-CN", "在計算機裡算十二加三十", "zh-CN", "已在 Calculator 中完成。 显示"),
        ("", "Calculator 12 30", "", "Done in Calculator."),
        ("", WORDS, "en", "Done in Calculator."),
    ],
)
async def test_the_last_line_is_in_the_reply_language(
    monkeypatch, setting: str, words: str, asked: str, said: str
) -> None:
    from kiro_crew.config import live
    from kiro_crew.dashboard import desktop_replies

    cfg = SimpleNamespace(dashboard=SimpleNamespace(preferred_language=setting))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    turn: Any = SimpleNamespace(slot=_ChatSlot("desk-1"), message=words)
    done = loop.Outcome(loop.DONE, app="Calculator", result="42", language=asked)
    line = await desktop_replies.words(turn, done)
    assert line.startswith(said) and "42" in line


@pytest.mark.asyncio
async def test_the_language_of_a_fast_run_is_the_chats_from_then_on(monkeypatch) -> None:
    """A next request without words, such as a sum, is answered in it too."""
    from kiro_crew.config import live
    from kiro_crew.dashboard import desktop_replies

    cfg = SimpleNamespace(dashboard=SimpleNamespace(preferred_language=""))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    slot = _ChatSlot("desk-1")
    done = loop.Outcome(loop.DONE, app="Calculator")
    for message in ("電卓で十二と三十を足して", "12 + 30"):
        turn: Any = SimpleNamespace(slot=slot, message=message)
        assert await desktop_replies.words(turn, done) == "Calculator で完了しました。"
    assert slot.reply_language == "ja"
    cfg.dashboard.preferred_language = "fr"
    await desktop_replies.words(turn, done)
    assert slot.reply_language == ""


@pytest.mark.asyncio
async def test_a_password_field_ends_the_run_with_its_own_line(monkeypatch) -> None:
    from kiro_crew.config import live
    from kiro_crew.dashboard import desktop_replies

    cfg = SimpleNamespace(dashboard=SimpleNamespace(preferred_language="en"))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    turn: Any = SimpleNamespace(slot=_ChatSlot("desk-1"), message=WORDS)
    said = await desktop_replies.words(turn, loop.Outcome(loop.NEEDS_YOU, app="Mail"))
    assert said.startswith("I stopped in Mail because the window has a password field.")


def test_every_reply_language_has_every_line() -> None:
    from string import Formatter

    from kiro_crew.computer_use.desktop_agent import decide
    from kiro_crew.config.sections import PREFERRED_LANGUAGES
    from kiro_crew.dashboard import desktop_replies

    def holes(line: str) -> "set[str | None]":
        return {name for _text, name, _spec, _conv in Formatter().parse(line)} - {None}

    assert set(desktop_replies._WORDS) == set(PREFERRED_LANGUAGES) == set(decide.LANGUAGES)
    english = [holes(line) for line in desktop_replies._WORDS["en"]]
    for lines in (*desktop_replies._WORDS.values(), desktop_replies._TRADITIONAL):
        assert [holes(line) for line in lines] == english
