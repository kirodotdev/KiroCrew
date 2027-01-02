"""An ordinary turn adds its rows to the transcript and never copies it whole.

The message that opens a turn is appended when the turn starts, and the reply when it
lands. What changes on every turn besides (that a turn is running, when a person last
wrote) goes to the small file ``history_turn_state`` keeps beside the transcript. So a
turn costs what it says, however long the chat already is.

The message is on disk before the engine answers, so the second half checks that every
way a turn can go (its own retry, a cancel, an edited or regenerated message, a Stop
hook that asks for more, a dead process) leaves that message in the transcript once.

The tests drive the real turn runner, queue drain and slot save on a real
``ConversationLog``; only the engine is scripted.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_regenerate_cov80_helpers import _client
from chat_runner_coverage_helpers import _async_iter, _complete, _quiet_sel, _runner_state
from chat_test_helpers import await_successor, run_as_slot_task

from kiro_crew.acp.transport_errors import AcpProcessDied
from kiro_crew.acp.types import STOP_REASON_CANCELLED
from kiro_crew.agent_sdk.drivers.acp_turn_vocab import TurnUsage
from kiro_crew.dashboard import chat_persistence, chat_runner, display_verdicts
from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history, _save_slot_to_history
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.dashboard.state import HOOK_CONTINUATION_RECOVERY_PREFIX
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.shared_crew import attribution, participants
from kiro_crew.shared_crew.contracts import ActorContext, Provenance, Transport
from kiro_crew.shared_crew.identity import tailnet_principal
from kiro_crew.testing.wait import await_until

KEY = "dashboard:chat-1"
_RESTART_KIND = "gateway_restart_interruption"


def _says(text: str) -> list[LLMEvent]:
    return [LLMEvent(kind=EVENT_TEXT_CHUNK, text=text), _complete()]


async def _dies():
    raise AcpProcessDied("gone")
    yield  # pragma: no cover - makes this an async generator


class _Chat:
    """One chat on a real transcript, with the engine's answers scripted in order."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        # The runner's own log is the one every other writer of the chat opens.
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self.state, self.engine = _runner_state(tmp_path / "sessions")
        self.engine.client.pop_pending_oauth_requests = MagicMock(return_value=[])
        self.slot = self.state.get_or_create_slot("chat-1")
        self.slot._titled = True
        self.answers: list[Any] = []
        self.engine.stream = MagicMock(side_effect=self._next)
        self.engine.stream_command = self.engine.stream
        self.path = self.state.conversation_log._path(KEY)

    def _next(self, *_args: Any, **_kwargs: Any) -> Any:
        answer = self.answers.pop(0)
        return answer() if callable(answer) else _async_iter(answer)

    async def turn(self, text: str, answer: Any, meta: dict | None = None) -> None:
        self.answers.append(answer)
        row = self.slot.append("user", text, "msg msg-u", meta=meta)
        await run_as_slot_task(
            self.slot,
            chat_runner._run_chat(self.state, self.slot, text, _current_message=row),
        )

    def rows(self) -> list[tuple[str, str]]:
        log = self.state.conversation_log
        return [(r["role"], r["content"]) for r in log.read_messages(KEY)]

    def ends(self) -> list[str]:
        """The text of each row saved as the end of a turn."""
        log = self.state.conversation_log
        return [r["content"] for r in log.read_messages(KEY) if r["meta"].get("turn_end")]

    def after_a_restart(self) -> Any:
        """The chat as the next process reads it. The state on disk is what this one left."""
        self.state._slots.pop("chat-1", None)
        restored = _rehydrate_slot_from_history(self.state, "chat-1")
        assert restored is not None
        return restored


@pytest.fixture
def chat(tmp_path, monkeypatch):
    with _quiet_sel():
        yield _Chat(tmp_path, monkeypatch)


@pytest.fixture
def copies(chat, monkeypatch) -> list[str]:
    """Each time a whole file is put in the transcript's place."""
    seen: list[str] = []
    real = os.replace

    def replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if os.path.basename(str(dst)) == chat.path.name:
            seen.append(str(dst))
        real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    return seen


