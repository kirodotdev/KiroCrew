"""A conversation a conductor dropped with ``reset_conversation`` stays dropped at a cap trim.

The reset queues ``discard_conversation(replay=False)``, whose skip-replay mark is spent
by the next cold start. A later context-cap trim is another cold start, and its seed must
start no earlier than the reset, as it starts no earlier than a typed ``/clear``.

Real parts: the ``reset_conversation`` directive, ``_consume_pending_reset``,
``SessionManager`` (on a stand-in provider), the on-disk transcript,
``_cap_conductor_context`` and ``_session_replay_history``. Counted: transcript rows from
before the reset that are in the text a cold start hands the model.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runner_coverage_helpers import _slot, _state

from kiro_crew.config import KiroCrewConfig
from kiro_crew.context import _replay_rows, build_tool_pointers
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn.session_reset import _consume_pending_reset
from kiro_crew.dashboard.session_directive_apply import apply_session_directive
from kiro_crew.history import ConversationLog
from kiro_crew.session import SessionManager

SLOT = "chat-1"
KEY = "dashboard:chat-1"
CONDUCTOR = "kirocrew-conductor"
ROW_CHARS = 1_000
BEFORE = "FORGOTTEN"
AFTER = "KEPT"
# The row a landed reset leaves (``clear_command``), spelled out: it is an on-disk contract.
CONVERSATION_RESET_ROLE = "notice"
CONVERSATION_RESET_KIND = "conversation_reset"


class _Kas:
    """A stand-in for a live KAS provider: a context meter that can be shut down."""

    harness_managed_compaction_backend = "kas"

    def __init__(self, sid: str) -> None:
        self.session_id = sid
        self.tokens = 60_000
        self.shutdown = AsyncMock()

    def context_usage_pct(self) -> float:
        return self.tokens * 100 / 1_000_000

    def context_usage_unknown(self) -> bool:
        return False

    def context_window_tokens(self) -> int:
        return 1_000_000

    def has_active_turn(self) -> bool:
        return False


class Chat:
    """One conductor chat on a real session manager and a real transcript."""

    def __init__(self, tmp_path: Any) -> None:
        self.state, self.slot = _state(tmp_path), _slot(SLOT)
        self.sessions = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
        self.state.sessions = self.sessions
        self.slot.agent = CONDUCTOR
        self.state._slots[SLOT] = self.slot
        self.started = 0

    def start_session(self) -> _Kas:
        """Register the session a turn's claim starts."""
        from kiro_crew.session import _Session

        self.started += 1
        provider = _Kas(f"sid-{self.started}")
        self.sessions._sessions[self.sessions._fold_key(KEY)] = _Session(provider=provider)
        self.sessions.seed_conversation(KEY, provider.session_id, provider="kas")
        return provider

    def exchanges(self, tag: str, count: int) -> None:
        for i in range(count):
            for role in ("user", "assistant"):
                head = f"<{tag}:{role}:{i:04d}> "
                self.state.conversation_log.append(KEY, role, head.ljust(ROW_CHARS, "x"))

    async def reset(self) -> None:
        """The conductor calls the tool, and its turn's end applies it."""
        said = await apply_session_directive(
            self.state,
            self.slot,
            KEY,
            "reset_conversation",
            {},
            producer_is_user_facing=True,
        )
        assert said.startswith("Conversation reset queued"), said
        assert await _consume_pending_reset(
            self.state, self.slot, allow_discard=True, own_turn=True
        )

    async def cold_start(self, provider: _Kas) -> str:
        """The history text a cold start on *provider* hands the model."""
        text = await chat_runner._session_replay_history(
            self.state,
            SimpleNamespace(conversation_log=self.state.conversation_log),
            self.slot,
            provider,
            KEY,
            _context_is_new=True,
            _provider_has_history=False,
            _current_replay_message=None,
        )
        return text or ""

    async def idle_then_check(self, provider: _Kas) -> str:
        """The next turn start: over the cap's line, after the prompt cache expired."""
        provider.tokens = 250_000
        record = self.sessions._sessions[self.sessions._fold_key(KEY)]
        record.last_used = time.monotonic() - 3_600.0
        return await chat_runner._cap_conductor_context(
            self.state, self.slot, KEY, KiroCrewConfig(), is_slash=False
        )


