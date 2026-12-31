"""When the Discord owner's own typed message reaches the transcript.

A turn the owner's typed message opened may raise a change card, so its message is
written when the turn is ADMITTED rather than when it ends: inside the shared
pipeline's pre-stream gate (``Asker.admitted``), after the turn ceiling let it
through, after the stopped turn was restored and the prompt was built from the
transcript, before the prompt goes to the model
(``discord.transport_dispatch_ledger.Question``). These tests drive the real
``DiscordDispatcher.handle_message`` against a real ``ConversationLog`` and pin every
way out of such a turn. One that ends before admission writes nothing early. One that
ends after it leaves exactly one row under the message's own id. The context the turn
builds never reads the message it is building, and a replay of the same message
writes no second row.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeCtx, FakeProvider, _dispatcher, _Ev, _origin, _prime_live

import kiro_crew.discord.transport_dispatch as td_mod
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.dashboard import channel_slots
from kiro_crew.discord import change_card_turns
from kiro_crew.discord import transport_dispatch_ledger as ledger
from kiro_crew.discord.transport import DiscordInboundMessage
from kiro_crew.executors import EmbedAdmissionTimeout
from kiro_crew.history import ConversationLog
from kiro_crew.messaging import driver as driver_mod
from kiro_crew.messaging import turn_ceiling
from kiro_crew.messaging.attachments import IngestResult

OWNER = "111000000000000001"
GUEST = "222000000000000002"
DM = "dm-owner"
ASKED = "please make your answers ultra brief"
REPLY = "Done."
#: The rows a person reads, in order.
_SHOWN = ("user", "assistant", "error", "notice")


class _Provider(FakeProvider):
    """Answers every prompt with :data:`REPLY` and keeps what reached the model."""

    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    async def stream(self, message: str) -> Any:
        self.prompts.append(str(message))
        yield _Ev(EVENT_TEXT_CHUNK, text=REPLY)
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")


class _DyingProvider(_Provider):
    """The prompt went out and the backend failed before any text."""

    async def stream(self, message: str) -> Any:
        self.prompts.append(str(message))
        raise RuntimeError("the backend went away")
        yield  # pragma: no cover -- makes this an async generator


class _Ctx(FakeCtx):
    """The fake prompt builder, noting what the transcript held when it ran.

    ``conversation_log`` is what the stopped-turn restore reads, as on the real one.
    """

    def __init__(self, log: ConversationLog) -> None:
        super().__init__()
        self.conversation_log = log
        self.seen: list[list[dict]] = []
        self.on_build: Any = None

    def build_message(self, text: str, is_new: bool, key: str, **kw: Any) -> Any:
        self.seen.append(self.conversation_log.read_messages(key))
        if self.on_build is not None:
            self.on_build()
        return super().build_message(text, is_new, key, **kw)


@pytest.fixture
def dm(tmp_path: Path) -> SimpleNamespace:
    """The owner's Discord DM, its conversation's transcript, and the model behind it."""
    d, cli, sess = _dispatcher({OWNER, GUEST})
    d.cfg.discord.owner_id = OWNER
    _prime_live(d.cfg)
    d.reconfigure(
        SimpleNamespace(allowed_user_ids=[OWNER, GUEST], allowed_thread_ids=[], owner_id=OWNER)
    )
    log = ConversationLog(base_dir=tmp_path / "history")
    ctx = _Ctx(log)
    d.conv_log = log
    d.ctx_builder = ctx
    w = SimpleNamespace(d=d, cli=cli, sess=sess, log=log, ctx=ctx, provider=_Provider(), new=False)

    async def _acquire(key: str, **kw: Any) -> Any:
        sess.last_provider = w.provider
        return w.provider, w.new, False

    # ``session_stop_generation`` reads this; a test bumps it to Stop the turn.
    sess.stops = 0
    sess.stop_generation = lambda key: sess.stops
    sess.get_or_create = _acquire
    w.key = d._session_key(OWNER, "")
    return w


def _typed(
    user: str = OWNER, *, text: str = ASKED, message_id: str = "m-1", **kw: Any
) -> DiscordInboundMessage:
    """A message *user* typed in the DM, as ``DiscordTransport.receive`` hands it over."""
    msg = DiscordInboundMessage(
        channel_type="discord",
        user_id=user,
        conversation_id=DM,
        text=text,
        message_id=message_id,
        **kw,
    )
    msg.person_origin = True
    return msg


def _rows(w: SimpleNamespace, key: str = "") -> list[tuple[str, str]]:
    return [
        (r["role"], r["content"])
        for r in w.log.read_messages(key or w.key)
        if r.get("role") in _SHOWN
    ]


def _user_mids(w: SimpleNamespace) -> list[str]:
    return [
        str((r.get("meta") or {}).get("mid") or "")
        for r in w.log.read_messages(w.key)
        if r.get("role") == "user"
    ]


def _writes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Spy on the admission write: the session key of each one started."""
    started: list[str] = []
    real = ledger._write_question

    async def _spy(question: ledger.Question) -> Any:
        started.append(question.session_key)
        return await real(question)

    monkeypatch.setattr(ledger, "_write_question", _spy)
    return started


