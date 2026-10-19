"""A channel Stop while the chat's message still waits in Shared Crew fair admission.

With fair admission on and the Crew at capacity, a channel message waits in
``turn_gate.run_channel_turn`` before its turn starts, so it holds no session
and ``is_busy`` reads False. The session manager records a Stop only for a key
with a live session, which a chat's first message does not have while it
waits. These tests drive the real ``run_channel_turn`` against a real
``AdmissionService`` over a work store in ``tmp_path``, entered the way each
channel enters it, and the Stop each channel sends:

* Telegram: the real ``TelegramDispatcher.handle_message`` for the message and
  for ``/stop`` (``stop_running_turn``, which Discord and Teams share).
* ``ChannelTurns`` (Discord, Teams, Webex, iMessage): ``channel_fair_admission``
  with the Stop made through ``note_user_stop``, as Webex and iMessage do.
* WhatsApp and Signal: ``channel_fair_admission`` and the real ``_handle_stop``.
* Slack: ``run_slack_message`` with the Stop ``!stop`` makes, naming the
  thread itself or the session the thread is linked to.

Faked: the turn body and a session manager with no live session; the last case
fakes the cancel and its admissions to force the start-during-a-cancel order.

* A Stop during the wait ends the message at once, before the Crew frees: its
  work is ``cancelled``, ``cancelled_by_user``, it never runs, and no capacity
  note is sent.
* The Stop is the caller's: on one shared key (a unified DM) another sender's
  waiting message still runs once.
* WhatsApp's operator Stop addresses the conversation, so it ends a group
  member's message waiting under the members' bucket.
* A Stop on another conversation, a Stop under another owner, and a Stop while
  a monitor wake waits, leave the waiting turn to run once.
* A Stop never cancels a waiting message that started while it cancelled an
  earlier one.
"""

from __future__ import annotations

import asyncio
import subprocess
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

import pytest
from telegram_helpers import _dispatcher, _dm

from kiro_crew.config.sections_shared_crew import effective_limits, shared_crew_config_from
from kiro_crew.messaging import channel_fair_admission
from kiro_crew.messaging.commands import note_user_stop
from kiro_crew.messaging.dispatch_contract import Verdict
from kiro_crew.messaging.link import DM_SCOPE_PER_CHANNEL_PEER
from kiro_crew.messaging.queue_drain import owner_token
from kiro_crew.shared_crew import admission_entry as entry
from kiro_crew.shared_crew import admission_gate as ag
from kiro_crew.shared_crew import turn_gate
from kiro_crew.shared_crew.admission import Liveness, OperationState, ReasonCode
from kiro_crew.shared_crew.containment import ContainmentReport, SliceManager
from kiro_crew.shared_crew.contracts import EnforcementLevel, Principal
from kiro_crew.shared_crew.work_store import WorkStore
from kiro_crew.signal_cli.transport_dispatch import SignalDispatcher
from kiro_crew.slack.events_queue import _entry_owner as _slack_owner
from kiro_crew.taskq import lanes
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.whatsapp.transport_dispatch import WhatsAppDispatcher

#: Bound, in seconds, on every wait a test releases itself.
BOUND = 30.0
S = OperationState
#: The session key a ``ChannelTurns`` conversation's turn and its Stop both name.
_KEY = "teams:alice:dm"
#: The token the sender of a ``ChannelTurns`` message is named by.
_OWNER = owner_token("teams", ("alice",))
#: A WhatsApp direct chat and a WhatsApp group.
_WA_DM = "447700900000@s.whatsapp.net"
_WA_GROUP = "120363000000000000@g.us"
#: A Slack thread, and the session key its messages are admitted under.
_TS = "1700000000.000100"
#: Every capacity note starts with this (``turn_gate.capacity_note``).
_CAPACITY = "did not start"


def _clear_registries() -> None:
    entry._PENDING_SLOTS.clear()
    turn_gate._UNADMITTED_RUNNING.clear()


@pytest.fixture(autouse=True)
def _clean_registries() -> Any:
    _clear_registries()
    yield
    _clear_registries()