@pytest.fixture
def judged(chat, tmp_path, monkeypatch):
    """How many rows each save has had judged for display."""
    if os.name == "nt":
        pytest.skip("no verdicts are stored on Windows")
    seen: list[int] = []
    monkeypatch.setattr(display_verdicts, "rules_version", lambda: b"v" * 16)
    monkeypatch.setattr(
        display_verdicts, "project", lambda _key, lines, **_: seen.append(len(lines))
    )
    display_verdicts.disable_for_tests()
    assert display_verdicts.enable(tmp_path)
    yield seen
    display_verdicts.disable_for_tests()
    with display_verdicts._written_guard:
        display_verdicts._written.clear()


def _guest() -> dict:
    guest = tailnet_principal("ann@example.com", "laptop.ts.net", Provenance.TAILSCALE_SERVE)
    actor = ActorContext(principal=guest, request_id="r-1", transport=Transport.HTTP)
    return attribution.stamp_message_author({}, actor)


@pytest.mark.asyncio
async def test_a_whole_write_after_one_that_appended_has_no_row_judged_again(chat, judged) -> None:
    async def save() -> None:
        assert await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)
        await asyncio.to_thread(display_verdicts.drain_for_tests)

    await chat.turn("one", _says("first"))
    for n in range(40):
        chat.slot.append("assistant", f"answer {n}", "msg msg-a")
    await save()
    chat.slot.append("assistant", "one more", "msg msg-a")
    judged.clear()
    await save()  # it appends
    chat.slot.title = "Another name"  # on the file's first line, so that is written whole
    chat.slot._dirty = True
    await save()
    assert judged == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ordinary", "incognito", "temporary", "guest", "app"])
async def test_an_ordinary_turn_never_copies_the_transcript(
    chat, copies, monkeypatch, kind
) -> None:
    # Each participant time is later than the one before, and none is ahead of the file's.
    ticks = itertools.count(time.time() - 60)
    monkeypatch.setattr(participants, "time", SimpleNamespace(time=lambda: next(ticks)))
    if kind in ("incognito", "temporary"):
        chat.slot.memory_mode = kind
    if kind == "app":
        chat.slot._app = "status-page"
    meta = {"human": True, **(_guest() if kind == "guest" else {})}
    # The first turns still settle what the first line says about the chat.
    await chat.turn("one", _says("first"), meta=dict(meta))
    await chat.turn("two", _says("second"), meta=dict(meta))
    copies.clear()
    before = chat.path.read_bytes()
    if kind in ("ordinary", "guest", "app"):
        # Control: the runner's own write of what the chat runs on lands in this file.
        assert "execution_context" in json.loads(before.splitlines()[0])

    await chat.turn("three", _says("third"), meta=dict(meta))

    assert copies == []
    after = chat.path.read_bytes()
    assert after.startswith(before)
    added = [json.loads(line) for line in after[len(before) :].splitlines()]
    assert [(r["role"], r["content"]) for r in added] == [("user", "three"), ("assistant", "third")]
    assert added[-1]["meta"]["turn_end"] is True
    # The first line is older now; a reader still gets the newest time.
    stored = chat.state.conversation_log.get_metadata(KEY)
    assert stored["last_user_at"] == added[0]["ts"]
    assert "turn_in_flight_generation" not in stored
    if kind == "guest":
        [person] = stored["participants"]["entries"]
        [saved] = json.loads(before.splitlines()[0])["participants"]["entries"]
        assert person["last_at"] > saved["last_at"]


@pytest.mark.asyncio
async def test_a_periodic_save_while_the_reply_streams_does_not_cost_a_copy(chat, copies) -> None:
    """The pieces of a reply are never saved, so the finished reply replaces no saved row."""
    await chat.turn("one", _says("first"))
    await chat.turn("two", _says("second"))
    copies.clear()
    streamed = 0

    async def _long():
        nonlocal streamed
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="half ")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="and ")
        streamed = sum(m["role"] == "chunk" for m in chat.slot.messages)
        assert await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="whole")
        yield _complete()

    await chat.turn("three", _long)

    assert streamed, "the periodic save saw no piece of the reply"
    assert copies == []
    assert chat.rows()[-2:] == [("user", "three"), ("assistant", "half and whole")]


