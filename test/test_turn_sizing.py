"""How a turn sizes its request: the paragraph it carries, and the line a clear
``work.size`` answer adds above the request.

The answer itself, and when it is not asked for, is ``test_decisions_work_size.py``.
"""

from __future__ import annotations

import json
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from turn_harness import Do, Raise, TurnContext, TurnRecord, TurnScript, run_turn

from kiro_crew import session_surface, task_planner
from kiro_crew.acp.transport_errors import AcpProcessDied
from kiro_crew.acp.types import PROVIDER_LABEL_KAS, AcpEvent
from kiro_crew.agent_files import TOOL_LESS_AGENT_NAMES
from kiro_crew.config import paths
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import sizing, turn
from kiro_crew.dashboard import card_send, session_control, session_deliver
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.headless_marker import HEADLESS_MARKER
from kiro_crew.dashboard.session_control_parts.session_messaging import (
    _QUOTED_PROVENANCE,
    _SEND_PROVENANCE,
    BROADCAST_VIA,
)
from kiro_crew.decisions.points import work_size
from kiro_crew.hooks import HookManager, HookResult, HooksConfig, TransformHook
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT
from kiro_crew.memory import MemoryStore
from kiro_crew.messaging.turn_bracket import typed_text_span
from kiro_crew.metrics import usage_attrs
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.skills import SkillsLoader
from kiro_crew.subagent_manager.admission import start_rungs

HEADER = "[CURRENT USER REQUEST -- respond to this]\n"
CHAT = "dashboard:chat-1"
SLACK, DISCORD = "slack:1790000000.000100", "discord:1790000000"
BOT_POST = {"slack_sender": "B1", "from_trusted_bot": True}
TASK = "Translate the three guides into German"
CORE, DASHBOARD = "kirocrew-core", "kirocrew-dashboard"

pytestmark = pytest.mark.usefixtures("close_skills_loaders")


class _Model:
    """Stands for the decision model: gives one answer and keeps what it was asked."""

    def __init__(self) -> None:
        self.answer: str | None = work_size.SPLIT
        self.asked: list[tuple[str, dict[str, Any]]] = []

    def estimate(self, text: str, **kwargs: Any) -> str | None:
        self.asked.append((text, kwargs))
        return self.answer


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> _Model:
    fake = _Model()
    monkeypatch.setattr(work_size, "estimate", fake.estimate)
    return fake


