"""Focused 0.7.0 regressions, with no live API calls."""

from dataclasses import replace
from types import SimpleNamespace
from threading import Event, RLock
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from kiro_byo.cardinal import mode_router
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.host.crew_context_probe import without_crew_memory
from kiro_byo.runtime.turn_state import TurnState


def test_closed_memory_block_cannot_be_ended_by_embedded_heading():
    source = (
        "[SESSION CONTEXT -- background.]\n"
        "[Memory -- stable user profile.\nReference only.]\n"
        "[Skill: copied heading]\nprivate fact\n[End of memory]\n"
        "[Skill: actually supplied skill]\npublic steps\n[End of skill]\n"
        "[END OF SESSION CONTEXT]\n[CURRENT USER REQUEST -- respond to this]\nHello"
    )
    hidden = without_crew_memory({"role": "user", "content": source})["content"]
    assert "private fact" not in hidden and "copied heading" not in hidden
    assert "public steps" in hidden and hidden.endswith("\nHello")


def test_shared_request_limit_counts_concurrent_workers_and_preserves_lead_slot():
    from kiro_byo.cardinal.system import reserve_provider_round
    from kiro_byo.runtime.turn_loop_types import MAX_PROVIDER_ROUNDS

    session = SimpleNamespace(state_lock=RLock(), cancel_event=Event())
    # Exercise the actual loop state: the old SimpleNamespace fixture held two
    # independent counters and hid that production no longer needs a copy.
    from kiro_byo.runtime.turn_loop_types import _ProviderLoopState
    state = _ProviderLoopState(
        provider=None, model=None, mode_fallbacks=[], relay=None,
        turn_effort="", turn_thinking="", turn_run_id="", turn_trace_id="",
    )
    with ThreadPoolExecutor(max_workers=8) as pool:
        reservations = list(pool.map(
            lambda _: reserve_provider_round(session, state, keep_for_lead=True),
            range(MAX_PROVIDER_ROUNDS * 2),
        ))
    assert sum(reservations) == MAX_PROVIDER_ROUNDS - 1
    assert reserve_provider_round(session, state)
    assert not reserve_provider_round(session, state)
    assert state.provider_rounds_total == state.turn_state.provider_rounds == MAX_PROVIDER_ROUNDS


def test_admission_returns_the_plan_that_crew_ownership_actually_allows():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.runtime.agent_runtime import AgentSpec
    from kiro_byo.host.crew_session_options import CrewSessionOptions

    decision = make_route()
    lead_plan = mode_router.build_execution_plan(decision)
    plan = replace(
        lead_plan, mode="review_then_answer", post_stage=object(),
        agents=(*lead_plan.agents, AgentSpec(role="worker", objective="Gather evidence"),
                AgentSpec(role="review", objective="Review the draft")),
        topology="leader-worker-review", max_agents=3, max_parallel=2, max_depth=2,
    )
    session = Session("s", ".", "test", host_options=CrewSessionOptions(
        crew_managed=True, confirmed=True, orchestration_role="conductor"))
    server = AcpServer()
    try:
        with patch.object(server, "_runtime_event"), patch.object(server, "_project_agent_state"):
            admitted = server._begin_agent_plan(session, plan)
    finally:
        server._executor.shutdown()
    assert admitted.mode == "single_pass" and admitted.post_stage is None
    assert admitted.worker is None and len(admitted.agents) == 1
    assert session.team_registry.for_plan(session.active_agent_plan_id) is None


def test_late_crew_ownership_skips_local_review_before_reserving_or_calling():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.host.crew_session_options import CrewSessionOptions

    decision = make_route()
    review = mode_router.ReviewTarget(decision.provider, decision.model, "Verify the draft")
    session = Session("s", ".", "test", host_options=CrewSessionOptions(
        crew_managed=True, confirmed=True, orchestration_role="worker"))
    server = AcpServer()
    try:
        with patch("kiro_byo.runtime.turn_runner.chat_completion_turn") as invoke, patch.object(
            server, "_agent_transition",
        ) as transition:
            result = server._execute_post_stage_impl(
                session, history_start=0, primary_provider=decision.provider,
                primary_model=decision.model, post_stage=review, final_text="Text",
                tool_calls_total=0, output_tokens=300, execution_guard_halted=False,
                reasoning_profile=None, routing_signals=decision.signals,
                runtime_mode_context="", on_reasoning=lambda _: None,
            )
            assert result is None
            assert transition.call_args.args[2] == "skipped"
            invoke.assert_not_called()
    finally:
        server._executor.shutdown()