@pytest.fixture
def service(tmp_path, monkeypatch) -> ag.AdmissionService:
    """A real admission service: one turn at a time per principal, two queued."""
    (tmp_path / "svc").mkdir()
    clock = ManualClock(start=80_000.0)
    store = WorkStore(
        TaskStore(tmp_path / "svc" / "t.db", clock=clock.time).open(), clock=clock.time
    )
    limits = effective_limits(
        shared_crew_config_from(
            {
                "admission_enabled": True,
                "principal_concurrency": 1,
                "crew_concurrency": 2,
                "principal_queue_depth": 2,
            }
        ),
        auto_crew_concurrency=8,
    )
    report = ContainmentReport(
        platform="linux",
        available=True,
        reason="",
        cpu=True,
        memory=True,
        pids=True,
        level=EnforcementLevel.BEST_EFFORT,
        hard_ready=True,
        slices_enabled=True,
    )
    svc = ag.AdmissionService(
        store,
        limits=limits,
        clock=clock.time,
        containment_probe=lambda: report,
        slices=SliceManager(
            runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
            systemctl="/usr/bin/systemctl",
        ),
        liveness=lambda ref: Liveness.STOPPED,
    )

    async def _current() -> ag.AdmissionService:
        return svc

    monkeypatch.setattr(ag, "current_service", _current)
    monkeypatch.setattr(ag, "_SERVICE", svc)
    monkeypatch.setattr(lanes, "_LANE_RESOLVER", svc.budget_for_session)
    return svc


@dataclass
class _Channel:
    """One channel's message, its Stop, what its turn body ran and the notes it sent."""

    send: Callable[[], Awaitable[Any]]
    stop: Callable[[], Awaitable[Any]]
    ran: list[str]
    notes: Callable[[], list[str]]
    #: Whether the message's wait is a person's a Stop can reach (it names an owner).
    stoppable: bool = True


def _no_live_session() -> Any:
    """A session manager with no live session: ``note_stop`` records nothing, as the real one."""
    return SimpleNamespace(note_stop=lambda key: False, stop_generation=lambda key: 0)


class _Turns:
    """The part of ``ChannelTurns`` that ``channel_fair_admission.run_admitted`` reads."""

    def __init__(self, channel: str) -> None:
        self.channel = channel
        self.ran: list[str] = []
        self.notes: list[str] = []

    async def _run(self, asker: Any, text: str, source: Any, **kwargs: Any) -> Verdict:
        self.ran.append(text)
        return Verdict.ANSWERED

    def _outcome(self, verdict: Verdict, monitor: Any, **kwargs: Any) -> Verdict:
        return verdict

    async def source(self, _quiet: bool) -> Any:
        async def _chunk(text: str) -> None:
            self.notes.append(text)

        async def _done() -> None:
            return None

        return SimpleNamespace(on_text_chunk=_chunk, on_done=_done)


def _channel_turns(
    channel: str = "teams",
    stop_key: str = _KEY,
    *,
    key: str = _KEY,
    owner: str = _OWNER,
    stop_owner: str = _OWNER,
    **kwargs: Any,
) -> _Channel:
    turns = _Turns(channel)
    sessions = _no_live_session()

    async def _send() -> Any:
        asker = SimpleNamespace(session_key=key, owner=owner)
        return await channel_fair_admission.run_admitted(
            turns, asker, "hello", turns.source, **kwargs
        )

    async def _stop() -> None:
        await note_user_stop(sessions, stop_key, stop_owner)

    return _Channel(
        send=_send,
        stop=_stop,
        ran=turns.ran,
        notes=lambda: turns.notes,
        stoppable=bool(owner) and "monitor" not in kwargs,
    )


def _telegram_chats(*uids: str, dm_scope: str = DM_SCOPE_PER_CHANNEL_PEER) -> list[_Channel]:
    """One Telegram DM per *uids*, each sender's message and own ``/stop``, on one dispatcher."""
    d, client, sessions = _dispatcher({int(uid) for uid in uids}, dm_scope=dm_scope)
    sessions.note_stop = lambda key: False  # type: ignore[attr-defined]
    sessions.stop_generation = lambda key: 0  # type: ignore[attr-defined]
    ran: dict[str, list[str]] = {uid: [] for uid in uids}

    async def _run_turn(msg: Any, text: str, **kwargs: Any) -> bool:
        ran[str(msg.user_id)].append(text)
        return False

    d._run_turn = _run_turn  # type: ignore[method-assign]

    def _chat(uid: str) -> _Channel:
        return _Channel(
            send=lambda: d.handle_message(_dm("hello", uid)),
            stop=lambda: d.handle_message(_dm("/stop", uid)),
            ran=ran[uid],
            notes=lambda: [
                str(sent[0])
                for sent, chat in zip(client.sent, client.send_chats)
                if _CAPACITY in str(sent[0]) and str(chat) == uid
            ],
        )

    return [_chat(uid) for uid in uids]