@pytest.fixture
def builder(tmp_path: Path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


@pytest.fixture
def build(builder: ContextBuilder):
    def _build(text: str = TASK, session_key: str = CHAT, *, first: bool = False, **kwargs) -> str:
        return builder.build_message(text, first, session_key, **kwargs)[0]

    return _build


@pytest.fixture
def unasked(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """A sub-agent starts with nobody asked (``test_start_rungs_unasked.py``), or does not."""
    answer = {"starts": True}
    monkeypatch.setattr(start_rungs, "starts_unasked", lambda *_args: answer["starts"])
    return answer


def _install(name: str, *tools: str) -> dict[str, Any]:
    """Write *name*'s spec, which mounts Kiro Crew's servers and selects *tools*.

    Returns what a turn of it is built with."""
    servers = {s: {"command": "kirocrew", "args": ["mcp", s]} for s in (CORE, DASHBOARD)}
    spec = {"name": name, "description": "d", "prompt": "You help.", "tools": list(tools)}
    folder = paths.kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps({**spec, "mcpServers": servers})
    (folder / f"{name}.json").write_text(text, encoding="utf-8")
    return {"agent": name, "provider_type": PROVIDER_LABEL_KAS}


@pytest.mark.parametrize("first", [True, False], ids=["first message", "later message"])
@pytest.mark.parametrize(
    ("answer", "line"),
    [
        (work_size.SPLIT, sizing.SPLIT_LINE),
        (work_size.WHOLE, sizing.WHOLE_LINE),
    ],
)
def test_a_clear_answer_stands_right_above_the_request(build, model, answer, line, first):
    model.answer = answer
    message = build(first=first)
    assert message.endswith(line + HEADER + TASK)
    assert message.index("[REPLY FORMAT RULES]") < message.index(line)


@pytest.mark.parametrize("kwargs", [{}, {"minimal_context": True}], ids=["ordinary", "light"])
def test_a_run_no_person_reads_has_it_after_its_plan(build, model, unasked, kwargs):
    """A job on the light context is sized too: it goes without memory and skills, not a plan."""
    message = build(session_key="cron:job-1", interactive=False, **kwargs)
    plan = "\n\n".join(p.strip() for p in turn.plan_guidance(sizing.SIZE_FIRST_UNATTENDED))
    assert message.endswith(f"{plan}\n\n{sizing.SPLIT_LINE}{HEADER}{TASK}")


@pytest.mark.parametrize("interactive", [True, False])
def test_an_unsure_model_changes_nothing(build, model, unasked, monkeypatch, interactive):
    model.answer = None
    unsure = build(interactive=interactive)
    monkeypatch.setattr(sizing, "size_line", lambda *_a, **_kw: "")
    assert unsure == build(interactive=interactive)
    assert "Size estimate" not in unsure


REMOTE = "dashboard:resp-r-" + "0a" * 16


@pytest.mark.parametrize(
    "turn_of",
    [
        {"session_key": "subagent:run-1", "interactive": False, "spawns_forbidden": True},
        {"session_key": "cron:job-1", "interactive": False, "can_split": False},
        *(
            {"session_key": "whatsapp:g:1:gen0", "agent": name}
            for name in sorted(TOOL_LESS_AGENT_NAMES)
        ),
        {"session_key": REMOTE},
    ],
    ids=lambda kw: kw.get("agent") or kw["session_key"].partition(":")[0],
)
def test_a_turn_that_can_hand_no_part_out_is_not_told_to_split(build, model, unasked, turn_of):
    """Told to, it would call a tool it does not have or that refuses it."""
    message = build(**turn_of)
    assert "(Size first: " not in message and "Size estimate" not in message
    assert model.asked == []
    assert message.count(turn.SLOW_WORK_GUIDANCE.strip()) == 1


BOT_THREAD = "dashboard:member-ops"
JOB = {"session_key": "cron:job-1", "interactive": False}


@pytest.mark.parametrize(
    ("agent", "tools", "turn_of", "rule"),
    [
        # A conductor gives its work to sessions, which report after the turn is over.
        ("kirocrew-conductor", None, {}, sizing.SIZE_FIRST_GUIDANCE),
        ("kirocrew-conductor", None, JOB, ""),
        # A Bot's conductor has its worker and session tools in the Bot's own thread alone.
        (MATE_CONDUCTOR_AGENT, None, {"session_key": BOT_THREAD}, sizing.SIZE_FIRST_GUIDANCE),
        (MATE_CONDUCTOR_AGENT, None, {}, ""),
        (MATE_CONDUCTOR_AGENT, None, {"session_key": "slack:C1:1790000000.0001"}, ""),
        (MATE_CONDUCTOR_AGENT, None, {"session_key": "dashboard:resp-w" + "0a" * 16}, ""),
        # Any other agent is read from its own file.
        ("my-agent", [f"@{CORE}"], {}, sizing.SIZE_FIRST_GUIDANCE),
        ("my-agent", [f"@{CORE}"], JOB, sizing.SIZE_FIRST_UNATTENDED),
        ("my-agent", [f"@{CORE}/spawn_run"], {}, sizing.SIZE_FIRST_GUIDANCE),
        ("my-agent", [f"@{CORE}/spawn_run"], JOB, ""),
        ("my-agent", [f"@{DASHBOARD}/work_dispatch"], {}, sizing.SIZE_FIRST_GUIDANCE),
        ("my-agent", [f"@{DASHBOARD}/work_dispatch"], JOB, ""),
        ("my-agent", ["fs_read", f"@{CORE}/memory_recall"], {}, ""),
        ("nobody-knows", None, {}, ""),
    ],
)
def test_only_an_agent_with_a_tool_for_it_is_told_to_split(
    build, model, unasked, agent, tools, turn_of, rule
):
    """Told to, another would look for a tool it does not have."""
    kwargs = {"agent": agent} if tools is None else _install(agent, *tools)
    message = build(**kwargs, **turn_of)
    assert message.count("(Size first: ") == (1 if rule else 0)
    assert rule.strip() in message
    assert bool(model.asked) is bool(rule)
    assert message.count(turn.SLOW_WORK_GUIDANCE.strip()) == 1


@pytest.mark.parametrize(
    "turn_of",
    [
        JOB,
        {"session_key": "hook:deploy", "interactive": False},
        {"session_key": "subagent:run-1", "interactive": False},
        {"session_key": "dashboard:resp-" + "0a" * 16},
    ],
    ids=["a job", "a webhook", "a sub-agent", "an API turn"],
)
def test_a_turn_with_nobody_there_is_told_to_split_only_when_nobody_is_asked(
    build, model, unasked, turn_of
):
    """A start that needs a yes would hold the whole turn. A person in a chat can give it."""
    assert build(**turn_of).count(sizing.SIZE_FIRST_UNATTENDED.strip()) == 1
    unasked["starts"] = False
    assert "(Size first: " not in build(**turn_of)
    assert build().count(sizing.SIZE_FIRST_GUIDANCE.strip()) == 1


def test_a_turn_is_built_when_what_it_can_start_is_unreadable(build, model, monkeypatch):
    def _unreadable(*_args: Any) -> bool:
        raise RuntimeError("made up")

    monkeypatch.setattr(start_rungs, "starts_unasked", _unreadable)
    message = build(**JOB)
    assert TASK in message and "(Size first: " not in message


@pytest.mark.parametrize(
    "session_key",
    [
        "dashboard:resp-" + "0a" * 16,
        "dashboard:resp-g-" + "0a" * 16,
        "dashboard:resp-w" + "0a" * 16,
        "dashboard:oai-chatcmpl-" + "0a" * 12,
    ],
    ids=["responses", "a grant", "a Bot's wake", "chat completions"],
)
def test_a_chat_that_runs_one_api_turn_waits_for_its_helpers(build, model, unasked, session_key):
    """Its one reply is the answer the caller gets: helpers that finish later reach nobody."""
    message = build(session_key=session_key)
    assert message.count(sizing.SIZE_FIRST_UNATTENDED.strip()) == 1
    assert sizing.SIZE_FIRST_GUIDANCE.strip() not in message
    assert message.endswith(f"{sizing.SPLIT_LINE}{HEADER}{TASK}")


@pytest.mark.parametrize(
    "turn_of",
    [
        {"session_key": CHAT},
        {"session_key": CHAT, "agent": "kirocrew-conductor"},
        {"session_key": BOT_THREAD, "agent": MATE_CONDUCTOR_AGENT},
        {"session_key": "dashboard:resp-g-" + "0a" * 16},
    ],
    ids=["a chat", "a conductor", "a Bot", "an app's grant"],
)
def test_a_cards_turn_is_not_told_to_split(build, model, unasked, turn_of):
    """A page wrote its words, and the gateway refuses every helper it asks for: a sub-agent,
    a worker and a session. The mark alone decides it: without one, each is told to split."""
    with card_send.card_turn(turn_of["session_key"]):
        message = build(**turn_of)
    assert "(Size first: " not in message and "Size estimate" not in message
    assert model.asked == []
    assert message.count(turn.SLOW_WORK_GUIDANCE.strip()) == 1

    assert build(**turn_of).count("(Size first: ") == 1
    assert [text for text, _ in model.asked] == [TASK]


@pytest.mark.asyncio
@pytest.mark.parametrize("by_card", [True, False], ids=["a card", "a person"])
async def test_a_chat_turn_that_a_card_started_is_not_told_to_split(builder, model, by_card):
    """A real turn: the session the runner marks is the one the message is built for."""
    script = TurnScript(
        message=TASK,
        setup=lambda ctx: _build_with(ctx, builder),
        run_kwargs={"_card_origin": by_card},
    )
    (sent,) = (await run_turn(script)).calls("stream")
    assert ("(Size first: " in sent.args[0]) is not by_card
    assert bool(model.asked) is not by_card


@pytest.mark.asyncio
async def test_a_plan_of_steps_is_not_told_to_split(builder, model, tmp_path, monkeypatch):
    """The planner's reply is read as one JSON object. Its steps are what runs side by side."""
    sent: list[str] = []

    async def _stream(prompt: str, *_args: Any, **_kwargs: Any):
        sent.append(prompt)
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text='{"steps": [{"title": "one"}]}')
        yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn")

    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(MagicMock(stream=_stream), True, False))
    sessions.reset = AsyncMock()
    monkeypatch.setattr("kiro_crew.context.inherit_session_memory", AsyncMock(return_value=""))

    await task_planner.decompose(TASK, sessions, builder, work_dir=str(tmp_path), task_id="t1")

    (message,) = sent
    assert TASK in message and "(Size first: " not in message and model.asked == []