@pytest.mark.asyncio
async def test_a_chat_at_its_row_limit_still_only_appends(chat, copies, monkeypatch) -> None:
    """Each turn then moves the oldest rows out of memory, some of them never saved ones."""
    monkeypatch.setattr("kiro_crew.dashboard.state._MAX_SLOT_MESSAGES", 8)
    for n in range(5):
        await chat.turn(f"ask {n}", _says(f"reply {n}"))
    assert chat.slot._disk_older_count > 0
    copies.clear()

    for n in range(5, 9):
        await chat.turn(f"ask {n}", _says(f"reply {n}"))

    assert copies == []
    said = [text for role, text in chat.rows() if role in ("user", "assistant")]
    assert said == [text for n in range(9) for text in (f"ask {n}", f"reply {n}")]


@pytest.mark.asyncio
async def test_what_a_turn_must_not_lose_is_on_the_first_line_at_once(chat, copies) -> None:
    """Only times and the running turn may wait: a private chat is private on disk now."""
    await chat.turn("one", _says("first"))
    copies.clear()
    chat.slot.memory_mode = "temporary"

    await chat.turn("two", _says("second"))

    assert copies
    line = json.loads(chat.path.read_bytes().splitlines()[0])
    assert line["memory_mode"] == "temporary"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stopped_in",
    ["persist_token_record_async", "_settle_echo_hold", "the reply", "the engine, when asked"],
)
async def test_a_stopped_turn_copies_nothing_and_keeps_the_cost_the_engine_gave(
    chat, copies, monkeypatch, stopped_in
) -> None:
    """The end mark goes in the save that keeps the rows, not on a row already saved."""
    await chat.turn("one", _says("first"))
    await chat.turn("two", _says("second"))
    copies.clear()
    before = chat.path.read_bytes()
    exits: list[Any] = []
    real_tail = chat_runner._end_turn_tail

    async def _tail(state: Any, slot: Any, turn_exit: Any, *args: Any, **kwargs: Any) -> Any:
        exits.append(turn_exit)
        return await real_tail(state, slot, turn_exit, *args, **kwargs)

    async def _stopped(*_args: Any, **_kwargs: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(chat_runner, "_end_turn_tail", _tail)
    if stopped_in.startswith(("persist", "_settle")):
        monkeypatch.setattr(chat_runner, stopped_in, _stopped)

    async def _answers():
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="third")
        if stopped_in == "the reply":
            raise asyncio.CancelledError
        reason = "end_turn"
        if stopped_in == "the engine, when asked":
            chat.slot._stop_generation += 1
            reason = STOP_REASON_CANCELLED
        usage = TurnUsage(credits=0.25)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=reason, usage=usage)

    chat.answers.append(_answers)
    row = chat.slot.append("user", "three", "msg msg-u")
    turn = run_as_slot_task(
        chat.slot, chat_runner._run_chat(chat.state, chat.slot, "three", _current_message=row)
    )
    await asyncio.gather(turn, return_exceptions=True)
    await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)

    [turn_exit] = exits
    assert turn_exit.billed == (None if stopped_in == "the reply" else TurnUsage(credits=0.25))
    assert copies == []
    assert chat.path.read_bytes().startswith(before)
    assert [text for role, text in chat.rows() if role == "user"] == ["one", "two", "three"]
    assert [text for role, text in chat.rows() if role == "assistant"][-1] == "third"
    assert chat.ends() == ["first", "second", "third"]
    assert "turn_in_flight_generation" not in chat.state.conversation_log.get_metadata(KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", ["at once", "after a newer queue save", "never"])
async def test_a_message_from_an_inbox_is_on_disk_before_the_engine_gets_it(
    chat, copies, monkeypatch, saved
) -> None:
    """An inbox looks for its id after a restart. A turn that cannot save it does not run."""
    await chat.turn("one", _says("first"))
    await chat.turn("two", _says("second"))
    copies.clear()
    asked: list[bytes] = []

    def _answers():
        asked.append(chat.path.read_bytes())
        return _async_iter(_says("third"))

    real_save, refused = chat_persistence._save_slot_to_history, []

    def _save(*args: Any, **kwargs: Any) -> bool:
        if saved == "never":
            raise OSError("no space")
        if saved == "after a newer queue save" and not refused:
            refused.append(True)
            return False
        return real_save(*args, **kwargs)

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", _save)
    await chat.turn("three", _answers, meta={DELIVERY_ID_META_KEY: "evt_1"})

    assert copies == []
    if saved != "never":
        [at_start] = asked
        last = json.loads(at_start.splitlines()[-1])
        assert (last["content"], last["meta"][DELIVERY_ID_META_KEY]) == ("three", "evt_1")
    else:
        assert asked == []
        assert any("did not run it" in str(m["content"]) for m in chat.slot.messages)


# ── the message that opened the turn is saved once ───────────────────────────


@pytest.mark.asyncio
async def test_a_turn_that_tries_again_by_itself_keeps_one_message(chat) -> None:
    await chat.turn("one", _says("first"))
    row = chat.slot.append("user", "two", "msg msg-u")
    chat.answers += [_dies, _says("second")]
    first = await run_as_slot_task(
        chat.slot, chat_runner._run_chat(chat.state, chat.slot, "two", _current_message=row)
    )
    await await_successor(chat.slot, first)
    await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)

    said = [text for role, text in chat.rows() if role in ("user", "assistant")]
    assert said == ["one", "first", "two", "second"]
    assert chat.ends() == ["first", "second"]