# ── after admission: one row, under the message's own id ─────────────────────


@pytest.mark.asyncio
async def test_the_turn_builds_its_prompt_before_its_message_is_written(dm, monkeypatch):
    """The transcript the prompt is built from holds only earlier turns.

    Written before, a fresh conversation's first message would reach the model twice:
    once as the message and once in the history replayed for the new session.
    """
    started = _writes(monkeypatch)

    await dm.d.handle_message(_typed())

    assert dm.ctx.seen == [[]]
    assert [p.count(ASKED) for p in dm.provider.prompts] == [1]
    assert started == [dm.key]
    assert _rows(dm) == [("user", ASKED), ("assistant", REPLY)]
    assert _user_mids(dm) == [ledger._question_mid(dm.key, "m-1")]


@pytest.mark.asyncio
async def test_a_continue_after_a_stop_restores_the_stopped_request(dm):
    """The restore reads the newest request, which must still be the stopped one."""
    dm.log.append(dm.key, "user", "build the weekly report")
    dm.log.append(dm.key, "assistant", "Starting on the")
    dm.sess._sessions = {dm.key: SimpleNamespace(prev_turn_cancelled=True)}

    await dm.d.handle_message(_typed(text="continue", message_id="m-2"))

    [prompt] = dm.provider.prompts
    assert "build the weekly report" in prompt
    assert prompt.count("continue") == 1
    assert _rows(dm) == [
        ("user", "build the weekly report"),
        ("assistant", "Starting on the"),
        ("user", "continue"),
        ("assistant", REPLY),
    ]


@pytest.mark.asyncio
async def test_a_failed_turn_leaves_its_message_then_the_error(dm, monkeypatch):
    started = _writes(monkeypatch)
    dm.provider = _DyingProvider()

    await dm.d.handle_message(_typed())

    assert started == [dm.key]
    [(role, asked), (error_role, error)] = _rows(dm)
    assert (role, asked, error_role) == ("user", ASKED, "error")
    assert "the backend went away" in error
    assert _user_mids(dm) == [ledger._question_mid(dm.key, "m-1")]


@pytest.mark.asyncio
async def test_a_failed_write_still_answers_and_the_record_writes_the_message(dm, monkeypatch):
    real = dm.log.append_if_absent
    calls: list[str] = []

    def _first_fails(key: str, role: str, content: str, **kw: Any) -> bool:
        calls.append(role)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(key, role, content, **kw)

    monkeypatch.setattr(dm.log, "append_if_absent", _first_fails)

    await dm.d.handle_message(_typed())

    assert REPLY in (dm.cli.final_text() or "")
    assert calls[:2] == ["user", "user"]
    assert _rows(dm) == [("user", ASKED), ("assistant", REPLY)]
    assert _user_mids(dm) == [ledger._question_mid(dm.key, "m-1")]


@pytest.mark.asyncio
async def test_the_same_message_handled_again_writes_no_second_row(dm):
    await dm.d.handle_message(_typed())
    await dm.d.handle_message(_typed())

    assert [role for role, _ in _rows(dm)].count("user") == 1
    assert _user_mids(dm) == [ledger._question_mid(dm.key, "m-1")]