def test_the_words_somebody_wrote_are_what_is_sized(build, model):
    """A turn of Kiro Crew's own words, such as a finished sub-agent's report, holds none."""
    report = "[Subagent completion event] the German guide is done"
    assert "Size estimate" not in build(report, skill_trigger_text="")
    assert model.asked == []
    build(f"{report}\n{TASK}", skill_trigger_text=TASK)
    assert [text for text, _ in model.asked] == [TASK]


@pytest.mark.parametrize("notices", ["", "[a sub-agent of this chat finished]\n"])
def test_a_turn_the_person_stopped_is_not_sized_with_the_next_one(
    build, builder, model, monkeypatch, notices
):
    """A channel puts the stopped turn in front of the next message. The decision model is
    sent neither its words nor the notices a dashboard tab had queued."""
    monkeypatch.setattr(builder, "_read_tab_notices", lambda *_args: notices)
    stopped = "[The user stopped this turn] Draft my letter to Ana"

    message = build(
        f"{stopped}\n\n{TASK}", "telegram:1:2", tab_notices=[], **typed_text_span(stopped, TASK)
    )

    assert stopped in message
    assert [text for text, _ in model.asked] == [TASK]


GLOSSARY = TransformHook(pattern="guides", prefix="Use the glossary.", suffix="Keep the tables.")


