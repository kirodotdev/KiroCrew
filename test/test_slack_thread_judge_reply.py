"""In a Conductor thread people discuss in, the agent judges whether a reply is for it.

Three people talked to each other in a Conductor thread. None of their replies
@-mentioned the bot, each one reached the conductor as a turn, and it answered every
one. A reply that names the bot nowhere, in a Conductor thread someone besides the
owner has written in, now runs a turn that is told to judge who the message is for,
and that turn may end with ``nothing_to_do`` and leave nothing in the thread. A
message that mentions the bot, a thread's first message, and a thread only the owner
writes in keep the turn they had.

Every name and id below is made up.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from shared_crew_speaker_helpers import use_crew
from test_responsive_chat import _busy
from test_shared_crew_speaker_prompts import _turn_state
from test_slack_mirror_quiet_end_reply import _THREAD_WRITES, _quiet_end, _run_linked
from test_user_resolution_fallback import _make_orch
from turn_harness import TurnContext

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_delivery import MIRROR_REPLY_ONLY_META_KEY
from kiro_crew.dashboard.chat_handlers import RESERVED_ROW_META_KEYS
from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND
from kiro_crew.dashboard.session_control_parts import code_channel_exemption as exemption
from kiro_crew.dashboard.session_directive_apply_slot import QUIET_END_REFUSED_USER_TURN
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.slack import events as slack_events
from kiro_crew.slack import events_inbound, handler, midturn
from kiro_crew.slack.code_channels import thread_runtime
from kiro_crew.slack.events import SeenCache, _route_message
from kiro_crew.slack.events_queue import _dispatch_queued
from kiro_crew.slack.handler import LinkedRoute
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.asyncio

BOT = "U0BOT0001"
OWNER = "U0OWNER01"
ALICE = "U0ALICE01"
CHANNEL = "C0ROOM001"
THREAD = "1700000000.000100"

TALK = "The crew login should be the same as your Kiro login"
ASK = f"<@{BOT}> let us create one feature"


@pytest.fixture(autouse=True)
def _bot_and_authors(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    # Through the facade: the events owners share the name, and a patch on one of them
    # would be undone onto all of them.
    _floor_monkeypatch.setattr(slack_events, "validated_self_user_id", lambda: BOT)
    exemption.forget_senders()
    yield
    exemption.forget_senders()


@pytest.fixture
def thread(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, AsyncMock]:
    """The conductor's session of one Conductor thread, with the turn it would start recorded."""
    use_crew(monkeypatch)
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("conductor-chat")
    state.get_linked_slot = lambda _ts: slot
    monkeypatch.setattr(handler, "_dashboard_state", state)
    monkeypatch.setattr(handler, "_owner_id", OWNER)
    monkeypatch.setattr(handler, "is_shared_user", lambda user: user == ALICE)
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)
    monkeypatch.setattr(
        thread_runtime, "conductor_thread_of", lambda s, *_a: object() if s is slot else None
    )
    run = AsyncMock()
    monkeypatch.setattr("kiro_crew.dashboard.chat._run_chat", run)
    return state, slot, run


async def _send(user: str, text: str, *, ts: str = "1700000000.000200") -> LinkedRoute:
    """One typed Slack reply, as the event route hands it to the linked route."""
    typed = await midturn.take_override(
        SimpleNamespace(slack=None),
        CHANNEL,
        THREAD,
        ts,
        user,
        text,
        steerable=user == OWNER,
        unaddressed=events_inbound._unaddressed_reply(
            text, channel=CHANNEL, thread_ts=THREAD, msg_ts=ts, is_mention=False
        ),
    )
    assert typed is not None
    return await handler.route_linked_thread(
        typed, f"slack:{THREAD}", user, CHANNEL, AsyncMock(), THREAD
    )


async def _started(slot: Any, run: AsyncMock) -> dict[str, Any]:
    """What the route gave the turn it started, as the keyword inputs a turn runs on."""
    await finished(asyncio.shield(slot.task), "the routed turn")
    slot.task = None
    given = run.await_args.kwargs
    return {
        "_directive_user_origin": given["_directive_user_origin"],
        "_directive_channel_origin": given["_directive_channel_origin"],
        "_mirror_reply_only": given.get("_mirror_reply_only", False),
    }


