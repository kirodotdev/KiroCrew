"""Exercise Cardinal from the existing ACP route and planned-worker entrances."""
from dataclasses import replace
from pathlib import Path
import runpy
from unittest.mock import patch

import pytest

from kiro_byo.cardinal import mode_router
from kiro_byo import specialist_router
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.adaptive_routing import AdaptiveRoutingSnapshot
from kiro_byo.runtime.agent_runtime import AgentResult, AgentSpec
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.session.session_events import append_message


def provider(name, *, context_window=8192, quality=0.5):
    model = ModelSpec(
        provider_id=name, provider_name=name, model_id="chat", name="Fixture",
        context_window=context_window, routing_quality=quality, routing_tiers=("fast",),
    )
    return ProviderSpec(
        id=name, name=name, type="openai-compatible",
        base_url=f"https://{name}.invalid/v1", api_key="", models=(model,),
    )


@pytest.mark.parametrize("historical", [True, False], ids=["history", "current-request"])
def test_withheld_crew_memory_cannot_exclude_the_only_eligible_type_model(historical):
    config = KiroByoConfig(providers=(provider("lead"),), mode_pack="core", mode_type="auto")
    session = Session("s", ".", "fixture", host_options=CrewSessionOptions(
        crew_managed=True, confirmed=True, memory_mode="temporary",
    ))
    opening = (
        "[SESSION CONTEXT -- background.]\n"
        "[USER PROFILE]\n" + ("withheld private fixture " * 3000) + "\n[End of user profile]\n"
        "[Skill: workflow]\npublic workflow\n[End of skill]\n"
        "[END OF SESSION CONTEXT]\n"
        "[CURRENT USER REQUEST -- respond to this]\nEarlier request"
    )
    prompt = "Hello" if historical else opening
    if historical:
        append_message(session, {"role": "user", "content": opening})
    server = AcpServer()
    try:
        with patch.object(server, "_active_tools_for_turn", return_value=[]), patch.object(
            server, "_runtime_event",
        ), patch.object(server, "error") as error, patch.object(server, "emit_runtime_error"), patch(
            "kiro_byo.cardinal.mode_router.current_snapshot",
            side_effect=AssertionError("temporary session read adaptive evidence"),
        ), patch("kiro_byo.secure_http.open_request", side_effect=AssertionError("routing billed a provider")):
            route = server._select_type_prompt_route(
                1, "s", session, config, prompt, False,
                {"kind": "type", "source": "fixture"}, "auto",
            )
        assert route is not None
        assert route.provider.id == "lead"
        assert route.routing_signals.estimated_input_tokens < 200
        assert session.messages == ([{"role": "user", "content": opening}] if historical else [])
        error.assert_not_called()
    finally:
        server._executor.shutdown()


def test_planned_worker_batch_reads_one_local_evidence_snapshot_and_keeps_picks():
    lead, first, second = provider("lead"), provider("first", quality=.8), provider("second", quality=.6)
    config = KiroByoConfig(providers=(lead, first, second), mode_pack="core", mode_type="auto")
    lead_config = replace(config, providers=(lead,))
    decision = mode_router.route_model(
        lead_config, prompt="Gather project facts", history=(), has_image=False,
        use_runtime_evidence=False,
    )
    assert decision is not None
    decision = replace(decision, use_runtime_evidence=True)
    session = Session("s", ".", "fixture")
    plan = mode_router.build_execution_plan(decision)
    plan = replace(plan, agents=(
        plan.primary,
        *(AgentSpec(role="worker", name=f"worker-{index}", objective="Gather",
                    tool_policy="read_only") for index in range(3)),
    ), max_agents=4, max_parallel=2)

    def run_child(_session, _task, bound_provider, model, **_kwargs):
        return AgentResult(status="completed", provider_id=bound_provider.id, model_id=model.model_id)

    def evidence(**kwargs):
        return AdaptiveRoutingSnapshot({}, 0, kwargs["task_profile"], 0, kwargs["profile"])

    server = AcpServer()
    try:
        with patch.object(server, "_runtime_event"), patch.object(server, "_project_agent_state"), patch.object(
            server, "_run_isolated_subagent", side_effect=run_child,
        ), patch("kiro_byo.cardinal.mode_router._verified_tools_for_route", return_value=frozenset()), patch(
            "kiro_byo.cardinal.mode_router._route_tier_snapshot", return_value=(lambda *_args: "", None),
        ), patch("kiro_byo.cardinal.mode_router.current_snapshot", side_effect=evidence) as read, patch(
            "kiro_byo.secure_http.open_request", side_effect=AssertionError("worker selection billed a provider"),
        ):
            expected = []
            excluded = {(lead.id, decision.model.model_id)}
            for _ in plan.workers:
                kwargs = {"leader_provider": lead, "leader_model": decision.model}
                row = mode_router.route_collaboration_model(
                    config, decision.execution_intent, decision.signals, excluded_models=excluded, **kwargs,
                )
                if row is None:
                    break  # A remaining slot is capacity, not a duplicate call.
                expected.append(row.provider.id)
                excluded.add((row.provider.id, row.model.model_id))
            assert len(set(expected)) == 2
            read.reset_mock()
            admitted = server._begin_agent_plan(session, plan)
            completed = server._run_parallel_subagents(
                session, admitted, routing_config=config, routing_decision=decision,
                leader_provider=lead, leader_model=decision.model, reasoning_profile=None,
                reasoning_signals=decision.signals, runtime_mode_context="",
            )
            actual = {task.spec.name: result.provider_id for task, result in completed}
            assert actual == {f"worker-{index}": name for index, name in enumerate(expected)}
            assert read.call_count == 1
            skipped = session.agent_registry.tasks_for_role(session.active_agent_plan_id, "worker")[-1]
            assert skipped.status == "skipped"
            assert skipped.result.unresolved == ("no additional eligible worker deployment",)
            team = session.team_registry.for_plan(session.active_agent_plan_id)
            items = [item for item in team.board.values() if item.owner_task_id == skipped.task_id]
            assert items and all(item.status == "cancelled" for item in items)
    finally:
        server._shutdown_agent_runtime(session)
        server._executor.shutdown()


