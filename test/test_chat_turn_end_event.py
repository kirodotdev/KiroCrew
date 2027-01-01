"""``chat.turn.completed``: one ids-only frame for every turn that started, and none
for a turn that did not, sent after the turn's reply is in the chat.

The unit half pins the result words and the frame's shape; the turn half drives the
production ``_run_chat`` through ``turn_harness`` and reads what the frame said and
what the chat held at the moment it was sent.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import ws_event_scoping_helpers
from turn_harness import Do, Raise, TurnContext, TurnScript, run_turn
from ws_event_scoping_helpers import _allowed, _make_slot, _make_state

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    STOP_REASON_MAX_TOKENS,
    STOP_REASON_MAX_TURN_REQUESTS,
    STOP_REASON_REFUSAL,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TIMEOUT,
    STOP_REASON_TOOL_STALL,
    AcpEvent,
)
from kiro_crew.dashboard import turn_end_event as tee
from kiro_crew.dashboard.chat_runner import _TurnExit
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.dashboard.ws_event_scope import _SLOT_SCOPED_EVENTS, ws_event_allowed

_clear_module_caches = ws_event_scoping_helpers._clear_module_caches
_clear_ws_scope_module_caches = ws_event_scoping_helpers._clear_ws_scope_module_caches

# -- the result words ---------------------------------------------------------


@pytest.mark.parametrize(
    ("stop_reason", "terminal", "expected"),
    [
        (STOP_REASON_END_TURN, True, tee.RESULT_COMPLETED),
        ("", True, tee.RESULT_COMPLETED),
        (STOP_REASON_CANCELLED, True, tee.RESULT_CANCELLED),
        (STOP_REASON_CANCELLED, False, tee.RESULT_CANCELLED),
        (STOP_REASON_CANCEL_UNACKED, True, tee.RESULT_CANCELLED),
        (STOP_REASON_MAX_TOKENS, True, tee.RESULT_INCOMPLETE),
        (STOP_REASON_MAX_TURN_REQUESTS, True, tee.RESULT_INCOMPLETE),
        (STOP_REASON_REFUSAL, True, tee.RESULT_FAILED),
        (STOP_REASON_TIMEOUT, True, tee.RESULT_FAILED),
        (STOP_REASON_STALE_RECOVER, True, tee.RESULT_FAILED),
        (STOP_REASON_TOOL_STALL, True, tee.RESULT_FAILED),
        ("something new", True, tee.RESULT_FAILED),
        ("", False, tee.RESULT_FAILED),
        (STOP_REASON_END_TURN, False, tee.RESULT_FAILED),
    ],
)
def test_a_turn_that_ran_ends_in_one_of_the_four_words(stop_reason, terminal, expected):
    assert tee.ran_result(stop_reason, terminal=terminal) == expected
    assert expected in tee.RESULTS


def test_the_words_are_the_crew_api_turn_completed_words():
    assert tee.RESULTS == {  # flake-ok: the four words are a published contract
        "completed",
        "cancelled",
        "failed",
        "incomplete",
    }


class _Turn:
    """The fields of ``_ChatTurn`` the closer reads."""

    def __init__(self, *, terminal: dict | None, opened: bool, stop_reason: str = "") -> None:
        self._crew_log_terminal = terminal
        self._crew_log_turn_open = opened
        self._stop_reason = stop_reason
        self._terminal_synthetic = False
        self.turn_exit = _TurnExit()


def test_a_turn_that_never_opened_records_nothing():
    turn = _Turn(terminal=None, opened=False)
    tee.note_turn_closed(turn)  # type: ignore[arg-type]
    assert turn.turn_exit.ended is None


def test_the_stop_reason_on_the_turn_outranks_the_terminal_payload():
    turn = _Turn(
        terminal={"stop_reason": STOP_REASON_END_TURN},
        opened=True,
        stop_reason=STOP_REASON_CANCELLED,
    )
    tee.note_turn_closed(turn)  # type: ignore[arg-type]
    assert turn.turn_exit.ended == tee.RESULT_CANCELLED


class _State:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []
        self.sessions = None

    def broadcast_ws(self, kind: str, payload: Any = None) -> int:
        self.sent.append((kind, payload))
        return 0


class _Slot:
    key = "chat-7"
    _turn_generation = 4


def test_the_frame_carries_slot_turn_and_result_and_nothing_else():
    state, turn_exit = _State(), _TurnExit()
    turn_exit.ended = tee.RESULT_COMPLETED
    tee.announce_turn_end(state, _Slot(), turn_exit)  # type: ignore[arg-type]
    assert state.sent == [
        ("chat.turn.completed", {"slot": "chat-7", "turn": 4, "result": "completed"})
    ]


def test_the_frame_is_sent_once_and_not_without_a_result():
    state, turn_exit = _State(), _TurnExit()
    tee.announce_turn_end(state, _Slot(), turn_exit)  # type: ignore[arg-type]
    turn_exit.ended = tee.RESULT_FAILED
    tee.announce_turn_end(state, _Slot(), turn_exit)  # type: ignore[arg-type]
    tee.announce_turn_end(state, _Slot(), turn_exit)  # type: ignore[arg-type]
    assert [kind for kind, _ in state.sent] == ["chat.turn.completed"]


# -- who receives it ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("declared", "slot_key", "expected"),
    [
        ((), "own", True),
        ((), "person", False),
        (("slots:user",), "person", True),
        (("slots:user",), "foreign", False),
        (("slots:all",), "foreign", True),
    ],
)
def test_an_app_gets_it_for_exactly_the_chats_it_already_sees(declared, slot_key, expected):
    own = _make_slot(owner_app="viewer", origin=SlotOrigin.APP, key="own")
    foreign = _make_slot(owner_app="other-app", origin=SlotOrigin.APP, key="foreign")
    person = _make_slot(owner_app="", origin=SlotOrigin.USER, key="person")
    state = _make_state({"own": own, "foreign": foreign, "person": person})
    allowed = _allowed(*declared)

    def gets(kind: str) -> bool:
        payload = {"slot": slot_key, "turn": 1, "result": "completed"}
        return ws_event_allowed(kind, payload, app="viewer", allowed_events=allowed, state=state)

    assert tee.CHAT_TURN_COMPLETED in _SLOT_SCOPED_EVENTS
    assert gets("chat.turn.completed") is expected
    # The same answer chat_done gets: the frame widens nobody.
    assert gets("chat.turn.completed") is gets("chat_done")


# -- real turns ----------------------------------------------------------------------

_REPLY = "Here is the answer."


def _watch(seen: list[dict[str, Any]]):
    """A ``setup`` that records, at the moment each frame is sent, the frame and the
    assistant text the chat already holds."""

    def setup(ctx: TurnContext) -> None:
        send = ctx.state.broadcast_ws

        def broadcast(kind: str, payload: Any = None) -> int:
            if kind == tee.CHAT_TURN_COMPLETED:
                texts = [
                    str(row.get("content") or "")
                    for row in ctx.slot.messages
                    if row.get("role") == "assistant"
                ]
                errors = [row for row in ctx.slot.messages if row.get("role") == "error"]
                seen.append({"payload": payload, "texts": texts, "errors": errors})
            return send(kind, payload)

        ctx.state.broadcast_ws = broadcast

    return setup


def _frames(record) -> list[dict[str, Any]]:
    return [frame.payload for frame in record.frames(tee.CHAT_TURN_COMPLETED)]


async def _turn(events, **kwargs) -> tuple[Any, list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []
    record = await run_turn(TurnScript(events=events, setup=_watch(seen), **kwargs))
    return record, seen


@pytest.mark.asyncio
async def test_a_completed_turn_sends_one_frame_after_its_reply_is_in_the_chat():
    record, seen = await _turn(
        [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    [frame] = _frames(record)
    assert frame["result"] == "completed"
    assert set(frame) == {"slot", "turn", "result"}
    assert any(_REPLY in text for text in seen[0]["texts"])
    # chat_done is unchanged and still comes after: the chat went idle.
    kinds = [f.kind for f in record.ws_frames if f.kind in {tee.CHAT_TURN_COMPLETED, "chat_done"}]
    assert kinds == [tee.CHAT_TURN_COMPLETED, "chat_done"]
    done = record.frames("chat_done")[-1].payload
    assert frame["turn"] == done["turn"]


@pytest.mark.asyncio
async def test_a_stopped_turn_sends_cancelled_after_its_partial_reply_is_in_the_chat():
    record, seen = await _turn(
        [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED),
        ]
    )
    [frame] = _frames(record)
    assert frame["result"] == "cancelled"
    assert any(_REPLY in text for text in seen[0]["texts"])


@pytest.mark.asyncio
async def test_a_cancelled_task_sends_cancelled():
    record, _seen = await _turn(
        [AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY), Raise(asyncio.CancelledError())]
    )
    assert [frame["result"] for frame in _frames(record)] == ["cancelled"]


@pytest.mark.asyncio
async def test_a_failed_turn_sends_failed_after_its_partial_reply_is_in_the_chat():
    record, seen = await _turn(
        [AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY), Raise(RuntimeError("stream broke"))]
    )
    [frame] = _frames(record)
    assert frame["result"] == "failed"
    assert any(_REPLY in text for text in seen[0]["texts"])


@pytest.mark.asyncio
async def test_a_reply_cut_at_its_limit_sends_incomplete():
    record, seen = await _turn(
        [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_MAX_TOKENS),
        ]
    )
    [frame] = _frames(record)
    assert frame["result"] == "incomplete"
    assert any(_REPLY in text for text in seen[0]["texts"])


@pytest.mark.asyncio
async def test_two_turns_one_after_the_other_send_two_frames_in_order():
    first = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="one"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    second = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="two"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    record = await run_turn(TurnScript(events=first, then=TurnScript(events=second)))
    assert record.then is not None
    [one] = _frames(record)
    [two] = _frames(record.then)
    assert two["turn"] > one["turn"]
    assert one["slot"] == two["slot"]


@pytest.mark.asyncio
async def test_a_local_command_sends_no_frame():
    record = await run_turn(TurnScript(message="/help"))
    assert _frames(record) == []


def _draining(ctx: TurnContext) -> None:
    ctx.state.sessions.final_drain_started = True


@pytest.mark.asyncio
async def test_a_turn_the_shutdown_ends_sends_no_frame():
    # The shutdown skips this turn's transcript save, so no frame may promise it.
    record, _seen = await _turn(
        [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY),
            Do(_draining),
            Raise(asyncio.CancelledError()),
        ]
    )
    assert _frames(record) == []


@pytest.mark.asyncio
async def test_a_turn_that_lands_during_the_shutdown_still_sends_its_frame():
    record, seen = await _turn(
        [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY),
            Do(_draining),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    assert [frame["result"] for frame in _frames(record)] == ["completed"]
    assert any(_REPLY in text for text in seen[0]["texts"])


# -- the rule: a turn that started sends one frame, any other sends none --------
#
# Every way a turn can end, and whether it STARTED (its crew-log turn opened in
# ``_turn_dispatch_gates``). A started turn sends exactly one frame, except one the
# gateway shutdown cuts off before it lands; a turn that did not start sends none.
# The drivers below check these behaviors, and
# ``test_only_a_started_turn_records_a_result`` holds the code to the rule:
# only the crew-log closer writes a result, and only the turn's tail sends.

#: row -> (started, the frames it sends)
TURN_EXITS: dict[str, tuple[bool, tuple[str, ...]]] = {
    # Started: _turn_close_crew_log records it.
    "ran-completed": (True, ("completed",)),
    "ran-stopped": (True, ("cancelled",)),
    "ran-task-cancelled": (True, ("cancelled",)),
    "ran-failed": (True, ("failed",)),
    "ran-cut-at-limit": (True, ("incomplete",)),
    "ran-recovery-give-up": (True, ("failed",)),
    "two-turns-queued": (True, ("completed", "completed")),
    "landed-during-shutdown": (True, ("completed",)),
    "shutdown-cut-off": (True, ()),
    "finally-cut-short": (True, ("cancelled",)),
    "finally-failed": (True, ("failed",)),
    # Did not start: none.
    "stopped-while-acquiring": (False, ()),
    "admission-refused": (False, ()),
    "blocked-slash-in-admission": (False, ()),
    "dispatch-gate-refused": (False, ()),
    "dispatch-gate-stopped": (False, ()),
    "agent-started-nothing-pending": (False, ()),
    "fair-admission-refused": (False, ()),
    "fair-admission-access-removed": (False, ()),
    "fair-admission-expired": (False, ()),
    "fair-admission-cancelled": (False, ()),
    "stopped-in-fair-admission": (False, ()),
    "setup-raised": (False, ()),
    "read-only-chat": (False, ()),
    "replay-vetoed": (False, ()),
    "local-command": (False, ()),
    "slash-gate-channel-refusal": (False, ()),
    "send-admission-ended": (False, ()),
    "background-permit-abandoned": (False, ()),
    "task-cancelled-before-first-step": (False, ()),
}

#: Rows a real turn through ``turn_harness`` cannot reach: what covers each.
_COVERED_ELSEWHERE = {
    "finally-cut-short": (
        "test_a_turn_whose_finally_a_second_cancel_cuts_short_sends_cancelled_with_its_reply"
    ),
    "ran-recovery-give-up": "test_a_turn_that_ran_ends_in_one_of_the_four_words",
    "finally-failed": (
        "test_a_turn_whose_finally_an_exception_cuts_short_sends_failed_with_its_reply"
    ),
    "send-admission-ended": (
        "test_stop_during_admission_wait.py::test_a_press_during_the_wait_ends_the_turn_unstarted"
    ),
    # These end before ``_run_chat``'s crew-log turn opens, so the rule test below
    # covers them: no code path but the closer writes a result.
    "dispatch-gate-stopped": "test_only_a_started_turn_records_a_result",
    "agent-started-nothing-pending": "test_only_a_started_turn_records_a_result",
    "blocked-slash-in-admission": "test_only_a_started_turn_records_a_result",
    "stopped-in-fair-admission": "test_only_a_started_turn_records_a_result",
    "setup-raised": "test_only_a_started_turn_records_a_result",
    "replay-vetoed": "test_only_a_started_turn_records_a_result",
    "slash-gate-channel-refusal": "test_only_a_started_turn_records_a_result",
    "background-permit-abandoned": "test_only_a_started_turn_records_a_result",
    "task-cancelled-before-first-step": "test_only_a_started_turn_records_a_result",
}


def test_a_started_turn_sends_one_frame_and_any_other_none():
    for row, (started, frames) in TURN_EXITS.items():
        if not started:
            assert frames == (), row
        elif row == "two-turns-queued":
            assert len(frames) == 2, row
        elif row != "shutdown-cut-off":
            assert len(frames) == 1, row


def test_every_turn_exit_is_driven_or_covered_elsewhere():
    from pathlib import Path

    assert set(_DRIVERS) | set(_COVERED_ELSEWHERE) == set(TURN_EXITS)
    here = Path(__file__).read_text(encoding="utf-8")
    for covered_by in _COVERED_ELSEWHERE.values():
        name = covered_by.split("::")[-1]
        source = (
            (Path(__file__).parent / covered_by.split("::")[0]).read_text(encoding="utf-8")
            if "::" in covered_by
            else here
        )
        assert f"def {name}(" in source, covered_by


def test_only_a_started_turn_records_a_result():
    """The code half of the rule: a result is written in one place, the crew-log
    closer, which writes none for a turn whose crew-log turn never opened; and the
    frame is sent from one place, the turn's tail."""
    import ast
    from pathlib import Path

    import kiro_crew

    writers: list[str] = []
    senders: list[str] = []
    root = Path(kiro_crew.__file__).parent
    for path in root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if "turn_exit" not in source and "announce_turn_end" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            targets = (
                node.targets
                if isinstance(node, ast.Assign)
                else [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else []
            )
            for target in targets:
                owner = target.value if isinstance(target, ast.Attribute) else None
                named_exit = (isinstance(owner, ast.Name) and owner.id == "turn_exit") or (
                    isinstance(owner, ast.Attribute) and owner.attr == "turn_exit"
                )
                if isinstance(target, ast.Attribute) and target.attr == "ended" and named_exit:
                    writers.append(path.relative_to(root).as_posix())
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "announce_turn_end"
            ):
                senders.append(path.relative_to(root).as_posix())
    assert sorted(set(writers)) == ["dashboard/turn_end_event.py"]
    assert senders == ["dashboard/chat_turn/queue_cycle.py"]
    turn = _Turn(terminal=None, opened=False, stop_reason=STOP_REASON_CANCELLED)
    tee.note_turn_closed(turn)  # type: ignore[arg-type]
    assert turn.turn_exit.ended is None