def _telegram() -> _Channel:
    [chat] = _telegram_chats("7")
    return chat


def _whatsapp_dispatcher() -> WhatsAppDispatcher:
    """A dispatcher with only what its real ``_handle_stop`` and ``_session_key`` read.

    ``stop_turn`` finds no session, so nothing is running.
    """
    d = object.__new__(WhatsAppDispatcher)

    async def _stop_turn(key: str, **kwargs: Any) -> str:
        return "idle"

    async def _say(scope: str, text: str) -> None:
        return None

    d.sessions = SimpleNamespace(
        stop_turn=_stop_turn, note_stop=lambda key: False, is_busy=lambda key: False
    )
    d._conv = SimpleNamespace(current_gen=lambda scope: 0)
    d.cfg = SimpleNamespace(messaging=SimpleNamespace(dm_scope=DM_SCOPE_PER_CHANNEL_PEER))
    d.agent = "main"
    d._say = _say  # type: ignore[method-assign]
    return d


def _whatsapp(scope: str = _WA_DM, *, operator: bool = True) -> _Channel:
    """A WhatsApp message on *scope* (the operator's, else a group member's) and ``/stop``."""
    d = _whatsapp_dispatcher()
    channel = _channel_turns(
        "whatsapp",
        key=d._session_key(scope, is_operator=operator),
        owner=owner_token("whatsapp", (scope,)),
    )
    return replace(channel, stop=lambda: d._handle_stop(scope))


#: A Signal sender (a number reserved for drama by Ofcom).
_SIGNAL_HANDLE = "+447700900001"


def _signal() -> _Channel:
    """A Signal message and the sender's ``/stop`` through the real ``_handle_stop``.

    ``stop_turn`` finds no session, so nothing is running.
    """
    d = object.__new__(SignalDispatcher)

    async def _stop_turn(key: str, **kwargs: Any) -> str:
        return "idle"

    async def _notify(handle: str, text: str) -> bool:
        return True

    d.sessions = SimpleNamespace(
        stop_turn=_stop_turn, note_stop=lambda key: False, is_busy=lambda key: False
    )
    d._conv = SimpleNamespace(current_gen=lambda handle: 0)
    d.cfg = SimpleNamespace(messaging=SimpleNamespace(dm_scope=DM_SCOPE_PER_CHANNEL_PEER))
    d.agent = "main"
    d._notify = _notify  # type: ignore[method-assign]
    channel = _channel_turns(
        "signal",
        key=d._session_key(_SIGNAL_HANDLE),
        owner=owner_token("signal", (_SIGNAL_HANDLE,)),
    )
    return replace(channel, stop=lambda: d._handle_stop(_SIGNAL_HANDLE))


def _slack(linked: str = "") -> _Channel:
    ran: list[str] = []
    posts: list[str] = []
    sessions = SimpleNamespace(
        note_stop=lambda key: False, get_session_for_thread=lambda ts: linked or None
    )

    async def _handle_message(**kwargs: Any) -> None:
        ran.append(kwargs["text"])

    async def _post(channel: str, text: str, ts: str) -> None:
        posts.append(text)

    args = {
        "slack": SimpleNamespace(post_message=_post),
        "sessions": sessions,
        "channel": "C1",
        "user_id": "U1",
        "thread_ts": _TS,
        "msg_ts": _TS,
        "text": "hello",
    }

    async def _stop() -> None:
        # ``!stop`` names the session the thread is linked to, else the thread.
        await note_user_stop(
            sessions, sessions.get_session_for_thread(_TS) or _TS, _slack_owner("U1", "C1")
        )

    return _Channel(
        send=lambda: turn_gate.run_slack_message(_handle_message, args),
        stop=_stop,
        ran=ran,
        notes=lambda: posts,
    )