async def seed_after(tmp_path: Any, *, before: int, after: int, how: str) -> tuple[str, str]:
    """(first cold start's history after the drop, the later trim's seed)."""
    chat = Chat(tmp_path)
    chat.start_session()
    await asyncio.to_thread(chat.exchanges, BEFORE, before)
    if how == "clear":
        await asyncio.to_thread(chat.state.conversation_log.append, KEY, "user", "/clear")
    if how != "none":
        await chat.reset()
    first_session = chat.start_session()
    first = await chat.cold_start(first_session)
    await asyncio.to_thread(chat.exchanges, AFTER, after)
    assert await chat.idle_then_check(first_session) == "trimmed"
    seed = await chat.cold_start(chat.start_session())
    assert seed.startswith(chat_runner.CONTEXT_CAP_TRIM_NOTE)
    return first, seed


def rows_of(text: str, tag: str) -> int:
    return text.count(f"<{tag}:")


@pytest.fixture(autouse=True)
def _forget_trims():
    chat_runner._CONTEXT_CAP_TRIMS.clear()
    chat_runner._CONTEXT_CAP_CHARS_PER_TOKEN.clear()
    yield
    chat_runner._CONTEXT_CAP_TRIMS.clear()
    chat_runner._CONTEXT_CAP_CHARS_PER_TOKEN.clear()


@pytest.mark.asyncio
async def test_a_trim_after_a_typed_clear_brings_nothing_back(tmp_path):
    """The control: the same journey through ``/clear`` keeps the boundary."""
    first, seed = await seed_after(tmp_path, before=350, after=20, how="clear")

    assert rows_of(first, BEFORE) == 0
    assert rows_of(seed, AFTER) == 40
    assert rows_of(seed, BEFORE) == 0


@pytest.mark.asyncio
async def test_a_trim_after_reset_conversation_brings_nothing_back(tmp_path):
    first, seed = await seed_after(tmp_path, before=350, after=20, how="reset")

    # The reset itself worked: the first conversation after it held nothing.
    assert first == ""
    assert rows_of(seed, AFTER) == 40
    back = rows_of(seed, BEFORE)
    assert back == 0, f"{back} rows from before the reset are in the trim's seed"


def _reset_row(log: Any, session: str = KEY, *, key: str = KEY) -> None:
    meta = {"kind": CONVERSATION_RESET_KIND, "session": session}
    log.append(key, CONVERSATION_RESET_ROLE, "", extra_meta=meta)


@pytest.mark.parametrize("live", [False, True], ids=["disk", "with_live_rows"])
def test_the_replay_starts_after_the_reset_row(tmp_path, live):
    """Both reads of ``_replay_rows`` stop at the row, as at ``/clear``."""
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", "before FORGOTTEN")
    log.append(KEY, "assistant", "answer FORGOTTEN")
    _reset_row(log)
    log.append(KEY, "user", "after KEPT")
    current = {"role": "user", "content": "now KEPT"} if live else None

    rows = _replay_rows(log, KEY, current_message=current)

    text = " ".join(row["content"] for row in rows)
    assert BEFORE not in text
    assert "after KEPT" in text
    assert all(row["role"] != CONVERSATION_RESET_ROLE for row in rows)


def test_another_session_s_reset_row_cuts_nothing(tmp_path):
    """A row that reached this transcript for another session (a rebind, a fork)."""
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", "before KEPT")
    _reset_row(log, session="slack:333.444")
    log.append(KEY, "user", "after KEPT")

    text = " ".join(row["content"] for row in _replay_rows(log, KEY))

    assert "before KEPT" in text and "after KEPT" in text