def _results(record) -> list[str]:
    out = [frame["result"] for frame in _frames(record)]
    while record.then is not None:
        record = record.then
        out += [frame["result"] for frame in _frames(record)]
    return out


def _stream(*events):
    return lambda _mp: run_turn(TurnScript(events=list(events)))


def _admission(path: str, reason: str):
    async def drive(monkeypatch):
        from kiro_crew.shared_crew import access_set, turn_gate
        from kiro_crew.shared_crew.admission import ReasonCode
        from kiro_crew.shared_crew.admission_gate import Admission, AdmissionEnded

        code = ReasonCode(reason)
        work = SimpleNamespace(
            work_id="unstarted", state=SimpleNamespace(value="ended"), reason=code
        )

        async def end_before_running(_work_id, coro, **_kwargs):
            coro.close()
            raise AdmissionEnded(work)

        service = SimpleNamespace(run=end_before_running)

        async def admit(**_kwargs):
            if path == "removed":
                return None
            if path == "rejected":
                return Admission(service, "rejected", reason=code)
            return Admission(service, "queued", work=work)

        monkeypatch.setattr(turn_gate, "admit_turn", admit)
        monkeypatch.setattr(access_set, "principal_removed", lambda _budget: path == "removed")
        return await run_turn(TurnScript(events=[]))

    return drive