_CHANNELS: dict[str, Callable[[], _Channel]] = {
    "telegram": _telegram,
    "channel-turns": _channel_turns,
    "whatsapp": _whatsapp,
    "signal": _signal,
    "slack": _slack,
    "slack-linked-thread": lambda: _slack(linked="dashboard:linked"),
}


def _queued(service: ag.AdmissionService) -> list[Any]:
    return [w for w in service._store.list_sync() if w.state is S.QUEUED]


def _wait_registered(work_id: str) -> bool:
    """Whether the waiting message behind *work_id* is registered for a Stop.

    The work is written ``queued`` inside the admission submit, before the
    turn registers its wait, so a Stop is sent only once this holds.
    """
    waits = getattr(entry, "_WAITING_CHANNEL_TURNS", None)
    if waits is None:
        # A tree without the registry (prove.py's revert): nothing to wait for.
        return True
    return any(
        admission.work is not None and admission.work.work_id == work_id
        for held in waits.values()
        for _owner, admission in held
    )


async def _stop_during_the_wait(
    service: ag.AdmissionService, channel: _Channel, *others: _Channel
) -> tuple[list[Any], list[Any]]:
    """Send *channel*'s message, then each of *others*', while the Crew is full.

    Then *channel*'s Stop, then free the Crew. Each message's work record right
    after the Stop returned (before the Crew freed), and once its turn returned.
    """
    await service.set_limits(replace(service.limits, crew_active=1))
    unknown = Principal.unknown().id
    release = asyncio.Event()

    async def _held() -> None:
        await asyncio.wait_for(release.wait(), 2 * BOUND)

    # The Crew's one place is taken by other work until *release* is set.
    holder = asyncio.ensure_future(
        turn_gate.run_admitted(_held(), session_key="elsewhere", text="x", budget_key=unknown)
    )
    turns: list[asyncio.Future[Any]] = []
    works: list[Any] = []
    try:
        await async_wait_until(
            lambda: service.scheduler.usage(unknown)[0].active == 1,
            describe=lambda: service.scheduler.usage(unknown),
        )
        for sender in (channel, *others):
            turn = asyncio.ensure_future(sender.send())
            turns.append(turn)
            await async_wait_until(
                lambda: turn.done() or len(_queued(service)) == len(works) + 1,
                describe=lambda: service._store.list_sync(),
                off_loop=True,
            )
            assert not turn.done(), "the message did not wait for admission"
            seen = {work.work_id for work in works}
            [work] = [w for w in await asyncio.to_thread(_queued, service) if w.work_id not in seen]
            works.append(work)
            if sender.stoppable:
                await async_wait_until(
                    lambda: turn.done() or _wait_registered(work.work_id),
                    describe=lambda: getattr(entry, "_WAITING_CHANNEL_TURNS", None),
                )
                assert not turn.done(), "the message did not wait for admission"
        await asyncio.wait_for(channel.stop(), BOUND)
        after_stop = [
            await asyncio.to_thread(service._store.get_sync, work.work_id) for work in works
        ]
        release.set()
        await asyncio.wait_for(holder, BOUND)
        await asyncio.wait_for(asyncio.gather(*turns), BOUND)
    finally:
        release.set()
        pending = [task for task in (holder, *turns) if task is not None]
        for task in pending:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    assert getattr(entry, "_WAITING_CHANNEL_TURNS", {}) == {}, "an ended wait stayed registered"
    final = [await asyncio.to_thread(service._store.get_sync, work.work_id) for work in works]
    return after_stop, final


def _ended_by_the_stop(record: Any) -> tuple[Any, Any]:
    return record.state, record.reason


@pytest.mark.asyncio
@pytest.mark.timeout(90)
@pytest.mark.parametrize("name", sorted(_CHANNELS))
async def test_a_stop_during_the_wait_keeps_the_message_from_running(name, service):
    channel = _CHANNELS[name]()
    [stopped], [record] = await _stop_during_the_wait(service, channel)
    assert channel.ran == [], (
        f"the stopped message ran once the wait ended; its work ended "
        f"{record.state.value}/{record.reason.value if record.reason else ''}"
    )
    # Ended by the Stop itself, while the Crew was still full: it left the queue at once.
    assert _ended_by_the_stop(stopped) == (S.CANCELLED, ReasonCode.CANCELLED_BY_USER)
    assert (record.state, record.reason) == (S.CANCELLED, ReasonCode.CANCELLED_BY_USER)
    assert channel.notes() == []


