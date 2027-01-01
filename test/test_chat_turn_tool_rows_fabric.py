"""With the runtime fabric on, a turn finds the rows of a tool call in a table of its own.

Main's turn walks all rows of the chat for them, several times a call. The table has to
give what those walks give: the same row objects, the same notes of the backend session, and
so the same frames and rows of the turn. The comparisons below ask both ways about one chat,
with the switch off and with it on.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import random
import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from turn_harness import (
    APPROVED,
    CANCEL_TURN,
    REJECTED,
    STOP,
    UNANSWERED,
    Do,
    Raise,
    ScriptedProvider,
    SlotSpec,
    Step,
    TurnContext,
    TurnRecord,
    TurnScript,
    run_turn,
)

from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update
from kiro_crew.acp.client import AcpProcessDied
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    EVENT_TOOL_RESULT,
    AcpEvent,
)
from kiro_crew.dashboard import chat_runner, chat_tool_data, run_clock, tool_rows_fabric
from kiro_crew.dashboard.chat_turn import file_change_shapes, file_change_v3, tool_rows
from kiro_crew.dashboard.chat_utils_injected_rows import (
    _remove_queued_by_id,
    _reorder_queued_rows,
)
from kiro_crew.testing.clock import ManualClock

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

SWITCH = "KIROCREW_RUNTIME_FABRIC"
CALLS = ("call-a", "call-b", "call-c")
Row = dict[str, Any]


class _Chat:
    """One chat and two turns that read it: the first with the switch off, the other on."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, rows: int) -> None:
        self._monkeypatch = monkeypatch
        self._made = itertools.count()
        self.slots = [SimpleNamespace(key="chat", _tool_row_sessions={}) for _ in range(2)]
        self.client = SimpleNamespace(session_id="session-0")
        self.rows = []
        for n in range(rows):
            self.rows.append(self.row(call=CALLS[n % 3]))
        self.start_turn()

    @property
    def rows(self) -> list[Row]:
        return self.slots[0].messages

    @rows.setter
    def rows(self, rows: list[Row]) -> None:
        for slot in self.slots:
            slot.messages = rows

    def row(self, role: str = "tool", call: str = CALLS[0]) -> Row:
        """One in seven has no id of its own. Rows of other roles hold a call's id too: only a
        tool row is a row of the call."""
        n = next(self._made)
        meta = {"tool_call_id": call} if role != "chunk" else {}
        if meta and n % 7:
            meta["mid"] = f"mid-{n}"
        if role == "queued":
            meta["queueId"] = f"queue-{n}"
        return {"role": role, "content": f"row {n}", "ts": f"ts-{n}", "meta": meta}

    def start_turn(self) -> None:
        before = frozenset(row["ts"] for row in self.rows)
        self.turns = [
            SimpleNamespace(
                slot=slot, client=self.client, _rows_before_turn=before, _turn_tool_calls=0
            )
            for slot in self.slots
        ]

    def both(self, ask: Callable[[Any], Any]) -> list[Any]:
        """What *ask* gives for the turn with the switch off and for the one with it on."""
        answers = []
        for switch, turn in zip("01", self.turns):
            self._monkeypatch.setenv(SWITCH, switch)
            answers.append(ask(turn))
        return answers

    def check(self, call: str) -> None:
        """Every question a frame of *call* asks, in the order a result asks them."""
        held = [r for r in self.rows if r["role"] == "tool" and r["meta"]["tool_call_id"] == call]
        assert _ids(tool_rows_fabric.rows_of_call(self.turns[1], call)) == _ids(held)
        walk, table = self.both(lambda turn: _ids(chat_tool_data._rows_of(turn, call)))
        assert table == walk
        walk, table = self.both(lambda turn: tool_rows._rows_of_other_sessions(turn, call))
        assert table == walk
        walk, table = (slot._tool_row_sessions for slot in self.slots)
        assert table == walk