@pytest.mark.asyncio
async def test_a_cancelled_turn_keeps_one_message(chat) -> None:
    await chat.turn("one", _says("first"))
    streaming = asyncio.Event()

    async def _hangs():
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="half an ans")
        streaming.set()
        await asyncio.Event().wait()

    chat.answers.append(_hangs)
    row = chat.slot.append("user", "two", "msg msg-u")
    chat.slot.task = asyncio.ensure_future(
        chat_runner._run_chat(chat.state, chat.slot, "two", _current_message=row)
    )
    await await_until(asyncio.ensure_future(streaming.wait()), what="the reply to start")
    assert chat.rows()[-1] == ("user", "two"), "saved before the engine answered"

    chat.slot.task.cancel()
    await asyncio.wait([chat.slot.task], timeout=5)
    await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)

    assert [text for role, text in chat.rows() if role == "user"] == ["one", "two"]
    assert "turn_in_flight_generation" not in chat.state.conversation_log.get_metadata(KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "body", "expected"),
    [
        (
            "edit-resend",
            {"content": "two, edited"},
            [("user", "two, edited"), ("assistant", "again")],
        ),
        ("regenerate", {}, [("user", "two"), ("assistant", "again")]),
    ],
)
async def test_an_edited_or_regenerated_message_is_there_once(chat, route, body, expected) -> None:
    chat.state.sessions.aflush = AsyncMock()
    chat.state.sessions._session_map.get = MagicMock(return_value="")
    await chat.turn("one", _says("first"))
    await chat.turn("two", _says("second"))
    prompts: list[Any] = []

    def _answers():
        prompts.append(chat.rows())
        return _async_iter(_says("again"))

    chat.answers.append(_answers)
    if route == "edit-resend":
        index = next(i for i, m in enumerate(chat.slot.messages) if m["content"] == "two")
        body = {**body, "index": index}
    async with _client(chat.state) as client:
        response = await client.post(f"/api/chat/slots/chat-1/{route}", json=body)
        assert response.status == 200, await response.text()
        await await_until(chat.slot.task, what="the turn that runs again")
    await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)

    assert chat.rows() == [("user", "one"), ("assistant", "first"), *expected]
    assert [text for role, text in prompts[0] if role == "user"] == ["one", expected[0][1]]
    assert chat.ends() == ["first", "again"]


@pytest.mark.asyncio
async def test_a_stop_hook_that_asks_for_more_keeps_one_message_and_one_end(chat) -> None:
    await chat.turn("one", _says("first"))
    block = json.dumps({"decision": "block", "reason": "Read the log first."})
    asked: list[str] = []

    async def _fire(event: Any, *_args: Any, **_kwargs: Any) -> list[SimpleNamespace]:
        if "stop" not in str(event).lower() or asked:
            return []
        asked.append(str(event))
        return [SimpleNamespace(exit_code=0, stdout=block, stderr="", hook_name="gate")]

    chat.state._hook_store.fire = _fire
    row = chat.slot.append("user", "two", "msg msg-u")
    chat.answers += [_says("too soon"), _says("read it")]
    first = await run_as_slot_task(
        chat.slot, chat_runner._run_chat(chat.state, chat.slot, "two", _current_message=row)
    )
    await await_successor(chat.slot, first)
    await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)

    assert asked
    said = [text for role, text in chat.rows() if role in ("user", "assistant")]
    assert said[:4] == ["one", "first", "two", "too soon"]
    assert said[-1] == "read it"
    assert sum(HOOK_CONTINUATION_RECOVERY_PREFIX in text for _role, text in chat.rows()) <= 1
    # The first reply was not the end of the turn: the hook sent it on.
    assert chat.ends() == ["first", "read it"]