@pytest.mark.parametrize(
    "on_message",
    [
        lambda text: HookManager(HooksConfig(transforms=[GLOSSARY])).on_message(text),
        lambda _text: HookResult.modify("Translate the guides of the customer into German"),
    ],
    ids=["a transform", "a rewrite"],
)
def test_a_message_that_a_hook_changed_is_not_asked_about(
    build, builder, model, monkeypatch, on_message
):
    """The agent acts on the hook's text, which is not the request alone. It sizes that by the
    paragraph, and ``context_assembly/turn_message.py`` sends the decision model neither text."""
    build()
    assert [text for text, _ in model.asked] == [TASK]
    model.asked.clear()

    monkeypatch.setattr(builder.hooks, "on_message", on_message)
    message = build()
    assert model.asked == [] and "Size estimate" not in message
    assert message.count(sizing.SIZE_FIRST_GUIDANCE.strip()) == 1


@pytest.mark.parametrize(
    "line",
    [
        _SEND_PROVENANCE.format(caller="chat-1-1790000000", via="session_send"),
        _SEND_PROVENANCE.format(caller="dashboard:member-ops", via=BROADCAST_VIA),
        HEADLESS_MARKER.format(run_id="run_1-a"),
    ],
)
def test_a_line_the_gateway_wrote_is_not_part_of_the_request(build, model, line):
    message = build(line + TASK)
    assert [text for text, _ in model.asked] == [TASK]
    assert message.endswith(f"{sizing.SPLIT_LINE}{HEADER}{line}{TASK}")


@pytest.mark.parametrize(
    "text",
    [
        f"{_QUOTED_PROVENANCE} chat-1 via session_send]\n\n{TASK}",
        f"{TASK}\n\n{HEADLESS_MARKER.format(run_id='r1')}and the index page",
        f"[sent by session chat-1 via session_send] {TASK}",
    ],
    ids=["a defanged copy", "further down", "no blank line after it"],
)
def test_a_look_alike_stays_in_the_request(build, model, text):
    build(text)
    assert [asked for asked, _ in model.asked] == [text]


