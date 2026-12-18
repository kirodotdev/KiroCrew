"""The ride-along, and the thing it must not touch: the permission decision.

Two halves.

The FIRST half drives the real ``_run_chat`` with a scripted ``tool_call`` frame
and checks that a ``tool.risk`` record reaches the tool card through BOTH doors a
client reads -- the live ``chat_message_update`` patch of the row, and the
transcript line the history writer persists -- and that it lands on the TOOL row
rather than on the assistant reply. The absence case is the one that has to hold
on every ordinary turn: with the seam off, a tool row must be exactly what it is
today. ``TestTheCallDoesNotWaitForTheAnswer`` pins that the turn reads the
call's next event while the answer is still pending.

The SECOND half is the mutation check the feature's whole claim rests on:
permission behaviour is BYTE-IDENTICAL with the point answering and with it
silent. It runs one turn that raises a permission request in a trusting session
twice -- once with the point returning a ``risky`` record, once returning
``None`` -- and holds the approval calls and the SEL audit rows equal. That is a
property rather than a promise, and it is why the hook sits in the ``tool_call``
branch, which contains no approval code at all.
"""

from __future__ import annotations

import asyncio
import gc
import json
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_ready_kiro_prerequisite

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_persistence import _build_message_entry_uncached
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.decisions import pool as decisions_pool
from kiro_crew.decisions.points import tool_risk as tr
from kiro_crew.history import ConversationLog
from kiro_crew.providers.base import LLMEvent

RECORD = {
    "ts": "2026-09-20T07:00:00+00:00",
    "point": "tool.risk",
    "session": "0123456789ab",
    "latency_ms": 420,
    "scrubbed": False,
    "answers": None,
    "error": None,
    "turn_id": "tr-7",
    "tool": "bash",
    "tier": "risky",
    "p": 0.88,
    "policy": "trust",
    "flagged": True,
}


def _state(tmp_path) -> DashboardState:
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_slack_link = MagicMock(return_value=(None, None))
    sessions.get_mirror_link = MagicMock(return_value=None)
    sessions.get_provider = MagicMock(return_value=None)
    sessions.resumable_sid = MagicMock(return_value=None)
    sessions.check_context_usage = MagicMock()
    sessions.reset = AsyncMock()
    sessions.remove = AsyncMock()
    sessions.record_failure = AsyncMock()
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.push_refresh = MagicMock()
    state.refresh_slot_source_status = MagicMock()
    state.broadcast_context_usage = MagicMock()
    return state


def _slot(key: str = "chat-risk-1", *, trusted: bool = True) -> _ChatSlot:
    slot = _ChatSlot(key)
    slot._titled = True
    # The interactive "trust this session" grant -- the mode this point annotates.
    slot._trust = trusted
    return slot


def _runner(tmp_path):
    """``(state, client)`` wired for a scripted ``_run_chat`` turn."""
    state = _state(tmp_path)
    client = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=0.0)
    client.context_window_tokens = MagicMock(return_value=0)
    client.context_used_tokens = MagicMock(return_value=0)
    client.last_prompt_stats = None
    client._client = client
    client.exit_code = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state._hook_store = MagicMock(fire=AsyncMock(return_value=[]))
    return state, client


@contextmanager
def _quiet_sel():
    with patch.object(chat_runner, "sel") as mock_sel:
        mock_sel.return_value = MagicMock()
        yield mock_sel


async def _settle(slot) -> None:
    task = slot.task
    if task is None or not hasattr(task, "cancel"):
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # pragma: no cover - draining, never the assertion
        pass


def _tool_call(
    tool_call_id: str = "tc-1",
    title: str = "bash",
    *,
    arguments: str = '{"command": "rm -rf /data"}',
    tool_kind: str = "execute",
    diff_path: str = "",
) -> LLMEvent:
    return LLMEvent(
        kind=EVENT_TOOL_CALL,
        title=title,
        tool_name=title,
        tool_call_id=tool_call_id,
        tool_kind=tool_kind,
        tool_input=arguments,
        is_shell=True,
        diff_path=diff_path,
    )


def _scripts(client, events) -> None:
    """Script ``client.stream`` so one turn yields *events* then completes."""

    async def _once():
        for event in events:
            yield event
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    client.stream = MagicMock(side_effect=lambda *_a, **_k: _once())


@contextmanager
def _answering(record: dict | None):
    """Patch the POINT, so the wiring under test is the call site, not the oracle."""
    calls: list[dict] = []

    async def _risk_record(**kwargs):
        calls.append(kwargs)
        return record

    with patch.object(tr, "risk_record", _risk_record):
        yield calls


def _tool_rows(slot: _ChatSlot) -> list[dict]:
    return [m for m in slot.messages if m.get("role") == "tool"]


def _record_of(msg: dict) -> object:
    return (msg.get("meta") or {}).get("decisions_tool_risk")