@pytest.mark.asyncio
async def test_a_turn_admitted_twice_writes_its_message_once(dm):
    """A replay after a failed compaction runs the gate again: one write, one row."""
    question = ledger._question(dm.d, dm.key, _typed(), None, [])
    question.prompt = ASKED
    admit = ledger._admission(question)
    assert admit is not None

    admit()
    first = question.write
    admit()

    assert first is not None and question.write is first
    assert await first == (question.mid, ASKED)
    assert _rows(dm) == [("user", ASKED)]


@pytest.mark.asyncio
async def test_the_message_is_pulled_into_its_tab_alone(dm, monkeypatch):
    """The write refreshes its own conversation's tab, not every channel session."""
    surfaced: list[Any] = []
    refreshed: list[str] = []

    async def _surface(dispatcher: Any) -> None:
        surfaced.append(dispatcher)

    async def _refresh(state: Any, key: str) -> int:
        refreshed.append(key)
        return 1

    monkeypatch.setattr(channel_slots, "surface_dispatcher_session", _surface)
    monkeypatch.setattr(channel_slots, "refresh_linked_channel_slot", _refresh)

    await dm.d.handle_message(_typed())

    assert refreshed == [dm.key]
    assert surfaced == []


# ── before admission: nothing written early ────────────────────────────────────


@pytest.mark.asyncio
async def test_a_stop_while_the_prompt_is_built_writes_nothing(dm, monkeypatch):
    started = _writes(monkeypatch)
    dm.ctx.on_build = lambda: setattr(dm.sess, "stops", dm.sess.stops + 1)

    await dm.d.handle_message(_typed())

    assert dm.provider.prompts == []
    assert started == []
    assert _rows(dm) == []


@pytest.mark.asyncio
async def test_a_stop_while_an_attachment_downloads_writes_nothing(dm, monkeypatch):
    started = _writes(monkeypatch)

    async def _fetch(client: Any, attachments: Any) -> IngestResult:
        dm.sess.stops += 1  # the Stop lands while the download awaits
        return IngestResult()

    monkeypatch.setattr(td_mod, "process_discord_attachments", _fetch)

    await dm.d.handle_message(_typed(attachments=[{"url": "https://cdn.invalid/a.png"}]))

    assert dm.ctx.seen == []
    assert started == []
    assert _rows(dm) == []


@pytest.mark.asyncio
async def test_a_message_left_with_nothing_to_send_writes_nothing(dm, monkeypatch):
    started = _writes(monkeypatch)

    async def _fetch(client: Any, attachments: Any) -> IngestResult:
        return IngestResult()

    monkeypatch.setattr(td_mod, "process_discord_attachments", _fetch)

    await dm.d.handle_message(_typed(text="", attachments=[{"url": "https://cdn.invalid/a.png"}]))

    assert dm.provider.prompts == []
    assert started == []
    assert _rows(dm) == []


@pytest.mark.asyncio
async def test_a_turn_the_memory_store_refuses_writes_nothing(dm, monkeypatch):
    started = _writes(monkeypatch)

    def _refuse() -> None:
        raise EmbedAdmissionTimeout("memory is busy")

    dm.ctx.on_build = _refuse

    await dm.d.handle_message(_typed())

    assert dm.provider.prompts == []
    assert started == []
    assert _rows(dm) == []


@pytest.mark.asyncio
async def test_a_turn_over_the_ceiling_writes_nothing(dm, monkeypatch):
    started = _writes(monkeypatch)

    def _latched(session_key: str) -> None:
        raise turn_ceiling.TurnCeilingExceeded("paused", announce=False)

    monkeypatch.setattr(turn_ceiling._SHARED, "check", _latched)

    await dm.d.handle_message(_typed())

    assert dm.provider.prompts == []
    assert started == []
    assert _rows(dm) == []


@pytest.mark.asyncio
async def test_a_stop_during_the_prompt_hooks_writes_nothing_early(dm, monkeypatch):
    """A Stop the script hooks see ends the turn before the gate admits it."""
    started = _writes(monkeypatch)
    real = driver_mod.with_hook_context

    async def _stopped_meanwhile(message: Any, context: Any) -> Any:
        dm.sess.stops += 1
        return await real(message, context)

    monkeypatch.setattr(driver_mod, "with_hook_context", _stopped_meanwhile)

    await dm.d.handle_message(_typed())

    assert dm.provider.prompts == []
    assert started == []
    assert [role for role, _ in _rows(dm)].count("user") <= 1