@pytest.mark.asyncio
@pytest.mark.timeout(90)
async def test_a_stop_on_a_shared_key_ends_only_the_callers_waiting_message(service):
    # Under a unified DM scope both senders' DMs share one session key.
    first, second = _telegram_chats("7", "8", dm_scope="unified")
    [stopped, other], [record, other_record] = await _stop_during_the_wait(service, first, second)
    assert _ended_by_the_stop(stopped) == (S.CANCELLED, ReasonCode.CANCELLED_BY_USER)
    assert other.state is S.QUEUED, "another sender's waiting message was ended by this Stop"
    assert first.ran == [] and first.notes() == []
    assert (record.state, record.reason) == (S.CANCELLED, ReasonCode.CANCELLED_BY_USER)
    assert second.ran == ["hello"]
    assert other_record.state is S.COMPLETED


@pytest.mark.asyncio
@pytest.mark.timeout(90)
async def test_the_whatsapp_operators_stop_ends_a_group_members_waiting_message(service):
    # The member's message waits under the members' bucket, not the one the
    # operator's own messages use; the operator's Stop addresses the conversation.
    channel = _whatsapp(_WA_GROUP, operator=False)
    assert WhatsAppDispatcher._session_key(
        _whatsapp_dispatcher(), _WA_GROUP, is_operator=False
    ).endswith(":guest")
    [stopped], [record] = await _stop_during_the_wait(service, channel)
    assert _ended_by_the_stop(stopped) == (S.CANCELLED, ReasonCode.CANCELLED_BY_USER)
    assert channel.ran == []
    assert (record.state, record.reason) == (S.CANCELLED, ReasonCode.CANCELLED_BY_USER)
    assert channel.notes() == []


@pytest.mark.asyncio
@pytest.mark.timeout(90)
async def test_a_stop_on_another_conversation_leaves_the_message_to_run(service):
    channel = _channel_turns(stop_key="teams:bob:dm")
    _, [record] = await _stop_during_the_wait(service, channel)
    assert channel.ran == ["hello"]
    assert record.state is S.COMPLETED


@pytest.mark.asyncio
@pytest.mark.timeout(90)
async def test_a_stop_under_another_owner_leaves_the_message_to_run(service):
    channel = _channel_turns(stop_owner=owner_token("teams", ("bob",)))
    [waiting], [record] = await _stop_during_the_wait(service, channel)
    assert waiting.state is S.QUEUED
    assert channel.ran == ["hello"]
    assert record.state is S.COMPLETED


@pytest.mark.asyncio
@pytest.mark.timeout(90)
async def test_a_stop_with_no_owner_ends_nothing(service):
    channel = _channel_turns(stop_owner="")
    [waiting], [record] = await _stop_during_the_wait(service, channel)
    assert waiting.state is S.QUEUED
    assert channel.ran == ["hello"]
    assert record.state is S.COMPLETED


@pytest.mark.asyncio
@pytest.mark.timeout(90)
async def test_a_monitor_wake_still_runs_after_a_stop_during_its_wait(service):
    # A wake is the monitor's, not a person's message; a refused wake retries.
    channel = _channel_turns(monitor=object())
    _, [record] = await _stop_during_the_wait(service, channel)
    assert channel.ran == ["hello"]
    assert record.state is S.COMPLETED


@pytest.mark.asyncio
@pytest.mark.timeout(90)
async def test_a_stop_skips_a_wait_that_started_during_an_earlier_cancel(monkeypatch):
    # Cancelling one waiting message frees its place, so the gate can start the
    # next one (its revalidation drops its entry) while that cancel still awaits.
    first: Any = SimpleNamespace(name="first")
    second: Any = SimpleNamespace(name="second")
    entry.hold_waiting_channel_turn(_KEY, _OWNER, first)
    second_started = entry.hold_waiting_channel_turn(_KEY, _OWNER, second)
    cancelled: list[Any] = []

    async def _cancel(admission: Any) -> bool:
        cancelled.append(admission)
        second_started()
        return True

    monkeypatch.setattr(entry, "_cancel_waiting", _cancel)
    assert await turn_gate.cancel_waiting_channel_turns(_KEY, _OWNER) == 1
    assert cancelled == [first], "a Stop cancelled a turn that had already started"