def _ids(rows: Iterable[Row]) -> list[int]:
    """The rows by identity: an equal copy of a row is another row."""
    return [id(row) for row in rows]


def _at(rows: list[Row], rng: random.Random) -> int:
    return rng.randrange(len(rows))


def _flush_reply(chat: _Chat, rng: random.Random) -> None:
    chat.rows = [row for row in chat.rows if row["role"] != "chunk"] + [chat.row("assistant")]


def _trim_head(chat: _Chat, rng: random.Random) -> None:
    del chat.rows[: rng.randint(1, 3)]


def _cut_tail(chat: _Chat, rng: random.Random) -> None:
    del chat.rows[-rng.randint(1, 3) :]


def _unqueue(chat: _Chat, rng: random.Random) -> None:
    queued = [row["meta"]["queueId"] for row in chat.rows if row["role"] == "queued"]
    if queued:
        _remove_queued_by_id(chat.rows, rng.choice(queued))


def _reorder_queue(chat: _Chat, rng: random.Random) -> None:
    queued = [row["meta"]["queueId"] for row in chat.rows if row["role"] == "queued"]
    rng.shuffle(queued)
    _reorder_queued_rows(chat.rows, queued)


def _remove_row(chat: _Chat, rng: random.Random) -> None:
    del chat.rows[_at(chat.rows, rng)]


def _insert_row(chat: _Chat, rng: random.Random) -> None:
    chat.rows.insert(_at(chat.rows, rng), chat.row(call=rng.choice(CALLS)))


def _swap_rows(chat: _Chat, rng: random.Random) -> None:
    a, b = _at(chat.rows, rng), _at(chat.rows, rng)
    chat.rows[a], chat.rows[b] = chat.rows[b], chat.rows[a]


def _put_equal_row(chat: _Chat, rng: random.Random) -> None:
    at = _at(chat.rows, rng)
    chat.rows[at] = copy.deepcopy(chat.rows[at])


def _repeat_row(chat: _Chat, rng: random.Random) -> None:
    chat.rows.append(copy.deepcopy(rng.choice(chat.rows)))


def _fill_again(chat: _Chat, rng: random.Random) -> None:
    rows = copy.deepcopy(chat.rows)
    chat.rows.clear()
    chat.rows.extend(rows)


def _restart(chat: _Chat, rng: random.Random) -> None:
    chat.rows = copy.deepcopy(chat.rows)
    for slot in chat.slots:
        slot._tool_row_sessions = {}
    chat.start_turn()