async def _admission_refused(monkeypatch):
    from kiro_crew.dashboard import crew_api_grant_engine

    async def refuse(*_args, **_kwargs) -> bool:
        return True

    monkeypatch.setattr(crew_api_grant_engine, "refuse_turn", refuse)
    return await run_turn(TurnScript(events=[]))


async def _gate_refused(monkeypatch):
    from kiro_crew import crew_pause

    monkeypatch.setattr(crew_pause, "holds_slot", lambda _slot: True)
    monkeypatch.setattr(crew_pause, "owe_turn", lambda _key, **_: True)
    return await run_turn(TurnScript(events=[]))


async def _read_only(_mp):
    def remote(ctx: TurnContext) -> None:
        ctx.slot.executor = "remote"

    return await run_turn(TurnScript(events=[], setup=remote))


_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
_TEXT = AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY)

_DRIVERS = {
    "ran-completed": _stream(_TEXT, _DONE),
    "ran-stopped": _stream(_TEXT, AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)),
    "ran-task-cancelled": _stream(_TEXT, Raise(asyncio.CancelledError())),
    "ran-failed": _stream(_TEXT, Raise(RuntimeError("stream broke"))),
    "ran-cut-at-limit": _stream(
        _TEXT, AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_MAX_TOKENS)
    ),
    "two-turns-queued": lambda _mp: run_turn(
        TurnScript(events=[_TEXT, _DONE], then=TurnScript(events=[_TEXT, _DONE]))
    ),
    "landed-during-shutdown": _stream(_TEXT, Do(_draining), _DONE),
    "shutdown-cut-off": _stream(_TEXT, Do(_draining), Raise(asyncio.CancelledError())),
    "stopped-while-acquiring": lambda _mp: run_turn(
        TurnScript(events=[], allocation_error=asyncio.CancelledError())
    ),
    "admission-refused": _admission_refused,
    "dispatch-gate-refused": _gate_refused,
    "fair-admission-refused": _admission("rejected", "crew_queue_full"),
    "fair-admission-access-removed": _admission("removed", "access_removed"),
    "fair-admission-expired": _admission("ended", "queue_expired"),
    "fair-admission-cancelled": _admission("ended", "cancelled_by_user"),
    "read-only-chat": _read_only,
    "local-command": lambda _mp: run_turn(TurnScript(message="/help")),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("row", sorted(_DRIVERS))