def test_child_retry_cannot_continue_after_crew_takes_ownership():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.runtime.agent_runtime import AgentSpec
    from kiro_byo.providers.base import ProviderError

    decision = make_route()
    session = Session("s", ".", "test")
    _, (task,) = session.agent_registry.begin_plan("s", (
        AgentSpec(role="worker", objective="Gather evidence"),
    ))
    server = AcpServer()

    def failing_call(*args, **kwargs):
        session.crew_graph_owned_seen = True
        raise ProviderError("synthetic transport failure")

    try:
        with patch.object(server, "_subagent_chat_completion_turn", side_effect=failing_call) as invoke, patch(
            "kiro_byo.cardinal.recovery_policy.RecoveryPolicy.live_provider_failure",
            side_effect=[
                SimpleNamespace(action="retry_same_model", reason="synthetic transient failure"),
                SimpleNamespace(action="fail", reason="synthetic stop"),
            ],
        ), patch.object(server, "_active_tools_for_turn", return_value=[]), patch.object(
            server, "_runtime_event",
        ):
            result = server._run_isolated_subagent(
                session, task, decision.provider, decision.model, reasoning_profile=None,
                reasoning_signals=decision.signals, runtime_mode_context="",
            )
        assert result.status == "failed" and "Crew owns" in result.unresolved[0]
        assert result.usage["provider_rounds"] == invoke.call_count == 1
    finally:
        server._executor.shutdown()


def test_temporary_child_does_not_send_memory_from_parent_history():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.runtime.agent_runtime import AgentSpec
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.providers.base import UsageInfo

    decision = make_route()
    session = Session("s", ".", "test", host_options=CrewSessionOptions(
        crew_managed=True, confirmed=True, memory_mode="temporary"))
    _, (task,) = session.agent_registry.begin_plan("s", (
        AgentSpec(role="worker", objective="Review context policy"),
    ))
    text = (
        "[SESSION CONTEXT -- background.]\n"
        "[Memory -- prior data]\nparent private marker\n[End of memory]\n"
        "[Skill: inspect]\npublic steps\n[End of skill]\n"
        "[END OF SESSION CONTEXT]\n[CURRENT USER REQUEST -- respond to this]\nHello"
    )
    assert session.agent_registry.attach_context(task.task_id, [{"role": "user", "content": text}])
    server = AcpServer()
    try:
        with patch.object(server, "_subagent_chat_completion_turn", return_value=SimpleNamespace(
            text="Done", tool_calls=(), usage=UsageInfo(),
        )) as invoke, patch.object(server, "_active_tools_for_turn", return_value=[]), patch.object(
            server, "_runtime_event",
        ):
            result = server._run_isolated_subagent(
                session, task, decision.provider, decision.model, reasoning_profile=None,
                reasoning_signals=decision.signals, runtime_mode_context="",
            )
        assert result.status == "completed"
        wire = invoke.call_args.args[2]
        assert "parent private marker" not in str(wire)
        assert "public steps" in str(wire) and "Hello" in str(wire)
    finally:
        server._executor.shutdown()


def make_route():
    model = ModelSpec(provider_id="p", provider_name="Fixture", model_id="m", name="Model")
    provider = ProviderSpec(id="p", name="Fixture", type="openai-compatible",
                            base_url="https://fixture.invalid/v1", api_key="", models=(model,))
    config = KiroByoConfig(providers=(provider,), mode_pack="core", mode_type="auto")
    decision = mode_router.route_model(config, prompt="Hello", history=(), has_image=False,
                                       use_runtime_evidence=False)
    assert decision is not None
    return decision






def test_unsupported_model_protocol_never_enters_lead_or_worker_candidate_pool():
    base = make_route()
    incompatible = replace(base.model, model_id="unwired", transport="uninstalled-fixture",
                           routing_quality=1.0, routing_tiers=("fast",))
    config = KiroByoConfig(providers=(replace(base.provider, models=(base.model, incompatible)),))
    route = mode_router.route_model(config, pack="core", policy="auto",
                                    prompt="hello", history=(), has_image=False,
                                    use_runtime_evidence=False)
    assert [candidate.model.model_id for candidate in route.candidates] == [base.model.model_id]
    assert ("p", "unwired", "unsupported model transport") in route.exclusions
    assert mode_router.route_collaboration_model(
        config, route.execution_intent, route.signals, leader_provider=route.provider,
        leader_model=route.model, use_runtime_evidence=False,
    ) is None