#: What can happen to a chat's rows besides an append, by who does it.
CHANGES: dict[str, Callable[[_Chat, random.Random], None]] = {
    "the row limit": _trim_head,
    "a flushed reply takes the place of its chunk rows": _flush_reply,
    "a queued message leaves": _unqueue,
    "the queue is put in another order": _reorder_queue,
    "a rewind": _cut_tail,
    "a regenerated reply replaces one": _remove_row,
    "a channel's window is filled again": _fill_again,
    "a restart": _restart,
    "an unknown writer inserts a row": _insert_row,
    "an unknown writer swaps two rows": _swap_rows,
    "an unknown writer puts an equal row in place": _put_equal_row,
    "an unknown writer repeats a row": _repeat_row,
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_a_change_of_the_rows_is_seen_at_the_next_question(change, monkeypatch) -> None:
    for seed in range(25):
        rng = random.Random(seed)
        chat = _Chat(monkeypatch, rows=12)
        for role in ("tool", "chunk", "queued", "tool", "chunk", "queued"):
            chat.rows.append(chat.row(role, call=rng.choice(CALLS)))
        for call in CALLS:
            chat.check(call)
        for session in ("session-1", "session-2"):
            chat.client.session_id = session
            change(chat, rng)
            chat.rows.append(chat.row(call=rng.choice(CALLS)))
            for call in CALLS:
                chat.check(call)


@pytest.mark.parametrize("leave", [_flush_reply, _unqueue, _cut_tail])
def test_rows_of_the_turn_that_leave_make_no_new_table(leave, monkeypatch) -> None:
    """Whichever of them leave: the turn's first row, or one of two that have the same id. Others
    leave the front at the same time."""
    for seed in range(25):
        rng = random.Random(seed)
        chat = _Chat(monkeypatch, rows=12)
        chat.check(CALLS[0])
        table = vars(chat.turns[1])[tool_rows_fabric._TABLE]
        for _ in range(6):
            for role in rng.choices(("tool", "chunk", "queued", "notice"), k=6):
                chat.rows.append(chat.row(role, call=rng.choice(CALLS)))
            chat.rows.append(copy.deepcopy(chat.rows[-1]))
            chat.check(rng.choice(CALLS))
            leave(chat, rng)
            if rng.random() < 0.5:
                _trim_head(chat, rng)
            chat.check(rng.choice(CALLS))
        assert vars(chat.turns[1])[tool_rows_fabric._TABLE] is table


@pytest.mark.parametrize("seed", range(40))
def test_the_table_answers_as_the_walks_over_a_chat_s_life(seed, monkeypatch) -> None:
    rng = random.Random(seed)
    chat = _Chat(monkeypatch, rows=20)
    for _ in range(200):
        for _ in range(rng.randint(0, 4)):
            role = rng.choice(("tool", "tool", "tool", "assistant", "chunk", "queued"))
            chat.rows.append(chat.row(role, call=rng.choice(CALLS)))
        if rng.random() < 0.3:
            rng.choice(list(CHANGES.values()))(chat, rng)
        if rng.random() < 0.1:
            # No session, as after a stop or a death: nothing is noted until there is one.
            chat.client.session_id = rng.choice(("session-0", "session-1", "session-2", ""))
        if rng.random() < 0.05:
            chat.start_turn()
        if rng.random() < 0.7:
            chat.check(rng.choice(CALLS))


def test_a_turn_that_makes_no_call_is_noted_without_a_table(monkeypatch) -> None:
    """Its rows are those of a refused approval, say, and are noted once, at its end. The
    noting of its first call makes the table the call's questions then read."""
    chat = _Chat(monkeypatch, rows=6)
    chat.rows.append(chat.row())
    chat.both(tool_rows._note_turn_tool_rows)
    walk, table = (slot._tool_row_sessions for slot in chat.slots)
    assert table == walk and len(walk) == 1
    assert tool_rows_fabric._TABLE not in vars(chat.turns[1])
    chat.rows.append(chat.row())
    for turn in chat.turns:
        turn._turn_tool_calls = 1
    chat.both(tool_rows._note_turn_tool_rows)
    assert tool_rows_fabric._TABLE in vars(chat.turns[1])
    chat.check(CALLS[0])


@pytest.mark.parametrize("mids", [None, [], ["m1"], ["m1", "m3"], ["m3", "left the chat"]])
def test_a_flush_finds_every_chunk_row_wherever_its_segment_starts(mids) -> None:
    roles = ["user", "assistant", "tool", "assistant", "chunk", "assistant", "chunk", "notice"]
    roles += ["chunk", "tool", "chunk"]
    rows = [{"role": role, "meta": {"mid": f"m{n}"}} for n, role in enumerate(roles)]
    slot = SimpleNamespace(messages=rows, _turn_reply_mids=mids)
    for end in range(len(rows) + 1):
        kept = [row for row in rows[:end] if row["role"] != "chunk"]
        assert _ids(tool_rows_fabric.head_without_chunks(slot, end)) == _ids(kept)


# ── whole turns ─────────────────────────────────────────────────────────────

_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")
_STOPPED = AcpEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")
#: What two runs of one script do not share: the time of an answer; random ids, each of which
#: gets a name by the order in which they come; and the times of rows, which are only told to be
#: times: on a coarse clock two rows carry the same one in one run and not in the other.
_ANSWERED_AT = re.compile(r'"resolved_at": [\d.]+')
_MADE_UP = re.compile(r'"(?:m-[0-9a-f]{16}|[0-9a-f]{12}|[0-9a-f]{32})"')
_A_TIME = re.compile(r'"\d{4}-\d\d-\d\dT[^"]+"')


@pytest.fixture
def no_time_passes(monkeypatch) -> None:
    """A turn that takes no time has no seconds to report, and its reply no footer about them."""
    ManualClock().install(monkeypatch, run_clock)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.turn_stats_meta", lambda *_, **__: None)


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _call(call: str, title: str = "Running: git status", **fields: Any) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=call, title=title, **fields)


