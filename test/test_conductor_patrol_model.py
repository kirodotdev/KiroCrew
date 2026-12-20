"""The patrol model: routine conductor patrol turns on ``agent.role_models.patrol``, off by default.

Pins the four promises: with the setting empty no turn changes model; the fire
classes each wake kind before the turn starts; a patrol turn's forbidden write is
refused at its route and the same wake reruns on the chat's own model; and a
person's message never runs on the patrol model.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_dashboard_chat_refusal import TestRunChatModelRefusal as _RefusalSuite
from test_work_ledger_wake_delivery import _ledger_loop, _orchestrator, _running_spawn, _slot

from kiro_crew import conductor_patrol_model as pm
from kiro_crew import ledger_wake
from kiro_crew.slack import gateway as gw

PATROL = "haiku-test"
MAIN = "fable-5"

_DONE = "[work-ledger wake] item=it_1 status=done"


def _wake(*briefs: str) -> str:
    return ledger_wake.wake_turn_text("\n".join(briefs))


# ── classing the wake before the turn starts ─────────────────────────────


class TestRoutinePatrolWake:
    @pytest.mark.parametrize(
        "wake_text",
        [
            "",
            _wake(_DONE),
            _wake(_DONE, "[work-ledger wake] item=it_2 status=done"),
            _wake("[work-ledger wake] item=it_3 reason=recheck_due status=done"),
        ],
    )
    def test_a_cycle_naming_no_item_or_only_done_items_is_patrol(self, wake_text):
        assert pm.routine_patrol_wake(wake_text=wake_text) is True

    @pytest.mark.parametrize(
        "brief",
        [
            "[work-ledger wake] item=it_1 status=question",
            "[work-ledger wake] item=it_1 status=blocked",
            ledger_wake.stall_brief(item_id="it_1", status="progress"),
            ledger_wake.deliverable_brief(
                item_id="it_1", new=1, first_seq=1, last_seq=1, status="progress"
            ),
            ledger_wake.undelivered_wake_brief(item_id="it_1", tool="work_report"),
            "[work-ledger wake] every item is closed and accepted (2 total). The watch stays armed",
            "[work-ledger wake] host posture is tight (memory 91%)",
        ],
    )
    def test_any_other_brief_keeps_the_main_model(self, brief):
        assert pm.routine_patrol_wake(wake_text=_wake(_DONE, brief)) is False

    def test_the_probe_footer_does_not_disqualify_a_done_wake(self):
        from kiro_crew.probes.work_ledger import WorkLedgerProbe

        footer = WorkLedgerProbe.wake_suffix(None)  # type: ignore[arg-type]
        assert pm.routine_patrol_wake(wake_text=_wake(f"{_DONE}\n\n{footer}")) is True

    def test_a_floor_turn_whose_check_found_an_item_keeps_the_main_model(self):
        """A stale or past-budget item wakes the floor turn with no brief of its own."""
        assert pm.routine_patrol_wake(wake_text="", floor_check_woke=True) is False

    def test_the_setting_is_read_from_the_live_role_models(self, monkeypatch):
        from kiro_crew.config import live

        config = SimpleNamespace(agent=SimpleNamespace(role_models={"patrol": PATROL}))
        monkeypatch.setattr(live, "snapshot", lambda: config)
        assert pm.configured_model() == PATROL
        monkeypatch.setattr(live, "snapshot", lambda: None)
        assert pm.configured_model() == ""

    def test_a_final_wake_keeps_the_main_model(self):
        assert pm.routine_patrol_wake(wake_text="", terminal_line="[monitor finished] x") is False


# ── which writes a patrol turn hands off ─────────────────────────────────


class TestWriteNeedsMainModel:
    def test_closing_a_passed_item_is_allowed(self):
        body = {"action": "close", "item_id": "it_1", "state": "accepted", "verdict": "pass"}
        assert pm.write_needs_main_model("/api/work-ledger/record", body) == ""

    @pytest.mark.parametrize(
        "body",
        [
            {"action": "goal", "text": "Outcome: x"},
            {"action": "create", "title": "t", "acceptance": {}},
            {"action": "decide", "item_id": "it_1", "decision": "budget: 30m"},
            {"action": "note", "item_id": "it_1", "text": "n"},
            {"action": "verdict", "item_id": "it_1", "verdict": "fail"},
            {"action": "close", "item_id": "it_1", "state": "abandoned"},
            {"action": "ask", "what": "w"},
            {},
        ],
    )
    def test_every_other_ledger_write_hands_off(self, body):
        assert pm.write_needs_main_model("/api/work-ledger/record", body).startswith(
            "work_ledger_record"
        )

    def test_a_pass_verdict_and_an_accepted_close_are_allowed(self):
        """``work_ledger_record`` sends a close with a verdict as two writes; the store
        refuses an accepted close unless the recorded verdict is a pass."""
        verdict = {"action": "verdict", "item_id": "it_1", "verdict": "pass"}
        close = {"action": "close", "item_id": "it_1", "state": "accepted"}
        assert pm.write_needs_main_model(pm._LEDGER_RECORD_PATH, verdict) == ""
        assert pm.write_needs_main_model(pm._LEDGER_RECORD_PATH, close) == ""

    def test_every_session_control_write_hands_off_and_reads_pass(self):
        for name in ("broadcast", "close", "stop", "set-note", "create"):
            path = f"/api/session-control/{name}"
            assert pm.guarded_path("POST", path)
            assert pm.write_needs_main_model(path, {})
        for path in ("/api/spawn", "/api/spawn/r1/continue", "/api/spawn/r1/steer"):
            assert pm.guarded_path("POST", path)
            assert pm.write_needs_main_model(path, {})
        for name in ("read", "status"):
            assert not pm.guarded_path("POST", f"/api/session-control/{name}")

    def test_a_message_to_a_worker_or_the_person_hands_off(self):
        for path in ("/api/session-control/send", "/api/send-message", "/api/agent-ask/open"):
            assert pm.write_needs_main_model(path, {}) == path

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("DELETE", "/api/spawn/r1"),
            ("POST", "/api/delete-message"),
            ("POST", "/api/notifications/agent/dismiss"),
            ("POST", "/api/work-ledger/rebuild"),
            ("PUT", "/api/lessons/trigger"),
            ("POST", "/api/channel/upload-file"),
            ("POST", "/api/connection-proxy"),
        ],
    )
    def test_other_mutations_hand_off_by_method_and_route(self, method, path):
        assert pm.guarded_path(method, path)
        assert pm.write_needs_main_model(path, {})

    def test_cron_tools_are_judged_by_name(self):
        path = "/api/crons/tools"
        assert pm.guarded_path("POST", path)
        assert pm.write_needs_main_model(path, {"name": "cron_list", "arguments": {}}) == ""
        assert pm.write_needs_main_model(path, {"name": "cron_add"}) == f"{path} cron_add"

    def test_it_fails_closed_on_an_unlisted_write(self):
        """An allow list: a route nobody listed is refused, never let through."""
        for path in ("/api/some-new-route", "/api/connection-proxy", "/api/browser/op"):
            assert pm.guarded_path("POST", path)
            assert pm.write_needs_main_model(path, {}) == path

    @pytest.mark.parametrize(
        ("path", "read", "write"),
        [
            ("/api/session-control/queue", {"action": "list"}, {"action": "clear"}),
            (
                "/api/slack/code-channel/tool",
                {"tool": "code_channel_read_plan_canvas"},
                {"tool": "code_channel_publish_plan_canvas"},
            ),
            ("/api/session-directive", {"tool": "nothing_to_do"}, {"tool": "monitor_stop"}),
            ("/api/pinned-memory", {"op": "list"}, {"op": "pin"}),
        ],
    )
    def test_shared_routes_pass_their_reads_and_refuse_their_writes(self, path, read, write):
        assert pm.write_needs_main_model(path, read) == ""
        assert pm.write_needs_main_model(path, write)

    def test_the_turns_own_keepalive_and_post_reads_pass(self):
        for path in ("/api/session-keepalive", "/api/search/segment", "/api/slack-history"):
            assert not pm.guarded_path("POST", path)

    def test_reads_are_not_guarded(self):
        assert not pm.guarded_path("GET", "/api/work-ledger")
        assert not pm.guarded_path("GET", "/api/spawn/r1")
        assert not pm.guarded_path("POST", "/api/member/self/goals/read")


def _request(path: str, body: dict, *, session_key: str = "chat-c", internal: bool = True):
    raw = json.dumps(body).encode()
    request = SimpleNamespace(
        method="POST",
        path=path,
        headers={"X-Session-Key": session_key},
        read=AsyncMock(return_value=raw),
    )
    request.get = {"internal_auth": internal}.get
    return request


class TestDirectives:
    def test_a_monitor_or_reset_directive_hands_off_and_nothing_to_do_passes(self):
        record = pm.begin(["chat-c"], PATROL)
        try:
            assert pm.refuse_directive("chat-c", "nothing_to_do") == ""
            assert record.handoff == ""
            for kind in ("monitor_stop", "autonudge_stop", "reset_conversation"):
                assert pm.refuse_directive("chat-c", kind).startswith("Error:")
            assert record.handoff == "monitor_stop"
        finally:
            pm.end(record)
        assert pm.refuse_directive("chat-c", "monitor_stop") == ""

    @pytest.mark.asyncio
    async def test_the_directive_consumer_refuses_on_a_patrol_turn(self):
        from kiro_crew.dashboard.session_directive_apply import apply_session_directive_outcome

        record = pm.begin(["chat-c"], PATROL)
        try:
            outcome = await apply_session_directive_outcome(
                MagicMock(), MagicMock(), "chat-c", "monitor_stop", {}
            )
        finally:
            pm.end(record)
        assert outcome.text.startswith("Error:") and record.handoff == "monitor_stop"


class TestFloorMarksLiveUntilDelivery:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("delivered", [True, False])
    async def test_the_marks_clear_only_when_the_floor_turn_lands(self, tmp_path, delivered):
        from test_work_ledger_wake_delivery import _service

        service = _service(tmp_path)
        loop = _ledger_loop()
        service._loops[loop.id] = loop
        loop.monitor.floor_fire_pending = True
        service._pending_floor_tick.add(loop.id)
        service._floor_check_woke.add(loop.id)
        service._floor_decided.add(loop.id)
        try:
            await service._settle_fire_cycle(loop, delivered, None, 0, 0.0, 0.0, 0)
        finally:
            service.stop()
        held = loop.id in service._floor_check_woke and loop.id in service._floor_decided
        assert held is (not delivered), "a refused floor turn keeps its marks for the retry"

    def test_a_refused_directive_tool_returns_the_refusal_and_no_marker(self, monkeypatch):
        from kiro_crew import mcp_core, session_directive
        from kiro_crew.mcp_tools.control_parts import directive

        monkeypatch.setattr(mcp_core, "capture_directive", lambda *a, **k: False)
        monkeypatch.setattr(mcp_core, "current_call_name", lambda: "monitor_stop")
        monkeypatch.setattr(mcp_core, "current_call_raw_args", lambda: {})
        monkeypatch.setattr(
            mcp_core,
            "_post",
            lambda *a, **k: {
                "error": "monitor_stop is not run on a patrol turn",
                "code": "patrol_handoff",
            },
        )
        out = directive._emit_directive("monitor_stop", {}, "Stop requested.")
        assert out.startswith("Error:") and not session_directive.has_marker(out)


class TestBootPathGate:
    @pytest.mark.asyncio
    async def test_the_gate_imports_nothing_and_passes_while_the_module_is_unloaded(
        self, monkeypatch
    ):
        import sys

        from kiro_crew.dashboard.patrol_handoff_gate import patrol_handoff_middleware

        monkeypatch.delitem(sys.modules, "kiro_crew.conductor_patrol_model")
        handler = AsyncMock(return_value="handled")
        request = _request("/api/session-control/send", {})
        assert await patrol_handoff_middleware(request, handler) == "handled"
        assert "kiro_crew.conductor_patrol_model" not in sys.modules


class TestHandoffMiddleware:
    @pytest.mark.asyncio
    async def test_no_patrol_turn_passes_every_write(self):
        handler = AsyncMock(return_value="handled")
        request = _request("/api/work-ledger/record", {"action": "create"})
        assert await pm.handoff_middleware(request, handler) == "handled"

    @pytest.mark.asyncio
    async def test_a_forbidden_write_is_refused_and_marks_the_turn(self):
        record = pm.begin(["chat-c"], PATROL)
        try:
            handler = AsyncMock()
            request = _request("/api/work-ledger/record", {"action": "create", "title": "t"})
            response = await pm.handoff_middleware(request, handler)
            handler.assert_not_awaited()
            assert response.status == 409
            assert json.loads(response.text)["code"] == pm.HANDOFF_CODE
            assert record.handoff == "work_ledger_record create"
        finally:
            pm.end(record)
        assert pm.active("chat-c") is None

    @pytest.mark.asyncio
    async def test_closing_a_passed_item_still_runs(self):
        record = pm.begin(["dashboard:chat-c"], PATROL)
        try:
            handler = AsyncMock(return_value="handled")
            body = {"action": "close", "item_id": "it_1", "state": "accepted", "verdict": "pass"}
            assert await pm.handoff_middleware(_request(pm._LEDGER_RECORD_PATH, body), handler) == (
                "handled"
            )
            assert record.handoff == ""
        finally:
            pm.end(record)

    @pytest.mark.asyncio
    async def test_a_verdict_then_its_close_both_run(self):
        record = pm.begin(["chat-c"], PATROL)
        try:
            handler = AsyncMock(return_value=SimpleNamespace(status=200))
            verdict = {"action": "verdict", "item_id": "it_1", "verdict": "pass"}
            close = {"action": "close", "item_id": "it_1", "state": "accepted"}
            assert await pm.handoff_middleware(_request(pm._LEDGER_RECORD_PATH, verdict), handler)
            assert await pm.handoff_middleware(_request(pm._LEDGER_RECORD_PATH, close), handler)
            assert handler.await_count == 2 and record.handoff == ""
        finally:
            pm.end(record)

    @pytest.mark.asyncio
    async def test_a_browser_request_is_not_judged(self):
        record = pm.begin(["chat-c"], PATROL)
        try:
            handler = AsyncMock(return_value="handled")
            request = _request("/api/session-control/send", {}, internal=False)
            assert await pm.handoff_middleware(request, handler) == "handled"
        finally:
            pm.end(record)


# ── the fire passes the class to the turn ────────────────────────────────


class TestFirePassesTheClass:
    async def _fire(
        self,
        wake_text: str,
        *,
        floor_woke: bool = False,
        floor_tick: bool = False,
        decided: bool = False,
    ) -> AsyncMock:
        orch = _orchestrator()
        loop = _ledger_loop()
        orch.autonudge_svc._floor_check_woke = {loop.id} if floor_woke else set()
        orch.autonudge_svc._pending_floor_tick = {loop.id} if floor_tick else set()
        orch.autonudge_svc._floor_decided = {loop.id} if decided else set()
        orch.dashboard_state.get_slot = MagicMock(return_value=_slot())
        spawn = _running_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()) as ran,
            patch.object(orch, "_work_ledger_wake_text", AsyncMock(return_value=wake_text)),
        ):
            assert await orch._fire_dashboard_nudge(loop) is True
            await asyncio.gather(*spawn.tasks, return_exceptions=True)
        return ran

    @pytest.mark.asyncio
    async def test_a_done_wake_is_marked_patrol(self):
        ran = await self._fire(_wake(_DONE))
        assert ran.await_args.kwargs.get("_patrol_wake") is True

    @pytest.mark.asyncio
    async def test_a_floor_turn_for_a_flagged_item_is_not(self):
        ran = await self._fire("", floor_woke=True)
        assert "_patrol_wake" not in ran.await_args.kwargs

    @pytest.mark.asyncio
    async def test_a_cycle_naming_no_item_is_marked_patrol(self):
        ran = await self._fire("")
        assert ran.await_args.kwargs.get("_patrol_wake") is True

    @pytest.mark.asyncio
    async def test_a_floor_turn_this_process_decided_and_did_not_flag_is_patrol(self):
        ran = await self._fire("", floor_tick=True, decided=True)
        assert ran.await_args.kwargs.get("_patrol_wake") is True

    @pytest.mark.asyncio
    async def test_a_floor_turn_owed_from_before_a_restart_is_not(self):
        """The marks are in memory; a debt the store carried across a restart is not
        judged, so it fails toward the chat's own model."""
        ran = await self._fire("", floor_tick=True, decided=False)
        assert "_patrol_wake" not in ran.await_args.kwargs

    @pytest.mark.asyncio
    async def test_a_question_wake_is_not(self):
        ran = await self._fire(_wake("[work-ledger wake] item=it_1 status=question"))
        assert "_patrol_wake" not in ran.await_args.kwargs