# ── the process dies ─────────────────────────────────────────────────────────


def _dead(*_args: Any, **_kwargs: Any) -> Any:
    raise SystemExit("the process is gone")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("where", "users", "notices"),
    [
        # Nothing was saved yet: the message was never taken, and nothing says it was.
        ("before the message is saved", ["one"], 0),
        # The message is safe. Nothing says a turn was running, so no notice.
        ("before the turn is marked", ["one", "two"], 0),
        ("while the engine answers", ["one", "two"], 1),
        # The reply is saved and only the clear is lost: the turn did end.
        ("before the mark is cleared", ["one", "two"], 0),
    ],
)
async def test_a_dead_process_leaves_the_message_once(
    chat, monkeypatch, where, users, notices
) -> None:
    from kiro_crew import history_turn_state

    await chat.turn("one", _says("first"))
    left: dict[str, bytes] = {}
    state_file = history_turn_state.state_file(chat.path.parent, chat.path.stem)

    def _dies_here() -> None:
        """Keep the bytes of this moment: what the next process will find."""
        left["transcript"] = chat.path.read_bytes()
        left["state"] = state_file.read_bytes() if state_file.exists() else b""

    real_save, real_record = chat_persistence._save_slot_to_history, history_turn_state.record

    def _save(*args: Any, **kwargs: Any) -> bool:
        if where == "before the message is saved" and not left:
            _dies_here()
        return real_save(*args, **kwargs)

    def _record(path: Path, on_disk: str, built: str, generation: int, anchor: Any) -> None:
        running = where == "before the turn is marked" and generation > 0
        ended = where == "before the mark is cleared" and generation == 0
        if (running or ended) and not left:
            _dies_here()
        real_record(path, on_disk, built, generation, anchor)

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", _save)
    monkeypatch.setattr(history_turn_state, "record", _record)

    def _answers():
        if where == "while the engine answers":
            _dies_here()
        return _async_iter(_says("second"))

    await chat.turn("two", _answers)
    assert left, "the test never reached the moment it names"
    chat.path.write_bytes(left["transcript"])
    if left["state"]:
        state_file.write_bytes(left["state"])
    else:
        state_file.unlink(missing_ok=True)

    restored = await asyncio.to_thread(chat.after_a_restart)

    assert [m["content"] for m in restored.messages if m["role"] == "user"] == users
    kinds = [(m.get("meta") or {}).get("kind") for m in restored.messages]
    assert kinds.count(_RESTART_KIND) == notices
    # And the next start, from what this one saved, says the same.
    assert await asyncio.to_thread(_save_slot_to_history, chat.state, restored, force=True)
    again = await asyncio.to_thread(chat.after_a_restart)
    assert [(m["role"], m["content"]) for m in again.messages] == [
        (m["role"], m["content"]) for m in restored.messages
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("rows_landed", [True, False])
async def test_a_dead_process_after_a_cancelled_turn_says_cut_only_if_its_rows_were_lost(
    chat, monkeypatch, rows_landed
) -> None:
    """The state names the turn's last row before the save that writes that row."""
    from kiro_crew import history_turn_state

    await chat.turn("one", _says("first"))
    state_file = history_turn_state.state_file(chat.path.parent, chat.path.stem)
    left: dict[str, bytes] = {}
    streaming = asyncio.Event()

    async def _hangs():
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="half an ans")
        left["running"] = chat.path.read_bytes()
        streaming.set()
        await asyncio.Event().wait()

    real_record = history_turn_state.record

    def _record(path: Path, on_disk: str, built: str, generation: int, anchor: Any) -> None:
        if generation == 0 and "ended" not in left:
            left["ended"], left["state"] = chat.path.read_bytes(), state_file.read_bytes()
        real_record(path, on_disk, built, generation, anchor)

    chat.answers.append(_hangs)
    row = chat.slot.append("user", "two", "msg msg-u")
    chat.slot.task = asyncio.ensure_future(
        chat_runner._run_chat(chat.state, chat.slot, "two", _current_message=row)
    )
    await await_until(asyncio.ensure_future(streaming.wait()), what="the reply to start")
    monkeypatch.setattr(history_turn_state, "record", _record)
    chat.slot.task.cancel()
    await asyncio.wait([chat.slot.task], timeout=5)
    assert left["ended"] != left["running"], "the cancelled turn saved a row of its own"
    chat.path.write_bytes(left["ended" if rows_landed else "running"])
    state_file.parent.mkdir(exist_ok=True)
    state_file.write_bytes(left["state"])

    restored = await asyncio.to_thread(chat.after_a_restart)

    kinds = [(m.get("meta") or {}).get("kind") for m in restored.messages]
    assert kinds.count(_RESTART_KIND) == int(not rows_landed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("where", "notices"),
    [
        ("while the engine answers", 1),
        ("before the mark is cleared", 0),
        ("after the turn", 0),
        ("after a stop with no answer", 0),
    ],
)
async def test_a_greeting_in_an_empty_chat_is_cut_only_if_it_did_not_finish(
    chat, monkeypatch, where, notices
) -> None:
    """The app's own prompt opens the first turn, and it is never a row of the chat."""
    from kiro_crew import history_turn_state

    log = chat.state.conversation_log
    chat.slot.folder_id = "work"
    await asyncio.to_thread(log.update_metadata, KEY, {"folder_id": "work"})
    state_file = history_turn_state.state_file(chat.path.parent, chat.path.stem)
    left: dict[str, bytes] = {}

    def _dies_here() -> None:
        left["transcript"] = chat.path.read_bytes()
        left["state"] = state_file.read_bytes() if state_file.exists() else b""

    real_record = history_turn_state.record

    def _record(path: Path, on_disk: str, built: str, generation: int, anchor: Any) -> None:
        if where == "before the mark is cleared" and generation == 0 and not left:
            _dies_here()
        real_record(path, on_disk, built, generation, anchor)

    monkeypatch.setattr(history_turn_state, "record", _record)

    async def _answers():
        if where == "while the engine answers":
            _dies_here()
        if where == "after a stop with no answer":
            raise asyncio.CancelledError
        for event in _says("welcome"):
            yield event

    chat.answers.append(_answers)
    turn = run_as_slot_task(chat.slot, chat_runner._run_chat(chat.state, chat.slot, "GREET NOW"))
    await asyncio.gather(turn, return_exceptions=True)
    if not left:
        _dies_here()
    assert b"GREET NOW" not in left["transcript"] + left["state"]
    assert not json.loads(left["transcript"].splitlines()[0]).get("turn_in_flight_generation")
    chat.path.write_bytes(left["transcript"])
    state_file.parent.mkdir(exist_ok=True)
    state_file.write_bytes(left["state"])

    restored = await asyncio.to_thread(chat.after_a_restart)

    kinds = [(m.get("meta") or {}).get("kind") for m in restored.messages]
    assert kinds.count(_RESTART_KIND) == notices


def test_only_the_live_loaded_slot_changes_the_state_of_an_empty_chat(chat, monkeypatch) -> None:
    """A row not loaded yet has not read what a cut turn left, and a replaced slot is not
    the one whose turn runs."""
    from kiro_crew import history_turn_state

    chat.state.conversation_log.update_metadata(KEY, {"folder_id": "work"})
    chat.slot._turn_in_flight_generation = 3
    assert _save_slot_to_history(chat.state, chat.slot, force=True)
    state_file = history_turn_state.state_file(chat.path.parent, chat.path.stem)
    running = state_file.read_bytes()
    chat.slot._turn_in_flight_generation = 0

    with monkeypatch.context() as patch:
        patch.setattr(type(chat.slot), "window_pending", True)
        assert _save_slot_to_history(chat.state, chat.slot, force=True)
        assert state_file.read_bytes() == running
    chat.state._slots.pop("chat-1")
    chat.state.get_or_create_slot("chat-1")
    assert _save_slot_to_history(chat.state, chat.slot, force=True, expected_slot_name="chat-1")
    assert state_file.read_bytes() == running