async def test_every_turn_exit_sends_one_frame_or_none(monkeypatch, row):
    record = await _DRIVERS[row](monkeypatch)
    assert _results(record) == list(TURN_EXITS[row][1])
    if not TURN_EXITS[row][0]:
        # It did not start, so no crew-log turn opened.
        assert record.crew("on_turn_started") == []


def test_a_started_turn_whose_closer_was_cut_short_still_sends_one_frame():
    # A second cancel can cut _run_chat's finally short before _turn_close_crew_log.
    state, turn_exit = _State(), _TurnExit()
    turn_exit.reached_provider = True
    tee.announce_turn_end(state, _Slot(), turn_exit)  # type: ignore[arg-type]
    tee.announce_turn_end(state, _Slot(), turn_exit)  # type: ignore[arg-type]
    assert state.sent == [
        ("chat.turn.completed", {"slot": "chat-7", "turn": 4, "result": "cancelled"})
    ]


@pytest.mark.asyncio
async def test_a_turn_whose_finally_a_second_cancel_cuts_short_sends_cancelled_with_its_reply(
    monkeypatch,
):
    from kiro_crew.dashboard import chat_runner

    async def second_cancel(_turn) -> None:
        # The await in _run_chat's finally before _turn_close_crew_log.
        raise asyncio.CancelledError()

    monkeypatch.setattr(chat_runner, "_turn_record_outcome", second_cancel)
    record, seen = await _turn(
        [AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY), Raise(asyncio.CancelledError())]
    )
    assert [frame["result"] for frame in _frames(record)] == ["cancelled"]
    # _on_cancelled stored the partial reply before the finally started.
    assert any(_REPLY in text for text in seen[0]["texts"])


@pytest.mark.asyncio
async def test_a_turn_whose_finally_an_exception_cuts_short_sends_failed_with_its_reply(
    monkeypatch,
):
    from kiro_crew.dashboard import chat_runner

    async def fail_outcome(_turn) -> None:
        raise RuntimeError("outcome recording failed")

    monkeypatch.setattr(chat_runner, "_turn_record_outcome", fail_outcome)
    record, seen = await _turn(
        [AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY), Raise(asyncio.CancelledError())]
    )
    assert record.crew("on_turn_started")
    assert [frame["result"] for frame in _frames(record)] == ["failed"]
    assert any(_REPLY in text for text in seen[0]["texts"])
