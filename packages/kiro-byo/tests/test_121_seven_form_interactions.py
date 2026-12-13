"""Seven-form routing and budget regressions; synthetic, zero provider API calls."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.cardinal.mode_router import build_execution_plan, route_model
from kiro_byo.policy_packs import PolicyPackError, parse_policy_pack


_ROOT = Path(__file__).resolve().parents[2]


def _packs():
    return {
        name: parse_policy_pack(json.loads((_ROOT / name.capitalize() / "policy.json").read_text(encoding="utf-8")))
        for name in ("tiga", "dyna")
    }


def _config():
    def model(mid, tier, quality, speed):
        return ModelSpec(
            provider_id="local", provider_name="Synthetic", model_id=mid, name=mid,
            task_types=("agent_chat",), input_modalities=("text",), output_modalities=("text",),
            tool_use=True, agent_candidate=True, context_window=131072,
            effort_supported_levels=("low", "medium", "high"), reasoning_supported=True,
            routing_tiers=(tier,), routing_quality=quality,
            routing_speed=speed, routing_economy=1-speed,
        )
    return KiroByoConfig(providers=(ProviderSpec(
        id="local", name="Synthetic", type="openai-compatible",
        base_url="https://no-api.invalid/v1", api_key="",
        models=(model("fast", "fast", 0.6, 0.9), model("strong", "strong", 0.95, 0.5)),
    ),))


@pytest.mark.parametrize("pack,form", [
    ("tiga", "sky"), ("tiga", "multi"), ("tiga", "power"), ("tiga", "glitter"),
    ("dyna", "miracle"), ("dyna", "flash"), ("dyna", "strong"),
])
def test_greeting_stays_single_agent_without_multi_model_probing(monkeypatch, pack, form):
    import kiro_byo.cardinal.mode_router as router
    packs = _packs()
    monkeypatch.setattr(router, "get_policy_pack", lambda ident: packs.get(ident))
    decision = route_model(_config(), pack=pack, policy=form, prompt="你好", history=[], has_image=False,
                           tools_required=False, tools_available=True)
    assert decision is not None
    assert decision.signals.task_profile == "casual"
    plan = build_execution_plan(decision)
    assert len([agent for agent in plan.agents if agent.role == "lead"]) == 1
    assert plan.topology == "single"
    assert plan.post_stage is None
    assert len(plan.agents) == 1


def test_glitter_still_collaborates_on_substantive_high_value_task(monkeypatch):
    import kiro_byo.cardinal.mode_router as router
    monkeypatch.setattr(router, "get_policy_pack", lambda ident: _packs().get(ident))
    decision = route_model(_config(), pack="tiga", policy="glitter",
                           prompt="请全面审计整个代码库的安全风险，并验证修改方案和工具运行结果。",
                           history=[], has_image=False, tools_required=True, tools_available=True,
                           reasoning_effort="high")
    assert decision is not None
    plan = build_execution_plan(decision)
    assert any(agent.role == "worker" for agent in plan.agents)
    assert plan.post_stage is not None
    assert any(agent.role == "review" for agent in plan.agents)
    assert sum(agent.authority == "writer" for agent in plan.agents) == 1
    assert len(plan.agents) <= 6


def test_glitter_does_not_suppress_explicit_deep_thinking(monkeypatch):
    import kiro_byo.cardinal.mode_router as router
    monkeypatch.setattr(router, "get_policy_pack", lambda ident: _packs().get(ident))
    decision = route_model(_config(), pack="tiga", policy="glitter", prompt="你好", history=[],
                           has_image=False, tools_required=False, tools_available=True, reasoning_effort="high")
    assert build_execution_plan(decision).post_stage is not None


def test_new_policy_budget_flag_is_explicit_boolean_only():
    raw = json.loads((_ROOT / "Tiga" / "policy.json").read_text(encoding="utf-8"))
    assert _packs()["tiga"].policy("glitter").execution.orchestration.lightweight_single_pass
    import copy
    invalid = copy.deepcopy(raw)
    invalid["policies"][3]["execution"]["orchestration"]["lightweight_single_pass"] = "false"
    with pytest.raises(PolicyPackError, match="must be a boolean"):
        parse_policy_pack(invalid)


def test_other_six_policies_default_to_unchanged_orchestration_semantics():
    packs = _packs()
    assert sum(bool(row.execution.orchestration.lightweight_single_pass)
               for pack in packs.values() for row in pack.policies) == 1