# ── the turn: swap, restore, hand off ────────────────────────────────────


def _client(prompts: list[tuple[str, str, bool]], slot_key: str, on_prompt=None):
    """A client whose stream records (model, prompt, patrol turn active) per prompt."""
    from kiro_crew.acp.types import STOP_REASON_END_TURN
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    client = _RefusalSuite._make_mock_client([])
    client.served_model = MAIN
    client._explicit_pick_epoch = 0

    def _apply(model_id: str) -> None:
        client.served_model = model_id

    client.set_model = AsyncMock(side_effect=_apply)

    async def _stream(msg):
        prompts.append((client.served_model, str(msg), pm.active(slot_key) is not None))
        if on_prompt is not None:
            on_prompt(len(prompts))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    client.stream = _stream
    client.stream_command = _stream
    return client


def _setup(tmp_path, monkeypatch, *, model: str, on_prompt=None):
    monkeypatch.setattr(pm, "configured_model", lambda: model)
    state = _RefusalSuite._make_state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    prompts: list[tuple[str, str, bool]] = []
    client = _client(prompts, slot.key, on_prompt)
    # A live session: neither new nor resumed, as a conductor's patrol finds it.
    state.sessions.get_or_create = AsyncMock(return_value=(client, False, False))
    return state, slot, client, prompts


