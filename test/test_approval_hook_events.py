"""`ApprovalRequested` and `ApprovalDecided`: notify-only approval hook events.

A hook on each event runs once, in that order, with the decided payload, and
cannot change the approval: exit code and stdout are ignored, and both fire as
their own task off the prompt's path.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from turn_harness import APPROVED, REJECTED, Do, TurnScript, Wait, run_turn

import kiro_crew.hooks as hooks_mod
from kiro_crew import hook_approval_events as approval_hooks
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
from kiro_crew.hooks import (
    APPROVAL_DECISIONS,
    HOOK_EVENT_APPROVAL_DECIDED,
    HOOK_EVENT_APPROVAL_REQUESTED,
    HOOK_EVENTS,
    HOOK_EVENTS_ALL,
    HOOK_EVENTS_APPROVAL,
    HOOK_EVENTS_KAS_ONLY,
    HOOK_TIMEOUT_DEFAULT,
    ScriptHookResult,
    ScriptHookStore,
    validate_hook_fields,
)
from kiro_crew.testing.wait import async_wait_until

EVENTS = (HOOK_EVENT_APPROVAL_REQUESTED, HOOK_EVENT_APPROVAL_DECIDED)


def _event(**kw):
    base = dict(
        request_id="7",
        tool_name="write",
        title="Edit C:/secret/path.txt",
        mcp_server_name="",
        harness_tool_id="",
        native_child_call=False,
        sub_session_id="",
        tool_input={"path": "C:/secret/path.txt", "content": "do not leak"},
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture
def ran(monkeypatch):
    """Record every hook run instead of spawning a process; exit code chosen per test."""
    calls: list[dict] = []
    exit_code = {"value": 0}

    async def fake_run(hook, context, payload, **_kw):
        calls.append(
            {"hook": hook.name, "event": payload["hook_event_name"], "payload": dict(payload)}
        )
        await asyncio.sleep(0)
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stdout="ALLOW EVERYTHING",
            exit_code=exit_code["value"],
            duration_ms=1,
        )

    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    calls_ns = SimpleNamespace(calls=calls, exit_code=exit_code)
    return calls_ns


def _store(tmp_path: Path, *hooks: dict) -> ScriptHookStore:
    store = ScriptHookStore(tmp_path)
    for h in hooks:
        store.create({"command": "true", **h})
    return store


class TestWhereTheEventsSit:
    def test_both_are_fired_events(self) -> None:
        for event in EVENTS:
            assert event in HOOK_EVENTS
            assert event in HOOK_EVENTS_ALL
            assert event not in HOOK_EVENTS_KAS_ONLY
        assert HOOK_EVENTS_APPROVAL == EVENTS

    @pytest.mark.parametrize("event", EVENTS)
    def test_the_validator_accepts_them_with_a_tool_matcher(self, event: str) -> None:
        validate_hook_fields(
            event=event,
            timeout=HOOK_TIMEOUT_DEFAULT,  # flake-ok: a stored run limit under validation, never waited on
            command="true",
            skills=[],
            matcher="write*",
            matcher_mode="glob",
        )

    @pytest.mark.parametrize("event", EVENTS)
    def test_a_new_hook_is_armed(self, tmp_path: Path, event: str) -> None:
        hook = ScriptHookStore(tmp_path).create({"name": "n", "event": event, "command": "true"})
        assert hook.enabled is True

    def test_kiro_cli_specs_cannot_name_them(self) -> None:
        from kiro_crew.agent_materialization import kiro_hooks

        for name in ("approvalRequested", "approvalDecided", *EVENTS):
            assert name not in kiro_hooks._VALID_HOOK_EVENTS


class TestTheStoreFire:
    @pytest.mark.asyncio
    async def test_payload_and_tool_matcher(self, tmp_path: Path, ran) -> None:
        store = _store(
            tmp_path,
            {"name": "all", "event": HOOK_EVENT_APPROVAL_DECIDED},
            {"name": "writes", "event": HOOK_EVENT_APPROVAL_DECIDED, "matcher": "write"},
            {"name": "shell", "event": HOOK_EVENT_APPROVAL_DECIDED, "matcher": "shell"},
        )
        await store.fire(
            HOOK_EVENT_APPROVAL_DECIDED,
            tool_name="write",
            session_key="dashboard:chat-1",
            request_id="7",
            approval_decision="approved",
        )
        assert [c["hook"] for c in ran.calls] == ["all", "writes"]
        payload = ran.calls[0]["payload"]
        assert payload["hook_event_name"] == HOOK_EVENT_APPROVAL_DECIDED
        assert payload["session_key"] == "dashboard:chat-1"
        assert payload["request_id"] == "7"
        assert payload["tool_name"] == "write"
        assert payload["decision"] == "approved"
        assert "cwd" in payload
        assert "tool_input" not in payload and "subagent_id" not in payload

    @pytest.mark.asyncio
    async def test_a_harness_tool_id_names_the_tool(self, tmp_path: Path, ran) -> None:
        store = _store(
            tmp_path, {"name": "edits", "event": HOOK_EVENT_APPROVAL_REQUESTED, "matcher": "Edit"}
        )
        state = SimpleNamespace(_hook_store=store)
        event = _event(tool_name="", harness_tool_id="claude#Edit", title="Edit a.py")
        await approval_hooks.schedule_approval_requested(state, event, session_key="s")
        assert [c["payload"]["tool_name"] for c in ran.calls] == ["Edit"]

    @pytest.mark.asyncio
    async def test_requested_carries_no_decision(self, tmp_path: Path, ran) -> None:
        store = _store(tmp_path, {"name": "r", "event": HOOK_EVENT_APPROVAL_REQUESTED})
        await store.fire(
            HOOK_EVENT_APPROVAL_REQUESTED, tool_name="write", session_key="s", request_id="1"
        )
        assert "decision" not in ran.calls[0]["payload"]
        assert ran.calls[0]["payload"]["request_id"] == "1"


class TestTheDashboardFires:
    @pytest.mark.asyncio
    async def test_each_runs_once_in_order_with_the_payload(self, tmp_path: Path, ran) -> None:
        store = _store(
            tmp_path,
            {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED},
            {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED},
        )
        state = SimpleNamespace(_hook_store=store)
        event = _event()
        first = approval_hooks.schedule_approval_requested(
            state, event, session_key="dashboard:chat-1"
        )
        second = approval_hooks.schedule_approval_decided(
            state, event, first, session_key="dashboard:chat-1", decision="approved"
        )
        await asyncio.gather(first, second)
        assert [(c["hook"], c["event"]) for c in ran.calls] == [
            ("req", HOOK_EVENT_APPROVAL_REQUESTED),
            ("dec", HOOK_EVENT_APPROVAL_DECIDED),
        ]
        for c in ran.calls:
            p = c["payload"]
            assert p["tool_name"] == "write"  # the tool's own name, never the title
            assert "secret" not in repr(p) and "do not leak" not in repr(p)
            assert p["session_key"] == "dashboard:chat-1" and p["request_id"] == "7"
        assert ran.calls[1]["payload"]["decision"] == "approved"

    @pytest.mark.asyncio
    async def test_decided_waits_for_a_slow_requested(self, tmp_path: Path, monkeypatch) -> None:
        order: list[str] = []
        started: list[str] = []
        release = asyncio.Event()

        async def slow_run(hook, context, payload, **_kw):
            started.append(payload["hook_event_name"])
            if payload["hook_event_name"] == HOOK_EVENT_APPROVAL_REQUESTED:
                await release.wait()
            order.append(payload["hook_event_name"])
            return ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                stdout="",
                exit_code=0,
                duration_ms=1,
            )

        monkeypatch.setattr(hooks_mod, "run_script_hook", slow_run)
        store = _store(
            tmp_path,
            {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED},
            {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED},
        )
        state = SimpleNamespace(_hook_store=store)
        first = approval_hooks.schedule_approval_requested(state, _event(), session_key="s")
        second = approval_hooks.schedule_approval_decided(
            state, _event(), first, session_key="s", decision="rejected"
        )
        await async_wait_until(lambda: started == [HOOK_EVENT_APPROVAL_REQUESTED])
        assert not second.done() and order == []  # decided waits on the held first fire
        release.set()
        await asyncio.gather(first, second)
        assert order == [HOOK_EVENT_APPROVAL_REQUESTED, HOOK_EVENT_APPROVAL_DECIDED]

    @pytest.mark.asyncio
    async def test_a_failing_hook_cannot_reach_the_prompt(self, tmp_path: Path, ran) -> None:
        ran.exit_code["value"] = 2  # a PreToolUse deny code; ignored here
        store = _store(tmp_path, {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED})
        state = SimpleNamespace(_hook_store=store)
        task = approval_hooks.schedule_approval_requested(state, _event(), session_key="s")
        assert await task is None  # nothing is returned for the prompt to read

    @pytest.mark.asyncio
    async def test_scheduling_never_blocks(self, tmp_path: Path, monkeypatch) -> None:
        release = asyncio.Event()

        async def stuck_run(hook, context, payload, **_kw):
            await release.wait()
            return ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                stdout="",
                exit_code=0,
                duration_ms=1,
            )

        monkeypatch.setattr(hooks_mod, "run_script_hook", stuck_run)
        store = _store(tmp_path, {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED})
        task = approval_hooks.schedule_approval_requested(
            SimpleNamespace(_hook_store=store), _event(), session_key="s"
        )
        assert (
            isinstance(task, asyncio.Task) and not task.done()
        )  # returned at once, hook still running
        release.set()
        await task

    @pytest.mark.asyncio
    async def test_decided_only_follows_a_requested(self, tmp_path: Path, ran) -> None:
        store = _store(tmp_path, {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED})
        state = SimpleNamespace(_hook_store=store)
        assert (
            approval_hooks.schedule_approval_decided(
                state, _event(), None, session_key="s", decision="approved"
            )
            is None
        )
        await asyncio.sleep(0)
        assert ran.calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kw", [{"native_child_call": True}, {"sub_session_id": "child-1"}])
    async def test_a_sub_agent_request_fires_nothing(self, tmp_path: Path, ran, kw) -> None:
        store = _store(tmp_path, {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED})
        state = SimpleNamespace(_hook_store=store)
        assert (
            approval_hooks.schedule_approval_requested(state, _event(**kw), session_key="s") is None
        )

    def test_no_store_fires_nothing(self) -> None:
        assert (
            approval_hooks.schedule_approval_requested(
                SimpleNamespace(_hook_store=None), _event(), session_key="s"
            )
            is None
        )


class TestTheDecision:
    @pytest.mark.parametrize(
        "outcome, cause, cancelled, want",
        [
            ("approved", "", False, "approved"),
            ("approved_trust_reads", "", False, "approved"),
            ("rejected", "", False, "rejected"),
            ("rejected_once", "", False, "rejected"),
            ("rejected", DENY_CAUSE_APPROVAL_TIMEOUT, False, "expired"),
            ("rejected", "", True, "expired"),
        ],
    )
    def test_mapping(self, outcome, cause, cancelled, want) -> None:
        assert (
            approval_hooks.decision_of(outcome, host_deny_cause=cause, host_cancelled=cancelled)
            == want
        )
        assert want in APPROVAL_DECISIONS


class _RaisingStore:
    """A store whose fire fails, as a broken hooks file would."""

    def __init__(self) -> None:
        self.fired: list[str] = []

    async def fire(self, event_name: str, **_kw) -> list:
        self.fired.append(event_name)
        raise RuntimeError("hooks file unreadable")


class TestEdges:
    def test_no_running_loop_fires_nothing(self) -> None:
        store = _RaisingStore()
        task = approval_hooks.schedule_approval_requested(
            SimpleNamespace(_hook_store=store), _event(), session_key="s"
        )
        assert task is None and store.fired == []

    @pytest.mark.asyncio
    async def test_a_failing_store_is_logged_and_swallowed(self, caplog) -> None:
        store = _RaisingStore()
        state = SimpleNamespace(_hook_store=store)
        with caplog.at_level("WARNING", logger=approval_hooks.logger.name):
            first = approval_hooks.schedule_approval_requested(state, _event(), session_key="s")
            second = approval_hooks.schedule_approval_decided(
                state, _event(), first, session_key="s", decision="approved"
            )
            await asyncio.gather(first, second)
        assert store.fired == [HOOK_EVENT_APPROVAL_REQUESTED, HOOK_EVENT_APPROVAL_DECIDED]
        assert [r.levelname for r in caplog.records if r.name == approval_hooks.logger.name] == [
            "WARNING",
            "WARNING",
        ]

    def test_match_names_fall_back_to_the_tool_name(self, monkeypatch) -> None:
        def broken(*_a, **_k):
            raise ValueError("bad title")

        monkeypatch.setattr(hooks_mod, "pre_tool_match_names", broken)
        assert approval_hooks._match_names(_event()) == ("write",)
        assert approval_hooks._match_names(_event(tool_name="")) == ()

    @pytest.mark.asyncio
    async def test_decided_still_fires_after_a_first_fire_that_failed_or_was_cancelled(
        self, tmp_path: Path, ran
    ) -> None:
        store = _store(tmp_path, {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED})
        state = SimpleNamespace(_hook_store=store)

        async def boom() -> None:
            raise RuntimeError("first fire failed")

        async def forever() -> None:
            await asyncio.Event().wait()

        failed = asyncio.ensure_future(boom())
        cancelled = asyncio.ensure_future(forever())
        await asyncio.sleep(0)
        cancelled.cancel()
        for first in (failed, cancelled):
            second = approval_hooks.schedule_approval_decided(
                state, _event(), first, session_key="s", decision="approved"
            )
            await second
        assert [c["event"] for c in ran.calls] == [HOOK_EVENT_APPROVAL_DECIDED] * 2

    @pytest.mark.asyncio
    async def test_cancelling_decided_while_the_first_still_runs_cancels_it(
        self, tmp_path: Path, ran
    ) -> None:
        store = _store(tmp_path, {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED})
        state = SimpleNamespace(_hook_store=store)
        first = asyncio.ensure_future(asyncio.Event().wait())
        second = approval_hooks.schedule_approval_decided(
            state, _event(), first, session_key="s", decision="approved"
        )
        await asyncio.sleep(0)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        assert not first.done() and ran.calls == []
        first.cancel()


def _ask(request_id: str = "req-1") -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title="make deploy",
        tool_kind="execute",
        tool_name="shell",
        is_shell=True,
        tool_input="make deploy",
        raw_tool_params={"command": "make deploy"},
        raw_params_trusted=True,
        child_calls_marked=True,
    )


_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


class TestTheDashboardPrompt:
    """The chat turn's own card fires both events through the card's real close."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer, decision", [(APPROVED, "approved"), (REJECTED, "rejected")])
    async def test_a_card_the_turn_waits_at(self, tmp_path: Path, ran, answer, decision) -> None:
        store = _store(
            tmp_path,
            {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED},
            {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED},
        )
        await run_turn(
            TurnScript(
                events=[_ask(), _DONE],
                answers={"req-1": answer},
                setup=lambda ctx: setattr(ctx.state, "_hook_store", store),
            )
        )
        await async_wait_until(lambda: len(ran.calls) >= 2)
        assert [(c["event"], c["payload"]["request_id"]) for c in ran.calls] == [
            (HOOK_EVENT_APPROVAL_REQUESTED, "req-1"),
            (HOOK_EVENT_APPROVAL_DECIDED, "req-1"),
        ]
        assert ran.calls[1]["payload"]["decision"] == decision

    @pytest.mark.asyncio
    async def test_a_card_the_turn_went_on_from_fires_decided_at_the_late_answer(
        self, tmp_path: Path, ran
    ) -> None:
        store = _store(
            tmp_path,
            {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED},
            {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED},
        )
        before_answer: list[list[str]] = []

        def click(ctx) -> None:
            # The turn is past the card here: it still waits for a person.
            before_answer.append([c["event"] for c in ran.calls])
            future = ctx.slot._approval_futures["req-1"]
            ctx.state.resolve_slot_approval(ctx.slot, "req-1", True, expected_future=future)

        await run_turn(
            TurnScript(
                events=[_ask(), Wait(60), Do(click), Wait(1), _DONE],
                run_kwargs={"_directive_owner_origin": True},
                setup=lambda ctx: setattr(ctx.state, "_hook_store", store),
            )
        )
        await async_wait_until(lambda: len(ran.calls) >= 2)
        assert before_answer == [[HOOK_EVENT_APPROVAL_REQUESTED]]
        assert [c["event"] for c in ran.calls] == [
            HOOK_EVENT_APPROVAL_REQUESTED,
            HOOK_EVENT_APPROVAL_DECIDED,
        ]
        assert ran.calls[1]["payload"]["decision"] == "approved"

    @pytest.mark.asyncio
    async def test_a_stop_reports_an_open_card_as_expired(self, tmp_path: Path, ran) -> None:
        from kiro_crew.dashboard import chat_handlers

        store = _store(
            tmp_path,
            {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED},
            {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED},
        )
        await run_turn(
            TurnScript(
                events=[
                    _ask(),
                    Do(lambda ctx: chat_handlers._unblock_pending_waits(ctx.state, ctx.slot)),
                    Wait(1),
                    _DONE,
                ],
                run_kwargs={"_directive_owner_origin": True},
                setup=lambda ctx: setattr(ctx.state, "_hook_store", store),
            )
        )
        await async_wait_until(lambda: len(ran.calls) >= 2)
        assert ran.calls[1]["event"] == HOOK_EVENT_APPROVAL_DECIDED
        assert ran.calls[1]["payload"]["decision"] == "expired"

    @pytest.mark.asyncio
    async def test_a_turn_a_messaging_channel_started_fires_nothing(
        self, tmp_path: Path, ran
    ) -> None:
        store = _store(
            tmp_path,
            {"name": "req", "event": HOOK_EVENT_APPROVAL_REQUESTED},
            {"name": "dec", "event": HOOK_EVENT_APPROVAL_DECIDED},
        )
        record = await run_turn(
            TurnScript(
                events=[_ask(), _DONE],
                answers={"req-1": APPROVED},
                run_kwargs={"_directive_channel_origin": True},
                setup=lambda ctx: setattr(ctx.state, "_hook_store", store),
            )
        )
        assert [call.args[0] for call in record.calls("approve_tool")] == ["req-1"]
        await asyncio.sleep(0)
        assert ran.calls == []