def _result(call: str, output: str, status: str = "completed", **fields: Any) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id=call,
        tool_output=output,
        tool_final=status == "completed",
        tool_status=status,
        **fields,
    )


def _queue_a_message(ctx: TurnContext, name: str) -> None:
    ctx.slot.append("queued", name, "", meta={"queueId": name})


#: What can come while the call *n* runs. All but the first put rows in the chat that leave it
#: again: the rows of streamed text when the next call ends it, and a queued message at once
#: (``_remove_queued_by_id`` would read every row to find it).
MEANWHILE: dict[str, Callable[[int], list[Step]]] = {
    "nothing": lambda n: [],
    "text": lambda n: [_text("More of it. ")],
    "text around a notice": lambda n: [
        _text("More of it. "),
        Do(lambda ctx: ctx.slot.append("notice", "A notice", "")),
        _text("And the rest. "),
    ],
    "a call in an open code block": lambda n: [
        _text("```\nsome code\n"),
        _call(f"in-{n}"),
        _text("```\n"),
    ],
    "a queued message that leaves": lambda n: [
        Do(partial(_queue_a_message, name=f"queue-{n}")),
        _result(f"call-{n}", "a line"),
        Do(lambda ctx: ctx.slot.messages.pop()),
    ],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("meanwhile", MEANWHILE.values(), ids=MEANWHILE)
@pytest.mark.parametrize("earlier, limit", [(40, 10_000), (400, 10_000), (400, 400)])
async def test_a_call_reads_no_row_that_was_there_before_it(
    earlier, limit, meanwhile, monkeypatch
) -> None:
    """Neither a row of an earlier turn nor one of this turn's earlier calls, whatever comes while
    it runs. The first call after an unknown writer makes the table, which reads all of them
    once. At the row limit every new row puts the oldest one out, and only that one is read."""
    monkeypatch.setattr("kiro_crew.dashboard.state._MAX_SLOT_MESSAGES", limit)
    reads, marks = [0], []

    class _Counted(dict):
        def get(self, *args: Any) -> Any:
            reads[0] += 1
            return super().get(*args)

    def _count_reads(ctx: TurnContext) -> None:
        ctx.slot.messages = [_Counted(row) for row in ctx.slot.messages]

    steps: list[Step] = []
    for n in range(10):
        steps += [Do(_count_reads)] if n == 5 else []
        steps += [Do(lambda _ctx: marks.append(reads[0])), _text(f"Step {n} comes now. ")]
        steps += [_call(f"call-{n}"), *meanwhile(n)]
        steps += [_result(f"call-{n}", "a line"), _result(f"call-{n}", "done")]
        steps += [_call(f"bad-{n}", read_path_arg="a.txt"), _result(f"bad-{n}", "no", "failed")]
    await run_turn(
        TurnScript(events=[*steps, _DONE]),
        slot=SlotSpec(rows=[("user", "a question"), ("assistant", "an answer")] * (earlier // 2)),
    )
    per_step = [after - before for before, after in zip(marks[5:], marks[6:])]
    assert per_step[0] > earlier, per_step
    assert max(per_step[1:]) < 20, per_step


# The steps below are drawn by seed: calls and their results, refused and failed ones, approvals
# a person gives, refuses or stops, text, and rows that other writers put in, take out and move.
# A turn ends in order, by a stop, or by the engine's death. The turn after it is on the same
# session, on a new one that issues the same ids again, or on a chat read back from disk.
def _fill_window_again(ctx: TurnContext, roles: Iterable[str] = ()) -> None:
    rows = [row for row in ctx.slot.messages if not roles or row["role"] in roles]
    ctx.slot.messages = [json.loads(json.dumps(row)) for row in rows]


def _steps(rng: random.Random, answers: dict[str, Any]) -> list[Step]:
    steps: list[Step] = []
    for _ in range(rng.randint(4, 12)):
        call, name, drawn = rng.choice(CALLS), f"{rng.getrandbits(32):08x}", rng.randrange(14)
        if drawn == 0:
            steps.append(_text(f"Some text {name}. "))
            if rng.random() < 0.5:
                notice = Do(lambda ctx, n=name: ctx.slot.append("notice", f"A notice {n}", ""))
                steps += [notice, _text("And the rest of it. ")]
        elif drawn <= 3:
            read = {"read_path_arg": "a.txt"} if rng.random() < 0.5 else {}
            steps.append(_call(call, f"Running: step {name}", **read))
        elif drawn == 4:
            title = f"Running: refined {name}"
            steps.append(AcpEvent(kind=EVENT_TOOL_CALL_UPDATE, tool_call_id=call, title=title))
        elif drawn == 5:
            steps.append(_result(call, f"a line {name}", status=""))
        elif drawn <= 8:
            steps.append(_result(call, f"output {name}", rng.choice(("completed", "failed"))))
        elif drawn == 9:
            steps.append(_result(call, "too long", tool_output_dropped=True))
        elif drawn == 10:
            answers[name] = rng.choice(
                (APPROVED, APPROVED, REJECTED, UNANSWERED, STOP, CANCEL_TURN)
            )
            ask = AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id=name, tool_call_id=call)
            steps.append(replace(ask, title=f"Running: ask {name}", tool_kind="execute"))
            if rng.random() < 0.5:
                # Once approved the call has two rows, and its failure is told to both in order.
                steps.insert(-1, _call(call, f"Running: step {name}", read_path_arg="a.txt"))
                steps.append(_result(call, f"output {name}", "failed"))
        elif drawn == 11:
            steps += [Do(partial(_queue_a_message, name=name)), _result(call, name, status="")]
            if rng.random() < 0.5:
                steps.append(Do(lambda ctx, n=name: _reorder_queued_rows(ctx.slot.messages, [n])))
            else:
                steps.append(Do(lambda ctx, n=name: _remove_queued_by_id(ctx.slot.messages, n)))
        elif drawn == 12:
            steps.append(Do(lambda ctx, n=name: ctx.slot.append("notice", f"A notice {n}", "")))
        else:
            steps.append(Do(_fill_window_again))
    died = Raise(AcpProcessDied("process exited"))
    return [*steps, rng.choice((_DONE, _DONE, _DONE, _STOPPED, died))]


def _story(rng: random.Random, notes: list[dict[str, str]]) -> TurnScript:
    """Four turns of one chat. *notes* gets the notes it has before each, and after the last."""

    def _before_turn(ctx: TurnContext, restart: bool = False) -> None:
        notes.append(dict(ctx.slot._tool_row_sessions))
        if restart:
            _fill_window_again(ctx, roles=("user", "assistant", "tool"))
            ctx.slot._tool_row_sessions = {}

    script, session = TurnScript(events=[_DONE], setup=_before_turn), 9
    for _ in range(4):  # from the last turn back to the first
        answers: dict[str, Any] = {}
        script = TurnScript(
            events=_steps(rng, answers),
            answers=answers,
            setup=partial(_before_turn, restart=rng.random() < 0.3),
            provider=type("_Engine", (ScriptedProvider,), {"session_id": f"session-{session}"}),
            then=script,
        )
        session -= rng.randint(0, 1)
    return script


def _told(record: TurnRecord | None, notes: list[dict[str, str]]) -> list[str]:
    """All that the turns did, in order, and the notes."""
    lines: list[Any] = []
    while record is not None:
        # A notification (no kind) has a time of its own in it: its title will do.
        lines += [
            [f.channel, f.kind, f.payload if f.kind else f.payload["title"]]
            for f in record.ws_frames
        ]
        lines += [["window", row] for row in record.window]
        lines += [["saved", row] for row in record.history_rows]
        lines += [["asked", call.name, *call.args] for call in record.provider_calls]
        lines += [["audited", call.name, call.args, call.kwargs] for call in record.audit_events]
        lines += [["ended", record.stop_reason, len(record.successors)]]
        record = record.then
    names: dict[str, str] = {}

    def _line(line: Any) -> str:
        text = _A_TIME.sub('"<a time>"', _ANSWERED_AT.sub("", json.dumps(line, default=str)))
        return _MADE_UP.sub(lambda found: names.setdefault(found[0], f"<{len(names)}>"), text)

    did = [_line(line) for line in lines]
    return did + sorted(_line([n, *note]) for n, held in enumerate(notes) for note in held.items())


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(12))
async def test_random_turns_end_the_same_with_the_switch_on_and_off(
    seed, monkeypatch, no_time_passes
) -> None:
    """The same rows and notes, and the same frames in the same order, over four turns of a chat
    that is near its row limit in two seeds of three."""
    if seed % 3:
        monkeypatch.setattr("kiro_crew.dashboard.state._MAX_SLOT_MESSAGES", 24)
    told = []
    for switch in "01":
        monkeypatch.setenv(SWITCH, switch)
        notes: list[dict[str, str]] = []
        script = _story(random.Random(seed), notes)
        rows = [("user", "a question"), ("assistant", "an answer")] * 8
        told.append(_told(await run_turn(script, slot=SlotSpec(rows=rows)), notes))
    walks, table = told
    assert table == walks


# ── the files a call writes ─────────────────────────────────────────────────
# A call that names no file to write makes no trip to a worker thread to look for one.

_PATCH = "*** Begin Patch\n*** Update File: {}\n*** End Patch"
#: What a call can send: the arguments of each write the snapshot function reads, those of calls
#: that write nothing, and an argument that none of them has.
_SENT: tuple[frozenset[str], ...] = (
    *(shape for _path, shape in file_change_shapes._HARNESS_WRITE_SHAPES),
    *(frozenset({key}) for key in file_change_shapes._PATCH_PARAM_KEYS),
    file_change_v3._COMMANDLESS_WRITE_KEYS,
    frozenset({"command", "path", "text", "oldStr", "newStr", "insertLine"}),
    frozenset({"command", "timeout", "__tool_use_purpose"}),
    frozenset({"path", "pattern", "limit"}),
)
_NAMES_A_FILE = {path for path, _shape in file_change_shapes._HARNESS_WRITE_SHAPES}
_COMMANDS = ("git status", "view", "", 7, ["create"], *sorted(chat_runner._WRITE_COMMANDS))


def _some_call(rng: random.Random, file: Path) -> AcpEvent:
    """A frame of some call with *file*, which holds "old", wherever it names one, whole or with
    arguments missing."""
    path = rng.choice((str(file), file.name, f"~/{file.name}", "", 7))
    drawn: dict[str, Any] = {"command": rng.choice(_COMMANDS), "oldStr": "old"}
    drawn |= dict.fromkeys(_NAMES_A_FILE, path)
    drawn |= dict.fromkeys(file_change_shapes._PATCH_PARAM_KEYS, _PATCH.format(path))
    sent = sorted(rng.choice(_SENT))
    keys = rng.sample(sent, rng.choice((len(sent), rng.randint(0, len(sent)))))
    keys += ["of another tool"] if rng.random() < 0.1 else []
    return AcpEvent(
        kind=EVENT_TOOL_CALL,
        raw_tool_params=(
            {key: drawn.get(key, "text") for key in keys} if rng.random() < 0.8 else None
        ),
        tool_input=rng.choice(("", _PATCH.format(path))),
        tool_kind=rng.choice(("", "edit", "execute")),
        tool_input_redacted=rng.random() < 0.1,
        mcp_server_name=rng.choice(("", "", "files")),
        diff_path=rng.choice(("", "", str(file), file.as_uri())),
        diff_old_text=rng.choice((None, "old")),
    )


def test_a_call_said_to_write_no_file_gives_no_snapshot(tmp_path) -> None:
    file = tmp_path / "held.txt"
    file.write_text("old", encoding="utf-8")
    rng, passed, snapped = random.Random(1), 0, 0
    for _ in range(4000):
        call = _some_call(rng, file)
        found = chat_runner._snapshot_tool_writes(call, str(tmp_path))
        if tool_rows_fabric.writes_no_file(call):
            assert found == [], call
            passed += 1
        snapped += bool(found)
    assert passed > 500 and snapped > 500


def _recorded_calls(frames: Path) -> list[AcpEvent]:
    kept = ("tool_input", "tool_input_redacted", "tool_name", "mcp_server_name", "raw_params")
    caches: dict[str, Any] = {f"{name}_cache": {} for name in (*kept, "shell")}
    caches["cache_scope"] = "test"
    events = []
    for line in frames.read_text(encoding="utf-8").splitlines():
        frame = json.loads(line)
        if frame.get("method") == "session/update":
            events += parse_session_update(frame["params"]["update"], **caches)
    return [e for e in events if e.kind in (EVENT_TOOL_CALL, EVENT_TOOL_CALL_UPDATE)]


def test_no_recorded_write_of_any_harness_is_passed_over(tmp_path) -> None:
    passed, snapped = [], 0
    for frames in sorted((Path(__file__).parent / "fixtures" / "acp_frames").rglob("*.jsonl")):
        for call in _recorded_calls(frames):
            found = chat_runner._snapshot_tool_writes(call, str(tmp_path))
            snapped += bool(found)
            if tool_rows_fabric.writes_no_file(call):
                assert found == [], (frames, call)
                passed.append(call)
    assert snapped
    shells = [call for call in passed if call.is_shell and call.raw_tool_params]
    assert shells, "the recorded shell calls still go to a thread"


@pytest.mark.asyncio
async def test_only_a_call_that_writes_a_file_goes_to_a_thread_for_it(
    tmp_path, monkeypatch, no_time_passes
) -> None:
    made, real, looked = tmp_path / "made.txt", asyncio.to_thread, []

    def _to_thread(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if func is chat_runner._snapshot_tool_writes:
            looked[-1].append(args[0].tool_call_id)
        return real(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _to_thread)
    steps: list[Step] = [Do(lambda _ctx: made.unlink(missing_ok=True))]
    shell = {"raw_tool_params": {"command": "git status"}, "tool_kind": "execute"}
    read = {"raw_tool_params": {"path": str(made)}, "tool_kind": "read"}
    write = {"command": "create", "path": str(made), "file_text": "a line"}
    for call, sent in (
        ("shell", shell),
        ("read", read),
        ("write", {"raw_tool_params": write, "tool_kind": "edit"}),
    ):
        steps += [_call(call, **sent), _call(call, **sent)]
        steps[-1] = replace(steps[-1], kind=EVENT_TOOL_CALL_UPDATE)
        if call == "write":
            steps.append(Do(lambda _ctx: made.write_text("a line", encoding="utf-8") and None))
        steps.append(_result(call, "done"))
    told = []
    for switch in "01":
        monkeypatch.setenv(SWITCH, switch)
        looked.append([])
        record = await run_turn(TurnScript(events=[*steps, _text("All done."), _DONE]))
        (change,) = record.rows("assistant")[-1]["meta"]["file_changes"]
        assert (change["path"], change["after"]) == (str(made), "a line")
        told.append(_told(record, []))
    assert told[1] == told[0]
    assert looked == [["read", "read", "write", "write"], ["write", "write"]]
