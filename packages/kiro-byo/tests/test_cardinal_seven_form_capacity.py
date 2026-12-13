"""Capacity is a ceiling, not a target; all seven shipped policies share it."""
from dataclasses import replace
import pytest
from kiro_byo.cardinal import mode_router as router
from test_121_seven_form_interactions import _packs, _config

FORMS = [(p, f.id) for p, pack in _packs().items() for f in pack.policies]


def decision(monkeypatch, pack, form):
    packs = _packs()
    monkeypatch.setattr(router, 'get_policy_pack', packs.get)
    result = router.route_model(_config(), pack=pack, policy=form,
        prompt='全面审计项目代码、对比多种方案并独立验证风险。', history=[], has_image=False,
        tools_required=True, tools_available=True, use_runtime_evidence=False)
    assert result is not None
    return replace(result, signals=replace(result.signals, complexity=.99, breadth=.99,
        parallelizability=.99, risk=.99, verification_value=.99, tool_intensity=.9,
        write_intensity=0, reasoning_effort='high'))


@pytest.mark.parametrize('pack,form', FORMS)
def test_worker_batch_does_not_fill_capacity_with_duplicate_deployments(monkeypatch, pack, form):
    route = decision(monkeypatch, pack, form)
    rows = router.route_collaboration_group(_config(), route.execution_intent, route.signals,
        leader_provider=route.provider, leader_model=route.model, count=4, use_runtime_evidence=False)
    assert len(rows) == 1
    assert rows[0].model.model_id != route.model.model_id


@pytest.mark.parametrize('pack,form', FORMS)
def test_review_and_worker_fit_shared_agent_ceiling(monkeypatch, pack, form):
    route = decision(monkeypatch, pack, form)
    orch = replace(route.execution_intent.orchestration, max_agents=2, max_parallel=2, worker_mode='always')
    route = replace(route, execution_intent=replace(route.execution_intent, orchestration=orch))
    plan = router.build_execution_plan(route)
    assert plan.post_stage is not None
    assert not plan.workers
    assert plan.topology == 'lead-review'
    assert len(plan.agents) == plan.max_agents == 2


def test_explicit_single_agent_budget_disables_secondary(monkeypatch):
    route = decision(monkeypatch, 'tiga', 'glitter')
    route = replace(route, execution_intent=replace(route.execution_intent,
        orchestration=replace(route.execution_intent.orchestration, max_agents=1, max_parallel=1)))
    plan = router.build_execution_plan(route)
    assert plan.post_stage is None and len(plan.agents) == 1
    assert plan.topology == 'single'


@pytest.mark.parametrize('pack,form', [('tiga','glitter'), ('dyna','miracle')])
def test_parallel_width_grows_with_task_shape_not_just_policy_ceiling(monkeypatch, pack, form):
    route = decision(monkeypatch, pack, form)
    narrow = replace(route, signals=replace(route.signals, breadth=.59, parallelizability=.63))
    broad = replace(route, signals=replace(route.signals, breadth=.95, parallelizability=.95))
    assert len(router.build_execution_plan(narrow).workers) == 2
    assert len(router.build_execution_plan(broad).workers) == 4