@pytest.mark.asyncio
async def test_a_turn_refused_for_shutdown_writes_nothing_and_its_replay_writes_one_row(
    dm, monkeypatch
):
    started = _writes(monkeypatch)
    spooled = AsyncMock(return_value=True)
    monkeypatch.setattr("kiro_crew.messaging.dispatch.spool_refused_turn", spooled)
    dm.sess.closing = True

    await dm.d.handle_message(_typed())

    assert spooled.await_count == 1
    assert started == []
    assert _rows(dm) == []

    dm.sess.closing = False  # the gateway is back, and the same message comes in again
    await dm.d.handle_message(_typed())
    await dm.d.handle_message(_typed())

    assert started == [dm.key, dm.key]
    assert [role for role, _ in _rows(dm)].count("user") == 1
    assert _user_mids(dm) == [ledger._question_mid(dm.key, "m-1")]


@pytest.mark.asyncio
async def test_a_refused_turn_leaves_the_queued_message_its_own_row(dm, monkeypatch):
    """The refused turn writes nothing, and the message queued behind it in the same
    task writes its own row and its reply."""
    refused: list[str] = []
    real_check = turn_ceiling._SHARED.check

    def _refuse_once(session_key: str) -> None:
        if not refused:
            refused.append(session_key)
            raise turn_ceiling.TurnCeilingExceeded("paused", announce=False)
        real_check(session_key)

    monkeypatch.setattr(turn_ceiling._SHARED, "check", _refuse_once)
    dm.sess.queued = [("q1", "and then this", _origin(OWNER, DM))]

    await dm.d.handle_message(_typed())

    assert refused == [dm.key]
    assert dm.sess.queued == []
    assert _rows(dm) == [("user", "and then this"), ("assistant", REPLY)]


# ── which turns write on admission ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_guests_message_is_written_when_its_turn_ends(dm, monkeypatch):
    started = _writes(monkeypatch)

    await dm.d.handle_message(_typed(GUEST))

    assert started == []
    assert _rows(dm, dm.d._session_key(GUEST, "")) == [("user", ASKED), ("assistant", REPLY)]


@pytest.mark.asyncio
async def test_a_replayed_queue_is_written_when_its_turn_ends(dm, monkeypatch):
    started = _writes(monkeypatch)

    await dm.d.handle_message(_typed(), drain=False, interpret_commands=False)

    assert started == []
    assert _rows(dm) == [("user", ASKED), ("assistant", REPLY)]


# ── the card waits for the write ─────────────────────────────────────────────


def _owner_turn(dm: SimpleNamespace) -> None:
    """Record the running task as the owner's turn on the DM, holding its lease."""
    task = asyncio.current_task()
    dm.sess.turn_holder = lambda key: task
    assert change_card_turns.note_turn(dm.d, dm.key, _typed(), DM, own_text=True, own_session=True)


@pytest.mark.asyncio
async def test_a_card_waits_for_its_turns_message(dm):
    _owner_turn(dm)
    write: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    change_card_turns.note_question(dm.key, write)
    waiter = asyncio.ensure_future(change_card_turns.question_written(dm.key))
    await asyncio.sleep(0)  # flake-ok: one loop pass, to show the waiter is parked

    assert not waiter.done()
    write.set_result(("m-x", ASKED))
    await asyncio.wait_for(waiter, 30)


@pytest.mark.asyncio
async def test_a_card_is_drawn_anyway_when_the_write_runs_long(dm, monkeypatch):
    _owner_turn(dm)
    write: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    change_card_turns.note_question(dm.key, write)
    monkeypatch.setattr(change_card_turns, "QUESTION_WAIT_SECS", 0)

    await asyncio.wait_for(change_card_turns.question_written(dm.key), 30)

    assert not write.done()
    write.cancel()


@pytest.mark.asyncio
async def test_a_card_is_drawn_anyway_when_the_write_failed(dm):
    _owner_turn(dm)
    write: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    change_card_turns.note_question(dm.key, write)
    write.set_exception(OSError("disk full"))

    await asyncio.wait_for(change_card_turns.question_written(dm.key), 30)


@pytest.mark.asyncio
async def test_a_card_with_no_owner_turn_waits_for_nothing(dm):
    await asyncio.wait_for(change_card_turns.question_written(dm.key), 30)