@pytest.mark.parametrize("tab_open", [False, True], ids=["no tab", "tab open"])
@pytest.mark.parametrize(
    ("session_key", "trigger", "kwargs", "waits"),
    [
        pytest.param(CHAT, "user", {"directive_user_origin": True}, True, id="dashboard person"),
        pytest.param(CHAT, "user", {}, True, id="channel person in a dashboard chat"),
        pytest.param(CHAT, "monitor", {}, False, id="a loop's wake in a chat"),
        pytest.param(SLACK, None, {"slack_sender": "U1"}, True, id="slack person"),
        pytest.param(SLACK, "monitor", {}, False, id="a loop's wake in a slack thread"),
        pytest.param(DISCORD, "user", {}, True, id="discord person"),
        pytest.param(DISCORD, "monitor", {}, False, id="a loop's wake on discord"),
        pytest.param(SLACK, None, BOT_POST, False, id="trusted bot"),
        # Shared Crew's admission runs every Slack message as a person's.
        pytest.param(SLACK, "user", BOT_POST, False, id="trusted bot, admitted"),
        pytest.param("cron:job-1", None, {"interactive": False}, False, id="job"),
        pytest.param("wf:run-1:0", "user", {"interactive": False}, False, id="workflow step"),
    ],
)
def test_a_person_waits_for_a_turn_they_started(
    build, model, unasked, monkeypatch, session_key, trigger, kwargs, waits, tab_open
):
    """Who started the turn decides it, and a tab that shows the session does not."""
    tabs = frozenset({session_key} if tab_open else ())
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", tabs)
    assert _asked_as(model, build, trigger, session_key=session_key, **kwargs) is waits
    assert model.asked[0][1]["session_key"] == session_key


@pytest.mark.parametrize("session_key", [CHAT, "telegram:1:2"])
@pytest.mark.parametrize("trigger", [None, *usage_attrs.TRIGGER_SOURCE_VALUES])
def test_only_a_start_that_names_a_machine_says_that_nobody_waits(
    build, model, trigger, session_key
):
    """A start that nothing names can be a person's: a message they sent over a channel as
    its chat moved to another session, for one. ``system`` is Kiro Crew's own words, and a
    person's click starts some of those."""
    waits = trigger in {None, "user", "app", "system", "other"}
    assert _asked_as(model, build, trigger, session_key=session_key) is waits


def _asked_as(model: _Model, build: Any, trigger: str | None, **kwargs: Any) -> bool:
    """Build a turn that *trigger* started; whether the model was asked as for a person."""

    def _turn() -> None:
        if trigger:
            usage_attrs.set_current_trigger(trigger)
        build(**kwargs)

    copy_context().run(_turn)
    ((_, asked),) = model.asked
    return asked["person_waits"]


#: What the gateway writes on the row of a message another session sent.
SENT = {"relay": {"senderKey": "chat-9", "via": "session_send"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "row", "waits"),
    [
        pytest.param({"_directive_user_origin": True}, {}, True, id="typed in the dashboard"),
        # ``turn_stop``: Run now, on a card that the restart put back.
        pytest.param({"_turn_provenance_restored": True}, SENT, True, id="a card after a restart"),
        # ``chat_regenerate``: another session's message, answered again for the person.
        pytest.param({"_message_is_typed": False}, SENT, True, id="Regenerate"),
        # ``session_deliver``, for a channel that runs as its own server.
        pytest.param(
            {"_sound_automation": True, "_outside_text": True, "_listed_sender": True},
            {},
            True,
            id="sent over a channel server",
        ),
        # ``queue_drain``: a person's message and another session's, run as one turn.
        pytest.param({"_sound_automation": False}, SENT, True, id="a mixed batch"),
        # ``taskrunner``: the gateway writes the first words of the chat the button opens.
        pytest.param({"_turn_actor": "gateway"}, {}, True, id="Chat on a project run"),
        pytest.param({"_sound_automation": True}, SENT, False, id="sent by another session"),
        pytest.param({"_directive_self_wake": True}, {}, False, id="a loop's wake"),
        pytest.param({"_turn_actor": "cron"}, {}, False, id="a script job's message"),
    ],
)
async def test_a_chat_turn_says_whether_a_person_waits(builder, model, kwargs, row, waits):
    """Real turns, with the row and the arguments that each way into a chat gives them."""

    def _with_row(ctx: TurnContext) -> None:
        _build_with(ctx, builder)
        ctx.slot.append("user", TASK, "msg msg-u", meta=dict(row))

    await run_turn(TurnScript(message=TASK, user_row=False, setup=_with_row, run_kwargs=kwargs))
    ((text, asked),) = model.asked
    assert (text, asked["person_waits"]) == (TASK, waits)