class TestPatrolTurn:
    @pytest.mark.asyncio
    async def test_setting_empty_changes_no_model(self, tmp_path, monkeypatch):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model="")
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        client.set_model.assert_not_awaited()
        assert prompts and prompts[0][0] == MAIN and prompts[0][2] is False

    @pytest.mark.asyncio
    async def test_a_pinned_chats_patrol_turn_bills_the_patrol_model(self, tmp_path, monkeypatch):
        """The swap leaves ``slot.model`` as the chat's pin, so the usage row reads what served."""
        from kiro_crew.acp.types import STOP_REASON_END_TURN, TurnUsage
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.handlers import usage as usage_mod
        from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent

        monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path / "usage")
        state, slot, client, _prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        slot.model = MAIN

        async def _billed(msg):
            yield LLMEvent(
                kind=EVENT_COMPLETE,
                stop_reason=STOP_REASON_END_TURN,
                usage=TurnUsage(credits=1.5, duration_ms=900),
            )

        client.stream = _billed
        client.stream_command = _billed
        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        rows = [
            json.loads(line)
            for path in sorted((tmp_path / "usage").glob("*.jsonl"))
            for line in path.read_text().splitlines()
            if line.strip()
        ]
        assert [r["model"] for r in rows] == [PATROL]
        assert slot.model == MAIN

    @pytest.mark.asyncio
    async def test_a_patrol_wake_runs_on_the_patrol_model_then_restores(
        self, tmp_path, monkeypatch
    ):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert prompts[0][0] == PATROL and prompts[0][2] is True
        assert [c.args[0] for c in client.set_model.await_args_list] == [PATROL, MAIN]
        assert slot._patrol_swap is None
        assert pm.active(slot.key) is None
        assert not slot._queue, "a turn that wrote nothing it may not is not rerun"

    @pytest.mark.asyncio
    async def test_a_persons_message_never_runs_on_the_patrol_model(self, tmp_path, monkeypatch):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, "what is the status?")
        client.set_model.assert_not_awaited()
        assert prompts[0][0] == MAIN and prompts[0][2] is False

    @pytest.mark.asyncio
    async def test_a_forbidden_write_hands_the_same_wake_to_the_main_model(
        self, tmp_path, monkeypatch
    ):
        wake = _wake(_DONE)
        refused: list[int] = []
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)

        async def _try_create() -> int:
            # The patrol model tries to create the next item: the route refuses it.
            handler = AsyncMock()
            response = await pm.handoff_middleware(
                _request(pm._LEDGER_RECORD_PATH, {"action": "create"}, session_key=slot.key),
                handler,
            )
            handler.assert_not_awaited()
            return response.status

        real_stream = client.stream

        async def _stream(msg):
            async for event in real_stream(msg):
                if len(prompts) == 1 and not refused:
                    refused.append(await _try_create())
                yield event

        client.stream = _stream
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, wake, _directive_user_origin=False, _patrol_wake=True)
        assert refused == [409]
        assert [c.args[0] for c in client.set_model.await_args_list] == [PATROL, MAIN]
        # The rerun is queued at the head and the drain runs it as the next turn.
        assert slot.task is not None
        await slot.task
        assert len(prompts) == 2, prompts
        assert prompts[0][0] == PATROL and prompts[0][2] is True
        assert prompts[1][0] == MAIN and prompts[1][2] is False
        assert wake.splitlines()[0] in prompts[1][1], "the main model gets the same wake"
        assert client.set_model.await_count == 2, "the rerun never moves to the patrol model"

    @pytest.mark.asyncio
    async def test_the_rerun_charges_the_wakes_own_loop_generation(self, tmp_path, monkeypatch):
        """A watch edited past generation 0 keeps its generation on the rerun, so the
        rerun's own faults and verdicts are charged to that loop, not dropped as stale."""
        from kiro_crew.dashboard.chat_turn import turn_locals

        cycles: list[object] = []
        real_init = turn_locals._ChatTurn.__init__

        def _spy(self, *args, **kwargs):
            real_init(self, *args, **kwargs)
            cycles.append(getattr(self, "_wake_cycle", None))

        monkeypatch.setattr(turn_locals._ChatTurn, "__init__", _spy)
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        real_stream = client.stream

        async def _stream(msg):
            async for event in real_stream(msg):
                record = pm.active(slot.key)
                if record is not None:
                    record.handoff = "work_ledger_record create"
                yield event

        client.stream = _stream
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(
            state,
            slot,
            _wake(_DONE),
            _directive_user_origin=False,
            _patrol_wake=True,
            _directive_self_wake=True,
            _directive_loop_id="loop-1",
            _directive_loop_gen=3,
        )
        assert slot.task is not None
        await slot.task
        assert len(prompts) == 2
        assert cycles[-1] == ("loop-1", 3)

    @pytest.mark.asyncio
    async def test_a_cancelled_swap_keeps_the_applied_spelling(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import chat_runner as cr

        state, slot, client, _prompts = _setup(tmp_path, monkeypatch, model=PATROL)

        async def _apply_then_cancel(model_id: str) -> None:
            client.served_model = f"{model_id}-v1"  # the adapter's own spelling
            raise asyncio.CancelledError

        client.set_model = AsyncMock(side_effect=_apply_then_cancel)
        turn = SimpleNamespace(
            slot=slot,
            client=client,
            session_key=slot.key,
            _crew_log_sid="",
            _crew_log_turn_no=0,
            _patrol_wake=True,
            _agent_started=False,
            _kas_observe=False,
            is_slash=False,
            is_new=False,
            resumed=False,
            _turn_provenance_restored=False,
            _synthetic_recovery_turn=False,
            full_message="",
            _patrol_turn=None,
        )
        with pytest.raises(asyncio.CancelledError):
            await cr.apply_patrol_model(turn)
        assert slot._patrol_swap is not None
        assert slot._patrol_swap.candidate == f"{PATROL}-v1"

    @pytest.mark.asyncio
    async def test_a_pick_of_another_model_wins_over_the_restore(self, tmp_path, monkeypatch):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        real_stream = client.stream

        async def _stream(msg):
            async for event in real_stream(msg):
                client.served_model = "picked-model"  # a person's pick switched it
                yield event

        client.stream = _stream
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert [c.args[0] for c in client.set_model.await_args_list] == [PATROL]
        assert slot._patrol_swap is None

    @pytest.mark.asyncio
    async def test_a_pick_of_the_chats_own_model_still_restores(self, tmp_path, monkeypatch):
        """Re-selecting the pinned model bumps the pick counters and switches nothing."""
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        real_stream = client.stream

        async def _stream(msg):
            async for event in real_stream(msg):
                slot._model_pick_gen = int(getattr(slot, "_model_pick_gen", 0) or 0) + 1
                client._explicit_pick_epoch += 1
                yield event

        client.stream = _stream
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert [c.args[0] for c in client.set_model.await_args_list] == [PATROL, MAIN]
        assert slot._patrol_swap is None

    @pytest.mark.asyncio
    async def test_a_pick_of_the_patrol_model_itself_is_not_undone(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import chat_runner as cr
        from kiro_crew.dashboard.chat_turn.patrol_model import PatrolSwap

        state, slot, client, _prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        slot._patrol_swap = PatrolSwap(
            primary=MAIN,
            candidate=PATROL,
            session_key=cr.effective_session_key(slot),
            pick_gen=int(getattr(slot, "_model_pick_gen", 0) or 0),
            client_epoch=0,
        )
        client.served_model = PATROL
        slot.model = PATROL  # the owner's pick, committed while a restore was owed
        slot._model_pick_gen = int(getattr(slot, "_model_pick_gen", 0) or 0) + 1
        assert await cr._restore_patrol_model(slot, client, pm.SOURCE_RESTORE, "")
        client.set_model.assert_not_awaited()
        assert slot._patrol_swap is None

    @pytest.mark.asyncio
    async def test_a_pick_of_the_patrol_model_by_its_canonical_key_is_not_undone(
        self, tmp_path, monkeypatch
    ):
        """The picker stores ``fable-5`` and sends the backend's own id, which the record holds."""
        from kiro_crew import model_registry
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
        from kiro_crew.dashboard import chat_runner as cr
        from kiro_crew.dashboard.chat_turn.patrol_model import PatrolSwap

        wire = model_registry.to_provider_id("fable-5", "claude_code")
        assert wire != "fable-5"
        state, slot, client, _prompts = _setup(tmp_path, monkeypatch, model="fable-5")
        # The ``AcpProvider`` wrapper carries no backend; the client it wraps does.
        client.backend = None
        client.client = SimpleNamespace(backend=ACP_BACKEND_CLAUDE)
        slot._patrol_swap = PatrolSwap(
            primary=MAIN,
            candidate=wire,
            session_key=cr.effective_session_key(slot),
            pick_gen=int(getattr(slot, "_model_pick_gen", 0) or 0),
            client_epoch=0,
        )
        client.served_model = wire
        slot.model = "fable-5"  # the owner's pick, committed while a restore was owed
        slot._model_pick_gen = int(getattr(slot, "_model_pick_gen", 0) or 0) + 1
        assert await cr._restore_patrol_model(slot, client, pm.SOURCE_RESTORE, "")
        client.set_model.assert_not_awaited()
        assert slot._patrol_swap is None

    @pytest.mark.asyncio
    async def test_a_later_pick_of_auto_is_not_undone(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import chat_runner as cr
        from kiro_crew.dashboard.chat_turn.patrol_model import PatrolSwap

        state, slot, client, _prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        slot._patrol_swap = PatrolSwap(
            primary=MAIN,
            candidate=PATROL,
            session_key=cr.effective_session_key(slot),
            pick_gen=0,
            client_epoch=0,
        )
        client.served_model = "auto"  # the owner picked Auto while a restore was owed
        assert await cr._restore_patrol_model(slot, client, pm.SOURCE_RESTORE, "")
        client.set_model.assert_not_awaited()
        assert slot._patrol_swap is None

    @pytest.mark.asyncio
    async def test_a_later_kas_auto_pick_seen_only_on_the_wrapped_session_is_kept(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard import chat_runner as cr
        from kiro_crew.dashboard.chat_turn.patrol_model import PatrolSwap

        state, slot, client, _prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        slot._patrol_swap = PatrolSwap(
            primary=MAIN,
            candidate=PATROL,
            session_key=cr.effective_session_key(slot),
            pick_gen=0,
            client_epoch=0,
        )
        client.served_model = ""  # the provider filters auto out
        client.client.served_model = "auto"
        assert await cr._restore_patrol_model(slot, client, pm.SOURCE_RESTORE, "")
        client.set_model.assert_not_awaited()
        assert slot._patrol_swap is None

    @pytest.mark.asyncio
    async def test_a_sibling_tab_on_the_same_session_retries_the_restore(
        self, tmp_path, monkeypatch
    ):
        """The record lives on the session's shared host too, so a turn from another
        tab driving the same session restores the chat's model first."""
        from kiro_crew.dashboard import chat_runner as cr
        from kiro_crew.dashboard.chat_turn.patrol_model import PatrolSwap

        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        record = PatrolSwap(
            primary=MAIN,
            candidate=PATROL,
            session_key=cr.effective_session_key(slot),
            pick_gen=0,
            client_epoch=0,
        )
        sibling = state.get_or_create_slot("s2")
        cr._set_swap(sibling, client, record)  # the other tab's failed restore
        sibling._patrol_swap = record
        client.served_model = PATROL
        assert slot._patrol_swap is None
        assert cr._swap_of(slot, client) is record
        monkeypatch.setattr(cr, "effective_session_key", lambda _slot: record.session_key)
        assert await cr._restore_patrol_model(slot, client, pm.SOURCE_RESTORE, "")
        assert [c.args[0] for c in client.set_model.await_args_list] == [MAIN]
        assert cr._swap_of(slot, client) is None

    @pytest.mark.asyncio
    async def test_a_refused_restore_keeps_the_record(self, tmp_path, monkeypatch):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)

        def _apply(model_id: str) -> None:
            if model_id == MAIN:
                client.model_pin_refused = MAIN  # declined without raising
                return
            client.served_model = model_id

        client.model_pin_refused = ""
        client.set_model = AsyncMock(side_effect=_apply)
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert slot._patrol_swap is not None

    @pytest.mark.asyncio
    async def test_a_failed_restore_reruns_once_under_the_patrol_check(self, tmp_path, monkeypatch):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)

        def _apply(model_id: str) -> None:
            if model_id == MAIN:
                raise RuntimeError("primary refused")
            client.served_model = model_id

        client.set_model = AsyncMock(side_effect=_apply)
        real_stream = client.stream

        async def _stream(msg):
            async for event in real_stream(msg):
                record = pm.active(slot.key)
                if record is not None:
                    record.handoff = "work_ledger_record create"
                yield event

        client.stream = _stream
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert slot.task is not None
        await slot.task
        assert len(prompts) == 2, "the wake runs again once"
        assert prompts[1][0] == PATROL and prompts[1][2] is True, "and only under the check"
        assert not slot._queue, "a rerun that hands off again is not queued a third time"
        # A person's next turn is still on the patrol model, so it runs under the check.
        await _run_chat(state, slot, "what is the status?")
        assert prompts[-1][0] == PATROL and prompts[-1][2] is True

    @pytest.mark.asyncio
    async def test_a_refusal_retry_off_the_patrol_model_restores_to_the_chats_model(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard import chat_runner as cr
        from kiro_crew.dashboard.chat_turn.patrol_model import PatrolSwap

        state, slot, client, _prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        slot._patrol_swap = PatrolSwap(
            primary=MAIN,
            candidate=PATROL,
            session_key=cr.effective_session_key(slot),
            pick_gen=int(getattr(slot, "_model_pick_gen", 0) or 0),
            client_epoch=0,
        )
        client.served_model = "refusal-test"
        slot._refusal_fallback_primary = PATROL
        assert await cr._restore_patrol_model(slot, client, pm.SOURCE_RESTORE, "")
        assert slot._refusal_fallback_primary == MAIN
        assert slot._patrol_swap is None
        client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_switch_that_refuses_the_id_keeps_the_chats_model(self, tmp_path, monkeypatch):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)

        def _refuse_patrol(model_id: str) -> None:
            if model_id == PATROL:
                raise RuntimeError("unknown model")
            client.served_model = model_id

        client.set_model = AsyncMock(side_effect=_refuse_patrol)
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert prompts[0][0] == MAIN, "a raising switch leaves the chat's model serving"
        assert prompts[0][2] is True, "but the turn runs under the check, as it may have moved"
        assert slot._patrol_swap is None, "and the settle restored the chat's model"

    @pytest.mark.asyncio
    async def test_a_switch_declined_without_raising_keeps_the_chats_model(
        self, tmp_path, monkeypatch
    ):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)

        def _decline(model_id: str) -> None:
            client.model_pin_refused = model_id

        client.model_pin_refused = ""
        client.set_model = AsyncMock(side_effect=_decline)
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert prompts[0][0] == MAIN and prompts[0][2] is False
        assert slot._patrol_swap is None

    @pytest.mark.asyncio
    async def test_a_model_the_list_does_not_serve_keeps_the_chats_model(
        self, tmp_path, monkeypatch
    ):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        client.available_models = MagicMock(
            return_value=[{"modelId": MAIN}, {"modelId": "other-model"}]
        )
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        client.set_model.assert_not_awaited()
        assert prompts[0][0] == MAIN

    @pytest.mark.asyncio
    async def test_a_bare_codex_id_folds_on_the_backend_the_wrapped_client_names(
        self, tmp_path, monkeypatch
    ):
        """The ``AcpProvider`` wrapper carries no backend; Codex's pair-id fold needs it."""
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        client.backend = None
        client.client = SimpleNamespace(backend="codex")
        client.available_models = MagicMock(
            return_value=[{"modelId": f"{MAIN}[medium]"}, {"modelId": f"{PATROL}[medium]"}]
        )
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert prompts[0][0] == PATROL
        assert client.set_model.await_args_list[0].args[0] == PATROL

    @pytest.mark.asyncio
    async def test_a_kas_session_on_auto_switches_when_its_select_lists_auto(
        self, tmp_path, monkeypatch
    ):
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        client.served_model = "auto"
        client.client.kas_auto_judged_ids = ["auto", MAIN, PATROL]
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert prompts[0][0] == PATROL
        assert [c.args[0] for c in client.set_model.await_args_list] == [PATROL, "auto"]

    def test_the_rerun_keeps_the_wakes_own_provenance(self):
        from kiro_crew.dashboard import chat_runner as cr
        from kiro_crew.dashboard.session_directive_apply import (
            REFUSAL_SELF_WAKE_META_KEY,
            REFUSAL_WAKE_LOOP_ID_META_KEY,
        )

        wake = SimpleNamespace(_directive_self_wake=True, _directive_loop_id="loop-1")
        assert cr._wake_provenance(wake) == {
            REFUSAL_SELF_WAKE_META_KEY: True,
            REFUSAL_WAKE_LOOP_ID_META_KEY: "loop-1",
        }
        assert cr._wake_provenance(SimpleNamespace(_directive_self_wake=False)) is None

    @pytest.mark.asyncio
    async def test_a_switch_that_fails_part_way_runs_guarded_and_is_restored(
        self, tmp_path, monkeypatch
    ):
        """A Codex pair id writes the model, then the effort: the effort can fail
        after the model moved while the provider still reports the chat's model."""
        state, slot, client, prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        moved: list[str] = []

        def _partial(model_id: str) -> None:
            moved.append(model_id)
            if model_id == PATROL:
                raise RuntimeError("effort write timed out")

        client.set_model = AsyncMock(side_effect=_partial)
        from kiro_crew.dashboard.chat import _run_chat

        await _run_chat(state, slot, _wake(_DONE), _directive_user_origin=False, _patrol_wake=True)
        assert prompts[0][2] is True, "the turn runs under the patrol check"
        assert moved == [PATROL, MAIN], "and the settle sends the chat's model back"
        assert slot._patrol_swap is None

    def test_a_stale_tab_copy_never_outranks_the_sessions_record(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import chat_runner as cr
        from kiro_crew.dashboard.chat_turn.patrol_model import PatrolSwap

        state, slot, client, _prompts = _setup(tmp_path, monkeypatch, model=PATROL)
        old = PatrolSwap("old-main", PATROL, "k", 0, 0)
        current = PatrolSwap("new-main", PATROL, "k", 1, 0)
        slot._patrol_swap = old  # tab A's copy from a restore that failed earlier
        sibling = state.get_or_create_slot("s2")
        cr._set_swap(sibling, client, current)  # tab B's newer swap on the same session
        assert cr._swap_of(slot, client) is current
        cr._set_swap(sibling, client, None)  # tab B restored
        assert cr._swap_of(slot, client) is None


class TestSteerIntoAPatrolTurn:
    @pytest.mark.asyncio
    async def test_a_steer_queues_instead(self):
        from kiro_crew.dashboard import chat_delivery

        slot = MagicMock()
        slot.key = "chat-c"
        slot.task = MagicMock()
        slot.task.done = MagicMock(return_value=False)
        slot._stop_generation = 0
        slot._kas_observing = False
        slot._compact_command_turn = False
        slot._pending_steers = []
        slot._steer_delivery_ids = {}
        client = MagicMock()
        client.supports_steer = True
        client.steer_needs_loss_recovery = False
        slot._acp_client = client
        record = pm.begin(["chat-c"], PATROL)
        try:
            with (
                patch.object(chat_delivery, "_engine_has_no_prompt", return_value=False),
                patch("kiro_crew.dashboard.steer_retract.wait_for_clear", AsyncMock()),
            ):
                outcome = await chat_delivery.steer_into_running_turn(
                    MagicMock(), slot, "a person's words", user_origin=False
                )
        finally:
            pm.end(record)
        assert outcome == chat_delivery.STEER_UNAVAILABLE


class TestSettingCard:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("key", "accepted"), [("patrol", True), ("background", False)])
    async def test_a_bare_codex_id_is_judged_by_the_fold_the_swap_uses(
        self, tmp_path, monkeypatch, key, accepted
    ):
        """The patrol swap folds a bare Codex id onto its ``[effort]`` row, so its
        setting accepts it; a role pin that reaches the wire with no fold still refuses."""
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from dashboard_owner_helpers import as_owner

        from kiro_crew.dashboard.handlers import (
            api_kirocrew_config_patch,
            core,
            core_config_models,
        )

        path = tmp_path / "config.json"
        path.write_text(json.dumps({"default_agent": "kirocrew"}), encoding="utf-8")
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: path)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._model_rejected_reason",
            lambda _v, provider=None: None,
        )
        monkeypatch.setattr(
            core_config_models,
            "_active_advertised_ids",
            lambda request, backend=None: [f"{PATROL}[medium]", f"{PATROL}[high]"],
        )
        monkeypatch.setattr(core, "_active_provider_and_pin_backend", lambda: ("", "codex"))
        monkeypatch.setattr(core, "_revalidate_role_pin_evidence", AsyncMock(return_value=None))
        app = web.Application()
        app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
        async with TestClient(TestServer(as_owner(app))) as client:
            resp = await client.patch(
                "/api/config/kirocrew",
                json={"path": f"agent.role_models.{key}", "value": PATROL},
            )
            assert (resp.status == 200) is accepted, await resp.text()