# ── the ride-along ────────────────────────────────────────────────────────────


class TestTheRecordRidesTheToolCard:
    @pytest.mark.asyncio
    async def test_it_lands_on_the_tool_row(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()
        _scripts(client, [_tool_call()])

        with _quiet_sel(), _answering(RECORD) as calls:
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        rows = _tool_rows(slot)
        assert rows, f"expected a tool row, got {slot.messages}"
        assert _record_of(rows[0]) == RECORD
        assert len(calls) == 1, "one oracle call per tool call"

    @pytest.mark.asyncio
    async def test_the_tool_rows_own_meta_survives_beside_it(self, tmp_path):
        """``_tool_meta``'s fields are what the inline detail panel reads."""
        state, client = _runner(tmp_path)
        slot = _slot()
        _scripts(client, [_tool_call()])

        with _quiet_sel(), _answering(RECORD):
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        meta = _tool_rows(slot)[0]["meta"]
        assert meta["decisions_tool_risk"] == RECORD
        assert meta["tool_call_id"]
        assert meta["kind"] == "execute"
        assert meta["input"]

    @pytest.mark.asyncio
    async def test_it_survives_into_the_persisted_transcript_line(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()
        _scripts(client, [_tool_call()])

        with _quiet_sel(), _answering(RECORD):
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        entry = _build_message_entry_uncached(_tool_rows(slot)[0])
        assert entry is not None
        assert entry["meta"]["decisions_tool_risk"] == RECORD
        # Serializable as written: the transcript is JSONL, so a value the writer
        # cannot dump would cost the whole row, not just this field.
        assert json.loads(json.dumps(entry))["meta"]["decisions_tool_risk"] == RECORD

    @pytest.mark.asyncio
    async def test_the_live_tab_gets_it_as_a_patch_of_the_rows_own_mid_and_ts(self, tmp_path):
        """The row is broadcast before the answer exists; the badge follows as a row patch."""
        state, client = _runner(tmp_path)
        slot = _slot()
        broadcast: list[dict] = []
        slot._on_message = lambda _key, msg: broadcast.append(json.loads(json.dumps(msg)))
        _scripts(client, [_tool_call()])

        with _quiet_sel(), _answering(RECORD):
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        tools = [m for m in broadcast if m.get("role") == "tool"]
        assert len(tools) == 1
        assert "decisions_tool_risk" not in tools[0]["meta"]
        patches = [
            c.args[1]
            for c in state.broadcast_ws.call_args_list
            if c.args[0] == "chat_message_update"
            and "decisions_tool_risk" in (c.args[1].get("meta") or {})
        ]
        assert patches == [
            {
                "slot": slot.key,
                "ts": tools[0]["ts"],
                "mid": tools[0]["meta"]["mid"],
                "meta": {"decisions_tool_risk": RECORD},
            }
        ]

    @pytest.mark.asyncio
    async def test_the_assistant_reply_does_not_wear_it(self, tmp_path):
        """The annotation is about ONE call, so it belongs on that call's card."""
        state, client = _runner(tmp_path)
        slot = _slot()
        _scripts(
            client,
            [_tool_call(), LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")],
        )

        with _quiet_sel(), _answering(RECORD):
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        assistants = [m for m in slot.messages if m.get("role") == "assistant"]
        assert assistants, f"expected a reply, got {slot.messages}"
        for row in assistants:
            assert _record_of(row) is None

    @pytest.mark.asyncio
    async def test_each_tool_call_carries_its_own_record(self, tmp_path):
        """Several calls in one turn, so the per-card claim is not a one-card claim."""
        state, client = _runner(tmp_path)
        slot = _slot()
        _scripts(client, [_tool_call("tc-1"), _tool_call("tc-2", "fsWrite")])

        with _quiet_sel(), _answering(RECORD) as calls:
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        rows = _tool_rows(slot)
        assert len(rows) == 2
        assert all(_record_of(row) == RECORD for row in rows)
        # The caller's own counter drives the point's per-turn cap.
        assert [c["calls_this_turn"] for c in calls] == [1, 2]


class TestNothingAnswered:
    @pytest.mark.asyncio
    async def test_the_tool_row_carries_no_record_key_at_all(self, tmp_path):
        """Absent, not null: a consumer must not have to special-case an empty value."""
        state, client = _runner(tmp_path)
        slot = _slot()
        _scripts(client, [_tool_call()])

        with _quiet_sel(), _answering(None):
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        assert "decisions_tool_risk" not in (_tool_rows(slot)[0].get("meta") or {})

    @pytest.mark.asyncio
    async def test_the_persisted_line_is_unchanged_by_the_seam(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()
        _scripts(client, [_tool_call()])

        with _quiet_sel(), _answering(None):
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        entry = _build_message_entry_uncached(_tool_rows(slot)[0])
        assert entry is not None
        assert "decisions_tool_risk" not in (entry.get("meta") or {})

    @pytest.mark.asyncio
    async def test_a_session_that_prompts_is_never_asked(self, tmp_path):
        """No trust, no annotation -- and no oracle call, so it costs that session nothing."""
        state, client = _runner(tmp_path)
        slot = _slot(trusted=False)
        state.is_yolo_active = MagicMock(return_value=False)
        _scripts(client, [_tool_call()])

        with _quiet_sel(), _answering(RECORD) as calls:
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        assert calls == []
        assert "decisions_tool_risk" not in (_tool_rows(slot)[0].get("meta") or {})

    @pytest.mark.asyncio
    async def test_a_raising_point_cannot_cost_the_tool_row(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()

        async def _boom(**_kwargs):
            raise RuntimeError("point exploded")

        _scripts(client, [_tool_call()])
        with _quiet_sel(), patch.object(tr, "risk_record", _boom):
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        rows = _tool_rows(slot)
        assert rows, "the card is appended even when the annotation fails"
        assert "decisions_tool_risk" not in (rows[0].get("meta") or {})


class TestTheModeItAnnotates:
    def test_it_reads_the_same_two_helpers_the_permission_branch_decides_by(self):
        state = MagicMock()
        state.is_yolo_active = MagicMock(return_value=False)
        slot = _slot(trusted=False)

        assert chat_runner._session_auto_approves(state, slot) is False

        slot._trust = True
        assert chat_runner._session_auto_approves(state, slot) is True

        slot._trust = False
        state.is_yolo_active = MagicMock(return_value=True)
        assert chat_runner._session_auto_approves(state, slot) is True

    @pytest.mark.asyncio
    async def test_the_policy_it_reports_is_the_grant_that_answers_the_call(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()
        state.is_yolo_active = MagicMock(return_value=False)
        _scripts(client, [_tool_call()])

        with _quiet_sel(), _answering(RECORD) as calls:
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        assert calls[0]["policy"] == chat_runner._auto_approve_reason(slot, False)
        assert calls[0]["tool"] == "bash"
        assert calls[0]["arguments"] == '{"command": "rm -rf /data"}'
        assert calls[0]["message"] == "clean up /data"
        # The harness's ACP kind rides along; it decides the file-write rule.
        assert calls[0]["tool_kind"] == "execute"

    @pytest.mark.asyncio
    async def test_the_cached_diff_path_rides_along_too(self, tmp_path):
        """``diff_path`` is the OR half of the file-write predicate: an edit whose
        ACP ``kind`` arrives empty or ``read`` still routes on this alone, so a
        wiring test that only checks ``tool_kind`` would pass even if this field
        were silently dropped between the event and the call site."""
        state, client = _runner(tmp_path)
        slot = _slot()
        state.is_yolo_active = MagicMock(return_value=False)
        _scripts(client, [_tool_call(tool_kind="read", diff_path="README.md")])

        with _quiet_sel(), _answering(RECORD) as calls:
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        assert calls[0]["tool_kind"] == "read"
        assert calls[0]["diff_path"] == "README.md"


# ── the call does not wait for the answer ─────────────────────────────────────

#: Upper bound on every wait below. A healthy run never comes near it; it only
#: turns a hang into a red test.
_BOUND = 30.0


def _permission_request(tool_call_id: str = "tc-1") -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=f"rq-{tool_call_id}",
        title="bash",
        tool_name="bash",
        tool_call_id=tool_call_id,
        tool_kind="execute",
        tool_input='{"command": "rm -rf /data"}',
        is_shell=True,
        options=[{"id": "approve"}, {"id": "reject"}],
    )


class _HeldPoint:
    """A ``risk_record`` stand-in that answers only when the test releases it."""

    def __init__(self, record: dict | None) -> None:
        self.record = record
        self.entered: list[asyncio.Event] = []
        self.release: list[asyncio.Event] = []
        self.answered: list[int] = []
        self.cancelled = asyncio.Event()
        self.calls: list[int] = []

    def gate(self, n: int) -> tuple[asyncio.Event, asyncio.Event]:
        while len(self.entered) < n:
            self.entered.append(asyncio.Event())
            self.release.append(asyncio.Event())
        return self.entered[n - 1], self.release[n - 1]

    async def __call__(self, **kwargs):
        n = kwargs["calls_this_turn"]
        self.calls.append(n)
        entered, release = self.gate(n)
        entered.set()
        try:
            await asyncio.wait_for(release.wait(), _BOUND)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        self.answered.append(n)
        return self.record


def _scripted(client, steps) -> None:
    """Script one turn whose events and checks run in *steps*, in order.

    A step is an ``LLMEvent`` to yield or an ``async`` callable to await. The
    runner pulls the next step only after it has handled the previous event, so a
    callable sees what the runner did with every event before it.
    """

    async def _once():
        for step in steps:
            if isinstance(step, LLMEvent):
                yield step
            else:
                await step()
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    client.stream = MagicMock(side_effect=lambda *_a, **_k: _once())


class TestTheCallDoesNotWaitForTheAnswer:
    @pytest.mark.asyncio
    async def test_the_permission_request_is_answered_while_the_decision_is_pending(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()
        state.is_yolo_active = MagicMock(return_value=False)
        point = _HeldPoint(RECORD)
        entered, release = point.gate(1)
        seen: dict[str, object] = {}

        async def _while_pending():
            await asyncio.wait_for(entered.wait(), _BOUND)
            seen["approved"] = [c.args[0] for c in client.approve_tool.call_args_list]
            seen["answered"] = list(point.answered)
            release.set()

        _scripted(client, [_tool_call(), _permission_request(), _while_pending])
        with _quiet_sel(), patch.object(tr, "risk_record", point):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert seen == {"approved": ["rq-tc-1"], "answered": []}
        assert _record_of(_tool_rows(slot)[0]) == RECORD

    @pytest.mark.asyncio
    async def test_the_late_badge_lands_on_its_own_row_live_and_saved(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        entered, release = point.gate(1)
        seen: dict[str, object] = {}

        async def _before_the_answer():
            await asyncio.wait_for(entered.wait(), _BOUND)
            seen["meta"] = dict(_tool_rows(slot)[0]["meta"])
            release.set()

        _scripted(
            client,
            [_tool_call("tc-1"), _before_the_answer, LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")],
        )
        with _quiet_sel(), patch.object(tr, "risk_record", point):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert "decisions_tool_risk" not in seen["meta"], "the row exists before its badge"
        row = _tool_rows(slot)[0]
        assert _record_of(row) == RECORD
        assert row["meta"]["tool_call_id"] == "tc-1"
        entry = _build_message_entry_uncached(row)
        assert entry is not None and entry["meta"]["decisions_tool_risk"] == RECORD
        patch_frames = [
            c.args[1]
            for c in state.broadcast_ws.call_args_list
            if c.args[0] == "chat_message_update"
            and "decisions_tool_risk" in (c.args[1].get("meta") or {})
        ]
        assert [p["mid"] for p in patch_frames] == [row["meta"]["mid"]]

    @pytest.mark.asyncio
    async def test_the_turn_end_waits_for_a_pending_badge_before_saving(self, tmp_path):
        """The turn's last call is still being decided when the stream ends."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        entered, release = point.gate(1)
        real_settle = chat_runner._settle_tool_risk_badges
        at_settle: dict[str, object] = {}

        async def _settle_badges(turn, *rest):
            await asyncio.wait_for(entered.wait(), _BOUND)
            at_settle["answered"] = list(point.answered)
            release.set()
            await real_settle(turn, *rest)

        _scripts(client, [_tool_call()])
        with (
            _quiet_sel(),
            patch.object(tr, "risk_record", point),
            patch.object(chat_runner, "_settle_tool_risk_badges", _settle_badges),
        ):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert at_settle == {"answered": []}, "still pending when the stream ended"
        assert _record_of(_tool_rows(slot)[0]) == RECORD

    @pytest.mark.asyncio
    async def test_a_turn_that_fails_cancels_its_pending_badge_cleanly(self, tmp_path, caplog):
        """Every exit of the turn cancels its decisions, as it cancelled the inline await."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        entered, _release = point.gate(1)

        async def _then_fail():
            await asyncio.wait_for(entered.wait(), _BOUND)
            raise RuntimeError("stream broke")

        _scripted(client, [_tool_call("tc-1"), _tool_call("tc-2"), _then_fail])
        with caplog.at_level("ERROR", logger="asyncio"):
            with _quiet_sel(), patch.object(tr, "risk_record", point):
                await asyncio.wait_for(
                    chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2
                )
            await asyncio.wait_for(point.cancelled.wait(), _BOUND)
            await _settle(slot)
            gc.collect()

        assert point.calls == [1] and point.answered == []
        assert not any("decisions_tool_risk" in (r.get("meta") or {}) for r in _tool_rows(slot))
        assert not [r for r in caplog.records if "Task was destroyed" in r.getMessage()]

    @pytest.mark.asyncio
    async def test_a_turns_decisions_run_one_at_a_time_in_call_order(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        first_in, first_out = point.gate(1)
        second_in, second_out = point.gate(2)
        seen: dict[str, object] = {}

        async def _order():
            await asyncio.wait_for(first_in.wait(), _BOUND)
            seen["second_started_early"] = second_in.is_set()
            first_out.set()
            await asyncio.wait_for(second_in.wait(), _BOUND)
            second_out.set()

        _scripted(client, [_tool_call("tc-1"), _tool_call("tc-2"), _order])
        with _quiet_sel(), patch.object(tr, "risk_record", point):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert seen == {"second_started_early": False}
        assert point.calls == [1, 2]
        rows = _tool_rows(slot)
        assert [r["meta"]["tool_call_id"] for r in rows] == ["tc-1", "tc-2"]
        assert all(_record_of(r) == RECORD for r in rows)

    @pytest.mark.asyncio
    async def test_no_task_starts_past_the_call_that_crosses_the_cap(self, tmp_path):
        state, client = _runner(tmp_path)
        slot = _slot()
        total = tr.MAX_CALLS_PER_TURN + 3
        _scripts(client, [_tool_call(f"tc-{n}") for n in range(1, total + 1)])

        with _quiet_sel(), _answering(None) as calls:
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        # The cap-crossing call does not queue behind the others, so only the set is fixed.
        assert sorted(c["calls_this_turn"] for c in calls) == list(
            range(1, tr.MAX_CALLS_PER_TURN + 2)
        )

    def test_a_row_that_left_the_window_takes_no_badge(self):
        state = MagicMock()
        slot = _slot()
        gone = {"role": "tool", "content": "Tool: bash", "ts": "t1", "meta": {"mid": "m1"}}
        slot.messages = [{"role": "tool", "content": "Tool: bash", "ts": "t1", "meta": {}}]

        assert (
            chat_runner._stamp_tool_risk_row(state, slot, gone, {"decisions_tool_risk": RECORD})
            is False
        )
        assert "decisions_tool_risk" not in gone["meta"]
        state.broadcast_ws.assert_not_called()


# ── the mutation check: permission behaviour is byte-identical ────────────────


def _approval_trace(client, mock_sel) -> dict:
    """Everything the permission path did, as data two runs can be held equal on."""
    audits = [
        {k: v for k, v in call.kwargs.items() if k in {"outcome", "tool_name", "metadata"}}
        for call in mock_sel.return_value.log_tool_invocation.call_args_list
    ]
    return {
        "approved": [c.args[0] for c in client.approve_tool.call_args_list],
        "rejected": [c.args[0] for c in client.reject_tool.call_args_list],
        "audits": audits,
    }


async def _trusted_turn_with_a_permission_request(tmp_path, record: dict | None) -> dict:
    state, client = _runner(tmp_path)
    slot = _slot()
    state._slots[slot.key] = slot  # the live tab, as a running turn has
    state.is_yolo_active = MagicMock(return_value=False)
    _scripts(
        client,
        [
            _tool_call(),
            LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                request_id="rq1",
                title="bash",
                tool_name="bash",
                tool_call_id="tc-1",
                tool_kind="execute",
                tool_input='{"command": "rm -rf /data"}',
                is_shell=True,
                options=[{"id": "approve"}, {"id": "reject"}],
            ),
        ],
    )

    with _quiet_sel() as mock_sel, _answering(record):
        await chat_runner._run_chat(state, slot, "clean up /data")
    await _settle(slot)
    return _approval_trace(client, mock_sel)


class TestPermissionBehaviourIsUnchanged:
    """The feature's whole claim, as a mutation over the point's own answer.

    If a badge could ever change what the policy did, these two traces would
    differ. They are collected from the same scripted turn, so a difference is the
    annotation and nothing else.
    """

    @pytest.mark.asyncio
    async def test_a_risky_verdict_changes_nothing_about_the_approval(self, tmp_path):
        flagged = await _trusted_turn_with_a_permission_request(tmp_path / "on", RECORD)
        silent = await _trusted_turn_with_a_permission_request(tmp_path / "off", None)

        assert flagged["approved"] == silent["approved"]
        assert flagged["rejected"] == silent["rejected"]
        assert flagged["audits"] == silent["audits"]

    @pytest.mark.asyncio
    async def test_the_request_was_actually_answered_in_both_runs(self, tmp_path):
        """Otherwise the equality above would hold by measuring nothing."""
        flagged = await _trusted_turn_with_a_permission_request(tmp_path / "on", RECORD)

        assert flagged["approved"] == ["rq1"]
        assert flagged["rejected"] == []
        assert any(a["outcome"] == "auto_approved" for a in flagged["audits"])

    @pytest.mark.asyncio
    async def test_a_badged_call_can_still_be_refused(self, tmp_path):
        """The badge is not a verdict on whether the call RAN, and the docs say so.

        A `PreToolUse` hook blocking the call is the cheapest way to reach that
        state: the card is appended with its note in the `tool_call` branch, and the
        refusal happens afterwards in the permission branch. Pinned because the
        first version of this feature's own prose claimed "a flagged call still
        runs", which is exactly the sentence a reader would act on.
        """
        state, client = _runner(tmp_path)
        slot = _slot()
        state.is_yolo_active = MagicMock(return_value=False)
        # A blocking PreToolUse hook, in the shape `_pre_tool_hooks_should_block`
        # reads: the host refuses the call the seam has already annotated.
        state._hook_store = MagicMock(
            fire=AsyncMock(return_value=[{"decision": "block", "reason": "denied by policy"}])
        )
        _scripts(
            client,
            [
                _tool_call(),
                LLMEvent(
                    kind=EVENT_PERMISSION_REQUEST,
                    request_id="rq1",
                    title="bash",
                    tool_name="bash",
                    tool_call_id="tc-1",
                    tool_kind="execute",
                    tool_input='{"command": "rm -rf /data"}',
                    is_shell=True,
                    options=[{"id": "approve"}, {"id": "reject"}],
                ),
            ],
        )

        with _quiet_sel(), _answering(RECORD):
            await chat_runner._run_chat(state, slot, "clean up /data")
        await _settle(slot)

        rows = _tool_rows(slot)
        assert rows, f"expected a tool card, got {slot.messages}"
        assert _record_of(rows[0]) == RECORD, "the card still carries its note"
        assert client.reject_tool.call_args_list, "and the call was refused anyway"
        assert client.approve_tool.call_args_list == [], "never approved"


class TestQueuedBadgesKeepTheirCallsFacts:
    @pytest.mark.asyncio
    async def test_the_cap_crossing_call_does_not_queue_behind_pending_decisions(self, tmp_path):
        """The cap is recorded while every earlier decision is still held."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        cap = tr.MAX_CALLS_PER_TURN
        first_in, _first_out = point.gate(1)
        crossing_in, crossing_out = point.gate(cap + 1)
        seen: dict[str, object] = {}

        async def _while_first_is_held():
            await asyncio.wait_for(first_in.wait(), _BOUND)
            await asyncio.wait_for(crossing_in.wait(), _BOUND)
            seen["answered"] = list(point.answered)
            crossing_out.set()
            for n in range(1, cap + 1):
                point.gate(n)[1].set()

        steps = [_tool_call(f"tc-{n}") for n in range(1, cap + 2)] + [_while_first_is_held]
        _scripted(client, steps)
        with _quiet_sel(), patch.object(tr, "risk_record", point):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert seen == {
            "answered": []
        }, "the crossing call reached the point before call 1 answered"
        assert cap + 1 in point.answered

    @pytest.mark.asyncio
    async def test_a_queued_call_records_the_approval_it_ran_under(self, tmp_path):
        """YOLO turned on after the call was approved does not rewrite its policy."""
        state, client = _runner(tmp_path)
        slot = _slot()
        state.is_yolo_active = MagicMock(return_value=False)
        point = _HeldPoint(RECORD)
        first_in, first_out = point.gate(1)
        second_in, second_out = point.gate(2)
        policies: dict[int, object] = {}
        real_call = point.__call__

        async def _recording(**kwargs):
            policies[kwargs["calls_this_turn"]] = kwargs["policy"]
            return await real_call(**kwargs)

        async def _switch_then_release():
            await asyncio.wait_for(first_in.wait(), _BOUND)
            state.is_yolo_active = MagicMock(return_value=True)
            state.yolo_reaches = MagicMock(return_value=True)
            first_out.set()
            await asyncio.wait_for(second_in.wait(), _BOUND)
            second_out.set()

        _scripted(client, [_tool_call("tc-1"), _tool_call("tc-2"), _switch_then_release])
        with _quiet_sel(), patch.object(tr, "risk_record", _recording):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert policies[2] == policies[1]
        assert policies[2] != "yolo"

    @pytest.mark.asyncio
    async def test_a_normal_finish_waits_for_every_queued_call(self, tmp_path):
        """The stream ends with call 2 still queued; the turn waits and both land."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        first_in, first_out = point.gate(1)
        second_in, second_out = point.gate(2)
        real_settle = chat_runner._settle_tool_risk_badges

        async def _release_in_order(turn, *rest):
            await asyncio.wait_for(first_in.wait(), _BOUND)
            first_out.set()
            await asyncio.wait_for(second_in.wait(), _BOUND)
            second_out.set()
            await real_settle(turn, *rest)

        _scripts(client, [_tool_call("tc-1"), _tool_call("tc-2")])
        with (
            _quiet_sel(),
            patch.object(tr, "risk_record", point),
            patch.object(chat_runner, "_settle_tool_risk_badges", _release_in_order),
        ):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert point.calls == [1, 2] and point.answered == [1, 2]
        assert all(_record_of(r) == RECORD for r in _tool_rows(slot))


class TestAnInterruptedTurnAsksNothingMore:
    @pytest.mark.asyncio
    async def test_a_stopped_turn_cancels_queued_calls_without_waiting(self, tmp_path):
        """A Stop acknowledged as cancelled: the queued call is never asked."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        first_in, first_out = point.gate(1)

        async def _then_stop():
            await asyncio.wait_for(first_in.wait(), _BOUND)

        steps = [_tool_call("tc-1"), _tool_call("tc-2"), _then_stop]

        async def _once():
            for step in steps:
                if isinstance(step, LLMEvent):
                    yield step
                else:
                    await step()
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")

        client.stream = MagicMock(side_effect=lambda *_a, **_k: _once())
        with _quiet_sel(), patch.object(tr, "risk_record", point):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
            first_out.set()
            await _settle(slot)

        assert point.calls == [1]

    @pytest.mark.asyncio
    async def test_an_aborted_terminal_cancels_queued_calls_before_its_handling(self, tmp_path):
        """The terminal's handling suspends; no queued call is asked meanwhile."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        first_in, first_out = point.gate(1)
        real_complete = chat_runner._on_complete

        async def _complete_after_release(turn, event):
            first_out.set()
            for _ in range(3):
                await asyncio.sleep(0)  # flake-ok: lets a queued call reach the lock if live
            return await real_complete(turn, event)

        async def _wait_first():
            await asyncio.wait_for(first_in.wait(), _BOUND)

        steps = [_tool_call("tc-1"), _tool_call("tc-2"), _wait_first]

        async def _once():
            for step in steps:
                if isinstance(step, LLMEvent):
                    yield step
                else:
                    await step()
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="stale_recover")

        client.stream = MagicMock(side_effect=lambda *_a, **_k: _once())
        with (
            _quiet_sel(),
            patch.object(tr, "risk_record", point),
            patch.object(chat_runner, "_on_complete", _complete_after_release),
        ):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
            await _settle(slot)

        assert point.calls == [1]

    @pytest.mark.asyncio
    async def test_a_stream_that_ends_without_a_terminal_event_cancels_queued_calls(self, tmp_path):
        """An early break (a vetoed switch, a stream cut short) waits for no badge."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        first_in, _first_out = point.gate(1)

        async def _once():
            yield _tool_call("tc-1")
            yield _tool_call("tc-2")
            await asyncio.wait_for(first_in.wait(), _BOUND)

        client.stream = MagicMock(side_effect=lambda *_a, **_k: _once())
        with _quiet_sel(), patch.object(tr, "risk_record", point):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
            await asyncio.wait_for(point.cancelled.wait(), _BOUND)
            await _settle(slot)

        assert point.calls == [1] and point.answered == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("flag", ["tool_interrupted", "synthetic_completion"])
    async def test_a_tool_interrupted_completion_cancels_queued_calls(self, tmp_path, flag):
        """A completion the transport synthesized (interrupted tools, a stale turn) waits for none."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        first_in, _first_out = point.gate(1)

        async def _once():
            yield _tool_call("tc-1")
            yield _tool_call("tc-2")
            await asyncio.wait_for(first_in.wait(), _BOUND)
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn", **{flag: True})

        client.stream = MagicMock(side_effect=lambda *_a, **_k: _once())
        with _quiet_sel(), patch.object(tr, "risk_record", point):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
            await asyncio.wait_for(point.cancelled.wait(), _BOUND)
            await _settle(slot)

        assert point.calls == [1] and point.answered == []

    @pytest.mark.asyncio
    async def test_a_stop_recorded_before_its_ack_keeps_the_queued_call_unasked(self, tmp_path):
        """Stop is recorded on the slot; call 1 finishes before any terminal arrives."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        first_in, first_out = point.gate(1)
        released = asyncio.Event()

        async def _stop_then_release():
            await asyncio.wait_for(first_in.wait(), _BOUND)
            slot._stopping = True  # the Stop handler's mark, before the provider acks
            first_out.set()
            for _ in range(3):
                await asyncio.sleep(0)  # flake-ok: lets a queued call reach the lock if live
            released.set()

        async def _once():
            yield _tool_call("tc-1")
            yield _tool_call("tc-2")
            await _stop_then_release()
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        client.stream = MagicMock(side_effect=lambda *_a, **_k: _once())
        with _quiet_sel(), patch.object(tr, "risk_record", point):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
            await _settle(slot)

        assert released.is_set()
        assert point.calls == [1]

    @pytest.mark.asyncio
    async def test_a_queued_call_holds_only_the_bounded_arguments(self, tmp_path):
        """A large raw input is clipped before the call waits at the lock."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        first_in, first_out = point.gate(1)
        second_in, second_out = point.gate(2)
        held: dict[int, int] = {}
        real_call = point.__call__

        async def _recording(**kwargs):
            held[kwargs["calls_this_turn"]] = len(kwargs["arguments"])
            return await real_call(**kwargs)

        big = '{"content": "' + "x" * 500_000 + '"}'

        async def _release():
            await asyncio.wait_for(first_in.wait(), _BOUND)
            first_out.set()
            await asyncio.wait_for(second_in.wait(), _BOUND)
            second_out.set()

        def _call(cid):
            event = _tool_call(cid)
            event.tool_input = big
            return event

        _scripted(client, [_call("tc-1"), _call("tc-2"), _release])
        with _quiet_sel(), patch.object(tr, "risk_record", _recording):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert held and all(n <= tr.MAX_ARGUMENT_CHARS for n in held.values())


class TestTheOrderAndTheBudgetHoldOffTheLoop:
    @pytest.mark.asyncio
    async def test_a_slow_scrub_does_not_let_a_later_call_ask_first(self, tmp_path):
        """The order is taken when the call is seen, not when its scrub ends."""
        state, client = _runner(tmp_path)
        slot = _slot()
        second_scrubbed = asyncio.Event()

        async def _off_loop(func, *args):
            text = func(*args)
            if "slow" in text:
                await asyncio.wait_for(second_scrubbed.wait(), _BOUND)
            else:
                second_scrubbed.set()
            return text

        _scripts(
            client,
            [
                _tool_call("tc-1", arguments='{"command": "slow"}'),
                _tool_call("tc-2", arguments='{"command": "fast"}'),
            ],
        )
        with (
            _quiet_sel(),
            _answering(RECORD) as calls,
            patch.object(decisions_pool, "off_loop", _off_loop),
        ):
            await asyncio.wait_for(chat_runner._run_chat(state, slot, "clean up /data"), _BOUND * 2)
        await _settle(slot)

        assert [c["calls_this_turn"] for c in calls] == [1, 2]

    @pytest.mark.asyncio
    async def test_a_scrub_stuck_in_the_pool_cannot_hold_the_turns_end(self, tmp_path):
        """Settling has one deadline, and pool queueing counts against it."""
        state, client = _runner(tmp_path)
        slot = _slot()
        never = asyncio.Event()
        stuck = asyncio.Event()

        queued: list = []

        async def _off_loop(func, *args):
            queued.append((func, args))
            stuck.set()
            # Longer than the turn's own bound below: only cancellation ends it.
            await asyncio.wait_for(never.wait(), _BOUND * 4)
            return func(*args)

        async def _reached():
            await asyncio.wait_for(stuck.wait(), _BOUND)

        _scripted(client, [_tool_call("tc-1"), _reached])
        with (
            _quiet_sel(),
            _answering(RECORD) as calls,
            patch.object(decisions_pool, "off_loop", _off_loop),
            patch.object(tr, "wait_budget", lambda: 0.0),
            patch.object(tr, "LOG_BUDGET_SECS", 0.0),
        ):
            run = asyncio.ensure_future(chat_runner._run_chat(state, slot, "clean up /data"))
            finished, _ = await asyncio.wait({run}, timeout=_BOUND)
            if not finished:
                run.cancel()
                await asyncio.wait({run}, timeout=_BOUND)
        await _settle(slot)

        assert finished, "the turn's end waited on a badge stuck before its ask"

        assert stuck.is_set() and calls == []
        assert not any("decisions_tool_risk" in (r.get("meta") or {}) for r in _tool_rows(slot))
        # The scrub still sitting in the pool's queue cannot reach the raw input.
        [(job, job_args)] = queued
        assert "rm -rf /data" not in repr(job_args)
        assert job(*job_args) == ""

    @pytest.mark.asyncio
    async def test_a_stop_while_badges_settle_drops_them_not_the_reply(self, tmp_path):
        """The model has ended; a Stop during the badge wait must not hold the turn."""
        state, client = _runner(tmp_path)
        slot = _slot()
        point = _HeldPoint(RECORD)
        entered, _release = point.gate(1)
        real_settle = chat_runner._settle_tool_risk_badges

        async def _settle_badges(turn, *rest):
            await asyncio.wait_for(entered.wait(), _BOUND)
            slot._stopping = True  # the Stop handler's mark while the ask is in flight
            await real_settle(turn, *rest)

        _scripts(client, [_tool_call()])
        with (
            _quiet_sel(),
            patch.object(tr, "risk_record", point),
            patch.object(tr, "wait_budget", lambda: _BOUND),
            patch.object(chat_runner, "_settle_tool_risk_badges", _settle_badges),
        ):
            run = asyncio.ensure_future(chat_runner._run_chat(state, slot, "clean up /data"))
            finished, _ = await asyncio.wait({run}, timeout=_BOUND / 2)
            if not finished:
                run.cancel()
                await asyncio.wait({run}, timeout=_BOUND)
        await _settle(slot)

        assert finished, "the settle wait ignored the Stop"
        assert point.cancelled.is_set() and point.answered == []
        assert not any("decisions_tool_risk" in (r.get("meta") or {}) for r in _tool_rows(slot))