@pytest.mark.asyncio
async def test_nobody_waits_for_a_message_from_a_session_that_may_not_vouch(
    builder, model, monkeypatch
):
    """Through the real send. It hands on a live sender key for the owner's chat that
    created the target alone, so a Bot's message comes without one: the row still says who
    sent it."""
    monkeypatch.setattr(session_control, "session_control_enabled", lambda: True)

    async def _send(ctx: TurnContext) -> None:
        _build_with(ctx, builder)
        sender = ctx.state.get_or_create_slot("chat-9")
        sent = await session_control.send_to_target(
            ctx.state,
            caller_session_key=slot_history_key(sender),
            target=ctx.slot.key,
            message=TASK,
        )
        assert sent["started"]
        await ctx.slot.task

    reply = [AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."), AcpEvent(kind=EVENT_COMPLETE)]
    await run_turn(TurnScript(events=reply, message="thanks", setup=_send))
    text, asked = model.asked[0]
    assert (text, asked["person_waits"]) == (TASK, False)


@pytest.mark.asyncio
async def test_a_sessions_message_is_no_persons_when_it_runs_again(builder, model):
    """The engine died before any output, so the gateway queues the same message again. The
    row of the second attempt is a replay's, which names no sender."""
    words = _SEND_PROVENANCE.format(caller="chat-9", via="session_send") + TASK

    def _sent(ctx: TurnContext) -> None:
        _build_with(ctx, builder)
        ctx.slot.append("user", words, "msg msg-u", meta=dict(SENT))

    first = await run_turn(
        TurnScript(
            events=[Raise(AcpProcessDied("gone"))],
            message=words,
            user_row=False,
            setup=_sent,
            run_kwargs={"_sound_automation": True},
        )
    )
    await _run_next(first, builder)
    assert [(text, asked["person_waits"]) for text, asked in model.asked] == [(TASK, False)] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["another session", "a person over a channel server"])
async def test_messages_run_as_one_turn_are_judged_one_by_one(builder, model, monkeypatch, second):
    """Their one row names no sender, and every one of them came marked as automation."""
    monkeypatch.setattr(session_control, "session_control_enabled", lambda: True)

    async def _send(ctx: TurnContext) -> None:
        for name in ("chat-8", "chat-9") if second == "another session" else ("chat-8",):
            sender = ctx.state.get_or_create_slot(name)
            await session_control.send_to_target(
                ctx.state,
                caller_session_key=slot_history_key(sender),
                target=ctx.slot.key,
                message=TASK,
            )
        if second != "another session":
            person = session_deliver.peer(steer=False, outside_text=True, listed=True)
            await session_deliver.deliver(ctx.state, ctx.slot, "And the fourth one", person)
        assert len(ctx.slot._queue) == 2

    reply = [Do(_send), AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done.")]
    first = await run_turn(
        TurnScript(events=[*reply, AcpEvent(kind=EVENT_COMPLETE)], message="thanks"),
        config={"dashboard": {"merge_queued_messages": True}},
    )
    await _run_next(first, builder)
    ((_, asked),) = model.asked
    assert asked["person_waits"] is (second != "another session")


async def _run_next(ended: TurnRecord, builder: Any) -> None:
    """Run the turn that the queue started when *ended* was over, as it was handed on."""
    (handed_on,) = ended.successors

    def _with_its_row(ctx: TurnContext) -> None:
        _build_with(ctx, builder)
        ctx.slot.messages.append(handed_on.kwargs["_current_message"])

    await run_turn(
        TurnScript(
            message=handed_on.args[0],
            user_row=False,
            setup=_with_its_row,
            run_kwargs=handed_on.kwargs,
        )
    )


def _build_with(ctx: TurnContext, builder: Any) -> None:
    ctx.state.context_builder = builder
    builder.dashboard_state = ctx.state


def test_the_lines_give_the_work_the_last_word():
    """The model saw the words of the request and none of the work behind them."""
    for line in (sizing.SPLIT_LINE, sizing.WHOLE_LINE):
        assert line.startswith("[Size estimate from the decision model: ")
        assert line.endswith("]\n") and line.count("\n") == 1
        assert "the work" in line
        assert len(line) <= 300