async def _run_turn(events: list[AcpEvent], message: str, run_kwargs: dict[str, Any]) -> Any:
    """Run those inputs as a real turn in a linked thread: what Slack got, and the prompt."""
    builder = MagicMock()
    builder.build_message = MagicMock(return_value=(message, None))
    builder.ensure_store = AsyncMock(return_value=object())

    def _with_builder(ctx: TurnContext) -> None:
        ctx.state.context_builder = builder

    slack, record = await _run_linked(
        events, message=message, run_kwargs=run_kwargs, prepare=_with_builder
    )
    assert record.stop_reason == STOP_REASON_END_TURN, record.stop_reason
    writes = [(name, args) for name, args in slack.calls if name in _THREAD_WRITES]
    return slack, writes, builder.build_message.call_args.kwargs, record


# ── the report: people talking to each other get no reply ──────────────────────


@pytest.mark.parametrize(
    "text",
    [TALK, "This", "I agree, the login is the same. What do <@U0OTHER01> and <@U0OTHER02> think?"],
    ids=["the report", "one word", "other people mentioned at the end"],
)
async def test_an_unmentioned_shared_users_message_is_judged_and_a_quiet_end_posts_nothing(
    thread: tuple[Any, Any, AsyncMock], text: str
) -> None:
    _state, slot, run = thread
    assert await _send(ALICE, text) is LinkedRoute.ROUTED
    inputs = await _started(slot, run)
    assert inputs["_mirror_reply_only"] is True
    _slack, writes, prompt, record = await _run_turn(_quiet_end("people talking"), text, inputs)
    assert prompt.get("judge_reply") is True  # the turn is told to judge first
    # 1. nothing_to_do is accepted: no refusal row.
    assert not [row for row in record.window if QUIET_END_REFUSED_USER_TURN in str(row)]
    # 2. The empty-reply recovery does not fire: no retry is queued after it.
    assert not record.successors
    assert not [row for row in record.window if "automatic recovery" in str(row)]
    # 3. Nothing reaches the thread: no text, no note, no placeholder, no step list.
    assert writes == []


async def test_a_message_that_mentions_the_bot_never_gets_the_quiet_option_and_is_answered(
    thread: tuple[Any, Any, AsyncMock],
) -> None:
    _state, slot, run = thread
    assert await _send(ALICE, TALK) is LinkedRoute.ROUTED  # the thread is a discussion
    await _started(slot, run)
    assert await _send(ALICE, ASK) is LinkedRoute.ROUTED
    inputs = await _started(slot, run)
    assert inputs["_mirror_reply_only"] is False
    answer = [
        *_quiet_end("not for me")[:-1],
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="I will build it."),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    slack, _writes, prompt, record = await _run_turn(answer, ASK, inputs)
    assert "judge_reply" not in prompt
    refused = [row for row in record.window if QUIET_END_REFUSED_USER_TURN in str(row)]
    assert refused, record.window  # the quiet end is refused: the person is owed a reply
    assert "I will build it." in slack.posts()


@pytest.mark.parametrize("is_mention", [False, True], ids=["the plain copy", "the app_mention"])
async def test_either_copy_slack_sends_of_a_mention_is_addressed(is_mention: bool) -> None:
    # The app_mention copy reaches the route with its leading mention already cut.
    text = "let us create one feature" if is_mention else ASK
    assert not events_inbound._unaddressed_reply(
        text, channel=CHANNEL, thread_ts=THREAD, msg_ts="1700000000.000200", is_mention=is_mention
    )
    assert not events_inbound._unaddressed_reply(  # named in passing, not at the start
        f"what does <@{BOT}> think?",
        channel=CHANNEL,
        thread_ts=THREAD,
        msg_ts="1700000000.000200",
        is_mention=False,
    )


# ── what reaches the agent as before ───────────────────────────────────────────