def test_crew_plan_preview_and_durable_admission_record_ownership_once():
    config = KiroByoConfig(providers=(provider("lead"),), mode_pack="core", mode_type="auto")
    session = Session("s", ".", "fixture", host_options=CrewSessionOptions(
        crew_managed=True, confirmed=True, orchestration_role="conductor",
    ))
    decision = mode_router.route_model(
        config, prompt="Hello", history=(), has_image=False, use_runtime_evidence=False,
    )
    assert decision is not None
    server = AcpServer()
    try:
        with patch.object(server, "_runtime_event"), patch.object(server, "_project_agent_state"):
            preview = server._cardinal().plan(session, decision)
            admitted = server._begin_agent_plan(session, preview)
        assert admitted == preview
        assert admitted.post_stage is None and admitted.workers == ()
        assert session.team_registry.for_plan(session.active_agent_plan_id) is None
    finally:
        server._executor.shutdown()


def test_specialist_choice_binds_each_models_protocol_once():
    chat = provider("connection")
    embed = replace(
        chat.models[0], model_id="embed", task_types=("embedding",),
        input_modalities=("text",), output_modalities=("vector",),
        active_profile=(("api_mode", "embedding"),), agent_candidate=False,
    )
    connection = replace(chat, models=(*chat.models, embed))
    config = KiroByoConfig(providers=(connection,))
    with patch.object(
        specialist_router, "specialist_protocol", wraps=specialist_router.specialist_protocol,
    ) as bind, patch("kiro_byo.secure_http.open_request", side_effect=AssertionError("specialist selection billed a provider")):
        selected_provider, selected_model, receipt = specialist_router.choose_task_specialist(
            config, "embedding", model=embed.key,
            required_protocol="openai_embeddings", required_input_modality="text",
        )
    assert selected_provider is connection and selected_model is embed
    assert receipt["execution_protocol"] == "openai_embeddings"
    assert bind.call_count == len(connection.models)


def test_retired_turn_adapter_and_automatic_catalog_refresher_are_not_shipped():
    core = Path(__file__).resolve().parents[1]
    builder = runpy.run_path(str(core / "scripts/build_release.py"))
    files = {file.as_posix() for file in builder["all_files"]()}
    retired = {
        "src/kiro_byo/capability_seams.py",
        "src/kiro_byo/metadata_refresh.py",
    }
    assert files.isdisjoint(retired), files.intersection(retired)


@pytest.mark.parametrize('status,late_control,expected', [('failed','',False), ('cancelled','',False), ('completed','cancel',False), ('completed','crew',False), ('completed','',True)])
def test_only_admitted_completed_worker_findings_enter_lead_history(status, late_control, expected):
    lead, worker = provider('lead'), provider('worker')
    config = KiroByoConfig(providers=(lead, worker), mode_pack='core', mode_type='auto')
    decision = mode_router.route_model(replace(config, providers=(lead,)), prompt='Gather facts', history=(), has_image=False, use_runtime_evidence=False)
    assert decision is not None
    session = Session('s', '.', 'fixture')
    plan = mode_router.build_execution_plan(decision)
    plan = replace(plan, agents=(plan.primary, AgentSpec(role='worker', name='worker', objective='Gather', tool_policy='read_only')), max_agents=2, max_parallel=1)
    server = AcpServer()
    def run_child(*args, **kwargs):
        if late_control == 'cancel':
            session.cancel_event.set()
        elif late_control == 'crew':
            session.crew_graph_owned_seen = True
        return AgentResult(status=status, summary='fixture worker output', usage={'provider_rounds':1})
    try:
        with patch.object(server, '_runtime_event'), patch.object(server, '_project_agent_state'), patch.object(server, '_run_isolated_subagent', side_effect=run_child):
            admitted = server._begin_agent_plan(session, plan)
            completed = server._run_parallel_subagents(session, admitted, routing_config=config, routing_decision=decision, leader_provider=lead, leader_model=decision.model, reasoning_profile=None, reasoning_signals=decision.signals, runtime_mode_context='')
        assert len(completed) == 1
        assert completed[0][1].usage['provider_rounds'] == 1
        assert any('fixture worker output' in str(row) for row in session.messages) == expected
    finally:
        server._shutdown_agent_runtime(session)
        server._executor.shutdown()