def test_the_trim_lists_no_tool_call_from_before_the_reset(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    for call_id in ("toolu_old", None, "toolu_new"):
        if call_id is None:
            _reset_row(log)
            continue
        log.append(
            KEY,
            "tool",
            "\U0001f527 Run " + call_id,
            extra_meta={"tool_call_id": call_id, "input": "{}", "output": "ok", "done": True},
        )

    pointers = build_tool_pointers(log, KEY)

    assert "toolu_new" in pointers
    assert "toolu_old" not in pointers


@pytest.mark.asyncio
async def test_the_row_is_staged_before_the_old_session_shuts_down(tmp_path):
    """Staged in the pop's lock hold: a successor's rows cannot land ahead of it."""
    chat = Chat(tmp_path)
    provider = chat.start_session()
    order: list[str] = []
    provider.shutdown.side_effect = lambda *a, **kw: order.append("shutdown")

    assert await chat.sessions.discard_conversation(
        KEY, replay=False, on_discarded=lambda: order.append("staged")
    )
    assert not await chat.sessions.discard_conversation(
        KEY, replay=False, refuse_if=lambda: True, on_discarded=lambda: order.append("refused")
    )

    assert order == ["staged", "shutdown"]


@pytest.mark.asyncio
async def test_a_slot_rebound_before_the_discard_gets_no_row(tmp_path):
    """Its window is another conversation's transcript, which the reset must not cut."""
    from kiro_crew.dashboard.chat_turn.session_reset import ConversationResetMark

    chat = Chat(tmp_path)
    chat.slot.linked_session_key = "slack:333.444"
    mark = ConversationResetMark(chat.slot, KEY)

    mark.stage()
    await mark.persist(chat.state)

    assert not any(row.get("role") == CONVERSATION_RESET_ROLE for row in chat.slot.messages)


@pytest.mark.asyncio
async def test_the_staged_row_names_the_session_it_dropped(tmp_path):
    """A rebind during the teardown carries a row that only *KEY*'s replay stops at."""
    from kiro_crew.dashboard.chat_turn.session_reset import ConversationResetMark

    chat = Chat(tmp_path)
    mark = ConversationResetMark(chat.slot, KEY)
    mark.stage()

    row = chat.slot.messages[-1]
    assert row["role"] == CONVERSATION_RESET_ROLE
    assert row["meta"]["kind"] == CONVERSATION_RESET_KIND
    assert row["meta"]["session"] == KEY


@pytest.mark.asyncio
async def test_queued_reset_keeps_the_successors_mcp_report(tmp_path, monkeypatch):
    chat = Chat(tmp_path)
    chat.start_session()
    chat.slot.set_mcp_report({"session": "discarded"})

    async def saving(*args, **kwargs):
        chat.slot.set_mcp_report({"session": "successor"})
        return True

    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", saving)
    await chat.reset()
    assert chat.slot.mcp_report_payload() == {"session": "successor"}


@pytest.mark.asyncio
async def test_empty_reset_replay_suppresses_both_slack_parent_reads(tmp_path, monkeypatch):
    from kiro_crew.context import ContextBuilder, build_session_replay
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader
    from kiro_crew.slack import handler

    key = "slack:123.456"
    log = ConversationLog(base_dir=tmp_path)
    assert await asyncio.to_thread(build_session_replay, log, key) is None
    await asyncio.to_thread(log.append, key, "user", BEFORE)
    await asyncio.to_thread(_reset_row, log, key, key=key)
    replay = await asyncio.to_thread(build_session_replay, log, key)
    assert replay == ""
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        conversation_log=log,
    )
    message, _ = await asyncio.to_thread(
        builder.build_message, "continue", True, key, compressed_history=replay
    )
    assert BEFORE not in message

    slack = AsyncMock()
    fetch = AsyncMock()
    monkeypatch.setattr(handler, "fetch_thread_parent", fetch)
    args = dict(is_new=True, resumed=False, context_builder=builder, compressed=replay)
    parent, _ = await handler._thread_context(
        slack, "chan", "123.456", "123.456", key, conversation_log=log, agent=None, **args
    )
    meta = await handler._thread_meta_fallback(
        slack, "chan", "123.456", thread_parent_text=parent, **args
    )
    fetch.assert_not_awaited()
    slack.fetch_thread_replies.assert_not_awaited()
    assert parent is meta is None


@pytest.mark.asyncio
async def test_the_row_sorts_after_rows_another_writer_stamped_ahead(tmp_path):
    """Rows the window never saw can carry later stamps than the clock (a coarse clock, a
    burst of appends); the merged replay must still put the reset row after them."""
    chat = Chat(tmp_path)
    chat.start_session()
    ahead = "2099-01-01T00:00:00.000000+00:00"
    row = {"role": "user", "content": f"<{BEFORE}:user:0000> ahead", "ts": ahead}
    chat.state.conversation_log.append(KEY, "user", row["content"], entry=row)
    await chat.reset()
    await chat.cold_start(chat.start_session())  # spends the one-time skip-replay mark
    await asyncio.to_thread(chat.exchanges, AFTER, 1)

    later = await chat.cold_start(chat.start_session())

    assert rows_of(later, BEFORE) == 0
    assert rows_of(later, AFTER) == 2


@pytest.mark.asyncio
async def test_a_rebound_slot_keeps_its_own_stamp_floor(tmp_path):
    from kiro_crew.dashboard.chat_turn.session_reset import ConversationResetMark

    chat = Chat(tmp_path)
    row = {"role": "user", "content": "ahead", "ts": "2099-01-01T00:00:00.000000+00:00"}
    chat.state.conversation_log.append(KEY, "user", row["content"], entry=row)
    chat.slot.linked_session_key = "slack:333.444"
    floor = chat.slot._disk_tail_ts

    await ConversationResetMark.prepare(chat.state, chat.slot, KEY)

    assert chat.slot._disk_tail_ts == floor