async def test_the_first_message_of_a_thread_reaches_the_agent_as_before(
    thread: tuple[Any, Any, AsyncMock],
) -> None:
    _state, slot, run = thread
    exemption.note_channel_sender(slot, ALICE)
    # A top-level message, and one that is its thread's own root, are never replies.
    for thread_ts in (None, THREAD):
        assert not events_inbound._unaddressed_reply(
            TALK, channel=CHANNEL, thread_ts=thread_ts, msg_ts=THREAD, is_mention=False
        )
    # A goal sent as a reply opens the Conductor thread: its turn is the conductor's.
    midturn.set_inbound(midturn.Inbound("2.0", None, False, THREAD, ALICE, "", True))
    midturn.mark_addressed()
    assert (
        await handler.route_linked_thread(
            TALK, f"slack:{THREAD}", ALICE, CHANNEL, AsyncMock(), THREAD
        )
        is LinkedRoute.ROUTED
    )
    assert (await _started(slot, run))["_mirror_reply_only"] is False


async def test_the_owners_direct_question_with_no_mention_reaches_the_agent_as_before(
    thread: tuple[Any, Any, AsyncMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    _state, slot, run = thread
    question = "which login does the crew use?"
    # A thread only the owner writes in is a conversation with the agent.
    assert await _send(OWNER, question) is LinkedRoute.ROUTED
    assert (await _started(slot, run))["_mirror_reply_only"] is False
    # And a reply sent while its turn runs still steers into it.
    _busy(slot)
    steer = AsyncMock(return_value=midturn.LINKED_DONE)
    monkeypatch.setattr(midturn, "steer_linked", steer)
    assert await _send(OWNER, "the one for Kiro, I mean", ts="3.0") is LinkedRoute.ROUTED
    assert steer.await_count == 1
    slot.task.cancel()


async def test_the_owners_question_in_a_discussion_is_judged_and_its_answer_is_posted(
    thread: tuple[Any, Any, AsyncMock],
) -> None:
    _state, slot, run = thread
    assert await _send(ALICE, TALK) is LinkedRoute.ROUTED
    await _started(slot, run)
    question = "which login does the crew use?"
    assert await _send(OWNER, question, ts="3.0") is LinkedRoute.ROUTED
    inputs = await _started(slot, run)
    assert inputs["_mirror_reply_only"] is True
    answer = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Your Kiro login."),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    slack, writes, prompt, _record = await _run_turn(answer, question, inputs)
    assert prompt.get("judge_reply") is True
    assert slack.posts() == ["Your Kiro login."] and len(writes) == 1  # the answer, alone


# ── nearby inputs that reach the same code ─────────────────────────────────────


async def test_a_thread_that_is_not_a_conductor_thread_keeps_its_turn(
    thread: tuple[Any, Any, AsyncMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A thread linked to a dashboard chat, a code channel, a Channel Conductor, a Bot's thread.
    _state, slot, run = thread
    monkeypatch.setattr(thread_runtime, "conductor_thread_of", lambda *_a: None)
    assert await _send(ALICE, TALK) is LinkedRoute.ROUTED
    assert (await _started(slot, run))["_mirror_reply_only"] is False


async def test_a_buttons_answer_is_never_judged(thread: tuple[Any, Any, AsyncMock]) -> None:
    _state, slot, run = thread
    exemption.note_channel_sender(slot, ALICE)
    routed = await handler.route_linked_thread(
        "List 2", f"slack:{THREAD}", ALICE, CHANNEL, AsyncMock(), THREAD, interpret_commands=False
    )
    assert routed is LinkedRoute.ROUTED
    assert (await _started(slot, run))["_mirror_reply_only"] is False


@pytest.mark.parametrize(
    ("event", "unaddressed"),
    [
        ({"channel": CHANNEL, "thread_ts": THREAD, "text": TALK}, True),
        ({"channel": CHANNEL, "thread_ts": THREAD, "text": ASK}, False),
        ({"channel": CHANNEL, "thread_ts": THREAD, "text": f"!queue {TALK}"}, False),
        ({"channel": "D0DM00001", "thread_ts": THREAD, "text": TALK}, False),
        ({"channel": "D0DM00001", "text": TALK}, False),
    ],
    ids=["a thread reply", "a mention", "a !queue word", "a reply in a DM", "a DM message"],
)
async def test_the_event_route_tells_the_linked_route_what_it_read(
    event: dict[str, str], unaddressed: bool
) -> None:
    orch = _make_orch()
    taken: list[midturn.Inbound | None] = []

    async def handle(*_args: Any, **_kwargs: Any) -> None:
        taken.append(midturn.take_inbound())

    with (
        patch("kiro_crew.slack.events.handle_message", handle),
        patch("kiro_crew.slack.events.is_allowed_user", return_value=True),
        patch("kiro_crew.slack.events._thread_follow_admits", return_value=True),
    ):
        await _route_message(
            orch,
            {"user": OWNER, "ts": "1700000000.000200", "team": "T0TEAM", **event},
            SeenCache(),
            is_mention=False,
        )
        await finished(asyncio.gather(*orch._handler_tasks), "the handler task")
    [inbound] = taken
    assert inbound is not None and inbound.unaddressed is unaddressed


async def test_a_reply_with_no_known_bot_id_is_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(slack_events, "validated_self_user_id", lambda: "")
    assert not events_inbound._unaddressed_reply(
        TALK, channel=CHANNEL, thread_ts=THREAD, msg_ts="1700000000.000200", is_mention=False
    )


async def test_a_reply_from_slacks_own_queue_keeps_what_the_route_read() -> None:
    orch = _make_orch()
    orch.slack.remove_reaction = AsyncMock()
    taken: list[midturn.Inbound | None] = []

    async def handle(*_args: Any, **_kwargs: Any) -> None:
        taken.append(midturn.take_inbound())

    entry = {"channel": CHANNEL, "thread_ts": THREAD, "sender_id": ALICE, "unaddressed": True}
    with patch("kiro_crew.slack.events.handle_message", handle):
        await finished(
            _dispatch_queued(orch, f"slack:{THREAD}", "2.0", TALK, entry), "the queued reply"
        )
    assert taken == [midturn.Inbound("2.0", None, False, THREAD, ALICE, "", True)]


async def test_a_reply_sent_while_a_turn_runs_waits_for_its_own_turn(
    thread: tuple[Any, Any, AsyncMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    _state, slot, _run = thread
    exemption.note_channel_sender(slot, ALICE)
    _busy(slot)
    steer = AsyncMock(return_value=midturn.LINKED_DONE)
    monkeypatch.setattr(midturn, "steer_linked", steer)
    # Steered into the running turn it would be answered there; queued, it is judged alone.
    assert await _send(OWNER, "I think Alice is right") is LinkedRoute.ROUTED
    assert steer.await_count == 0
    [entry] = slot._queue
    assert entry["meta"][MIRROR_REPLY_ONLY_META_KEY] is True
    # Words a person puts in its place in the dashboard are theirs: they are answered.
    assert slot.queue_edit_by_id(entry["id"], "the editor's own words")
    assert MIRROR_REPLY_ONLY_META_KEY not in slot._queue[0]["meta"]
    slot.task.cancel()


@pytest.mark.parametrize(
    ("reply_only", "from_slack", "from_dashboard", "optional"),
    [
        (True, False, False, True),
        (True, True, False, False),
        (True, False, True, False),
        (False, False, False, False),
    ],
    ids=[
        "an unaddressed reply",
        "a Slack message steered into it",
        "a dashboard message steered into it",
        "any other turn",
    ],
)
async def test_a_message_a_person_steered_into_the_turn_is_owed_a_reply(
    reply_only: bool, from_slack: bool, from_dashboard: bool, optional: bool
) -> None:
    turn = SimpleNamespace(
        _mirror_reply_only=reply_only,
        _person_steered_turn=from_dashboard,
        slot=SimpleNamespace(_turn_channel_narrowed=from_slack),
    )
    assert chat_runner._directive_reply_optional(turn) is optional


@pytest.mark.parametrize("channel_origin", [True, False], ids=["channel", "heartbeat"])
@pytest.mark.parametrize("steer", ["none", "slack", "dashboard"])
async def test_an_empty_turns_retry_keeps_the_reply_owed_to_a_person(
    monkeypatch: pytest.MonkeyPatch, channel_origin: bool, steer: str
) -> None:
    recovery_metas: list[dict[str, Any]] = []
    real_open = chat_runner._turn_open

    async def _open(turn: Any) -> Any:
        result = await real_open(turn)
        # Set the admitted-steer state after entry resets the preceding turn's flags.
        turn.slot._turn_channel_narrowed = steer == "slack"
        turn._person_steered_turn = steer == "dashboard"
        return result

    monkeypatch.setattr(chat_runner, "_turn_open", _open)

    def _record_recoveries(ctx: TurnContext) -> None:
        real_insert = type(ctx.slot).queue_insert

        def _insert(self: Any, index: int, content: str, *args: Any, **kwargs: Any) -> str:
            if kwargs.get("kind") == SYNTHETIC_RECOVERY_KIND:
                recovery_metas.append(dict(kwargs.get("meta") or {}))
            return real_insert(self, index, content, *args, **kwargs)

        monkeypatch.setattr(type(ctx.slot), "queue_insert", _insert)

    _slack, record = await _run_linked(
        [AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)],
        message=TALK if channel_origin else "[Heartbeat]\ncheck in",
        run_kwargs={
            "_directive_channel_origin": channel_origin,
            "_directive_user_origin": channel_origin,
            "_mirror_reply_only": True,
            "_synthetic_payload": not channel_origin,
            "_turn_actor": "user" if channel_origin else "gateway",
            "_text_injected": not channel_origin,
        },
        prepare=_record_recoveries,
    )
    assert record.stop_reason == STOP_REASON_END_TURN, record.stop_reason
    reply_only = not channel_origin or steer == "none"
    [entry_meta] = recovery_metas
    if reply_only:
        assert entry_meta[MIRROR_REPLY_ONLY_META_KEY] is True
    else:
        assert MIRROR_REPLY_ONLY_META_KEY not in entry_meta
    [retry] = record.successors
    assert retry.kwargs["_synthetic_recovery_turn"] is True
    assert retry.kwargs.get("_mirror_reply_only", False) is reply_only


@pytest.mark.parametrize(
    ("text", "unaddressed"),
    [(TALK, True), (f"!queue {TALK}", False)],
    ids=["a thread reply", "a !queue word"],
)
async def test_a_reply_put_on_slacks_own_queue_carries_what_the_route_read(
    text: str, unaddressed: bool
) -> None:
    orch = _make_orch()
    orch._session_tasks = {THREAD: MagicMock()}  # a handler task holds the thread
    orch.sessions.enqueue = MagicMock(return_value=True)
    event = {"user": OWNER, "ts": "1700000000.000200", "team": "T0TEAM", "channel": CHANNEL}
    with (
        patch("kiro_crew.slack.events.is_allowed_user", return_value=True),
        patch("kiro_crew.slack.events._thread_follow_admits", return_value=True),
        patch("kiro_crew.slack.events.steer_if_busy", AsyncMock(return_value=False)),
    ):
        await _route_message(
            orch, {**event, "thread_ts": THREAD, "text": text}, SeenCache(), is_mention=False
        )
    assert orch.sessions.enqueue.call_args.kwargs["unaddressed"] is unaddressed


async def test_a_dashboard_send_cannot_mark_itself_as_one_that_may_go_unanswered() -> None:
    assert MIRROR_REPLY_ONLY_META_KEY in RESERVED_ROW_META_KEYS


async def test_the_note_sits_by_the_request_and_only_on_a_judged_turn(tmp_path: Any) -> None:
    # Read at call time, so the module still collects on a tree without the note.
    from kiro_crew.slack.sender_label import JUDGE_NOTE

    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )
    judged, _ = builder.build_message(TALK, False, "slack:1.0", resumed=True, judge_reply=True)
    assert judged.count(JUDGE_NOTE) == 1
    assert judged.index(JUDGE_NOTE) < judged.index("[CURRENT USER REQUEST")
    plain, _ = builder.build_message(TALK, False, "slack:1.0", resumed=True)
    assert JUDGE_NOTE not in plain
