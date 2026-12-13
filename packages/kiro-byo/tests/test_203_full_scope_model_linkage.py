"""Regression guard (block 4): BYO reflects EVERY Crew 0.14 model/effort scope.

The linkage facts module must enumerate each per-task-class role BY KEY -- the
same keys Crew's agent config exposes (background, subagent, and 0.14's
subagent_light and optimizer) -- plus the default/fallback/refusal-fallback
model scopes and the per-role reasoning effort. A scope BYO does not surface
cannot be previewed before a harness switch, so a BYO-incompatible pin on it
would ride silently across the switch.

These assertions pin:
  * the role set equals Crew's authoritative ROLE_MODEL_KEYS (by key, not name);
  * the snapshot carries default_model / fallback_model / refusal_fallback_model;
  * per-role effort is read from Crew's resolve_effort (and the role_efforts map);
  * linkage_change_plan flags a BYO-incompatible pin on ANY role (incl. the two
    0.14 roles), not only background / subagent.

Fully offline: a stub Crew agent stands in for KiroCrewAgentConfig; no provider,
no disk, no Crew import.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_byo.host.crew_linkage import (
    CREW_ROLE_KEYS,
    linkage_change_plan,
    linkage_snapshot,
    role_effort,
    role_resolution,
)


def _agent(**over):
    """A stub shaped like kiro_crew's AgentConfig for the fields linkage reads."""
    role_models = over.pop("role_models", {})
    role_efforts = over.pop("role_efforts", {})
    data = dict(
        acp_backend="kiro-byo",
        member_acp_backend="kiro-byo",
        model="auto",
        fallback_model="auto",
        refusal_fallback_model="",
        role_models=role_models,
        role_efforts=role_efforts,
    )
    data.update(over)
    agent = SimpleNamespace(**data)
    # Crew's resolve_model/resolve_effort are role-pin only (no chat-model inherit).
    agent.resolve_model = lambda role: role_models.get(role) or "auto"
    agent.resolve_effort = lambda role: role_efforts.get(role, "")
    return agent


def test_role_set_matches_crew_0_14_authoritative_keys():
    # Pin the exact 0.14 set so a Crew role addition is caught here, not silently.
    assert CREW_ROLE_KEYS == ("background", "subagent", "subagent_light", "optimizer")


def test_snapshot_enumerates_every_role_by_key():
    snap = linkage_snapshot(_agent())
    assert set(snap["roles"]) == set(CREW_ROLE_KEYS)
    # background / subagent stay top-level for existing readers (routes.py).
    assert snap["background"] is snap["roles"]["background"]
    assert snap["subagent"] is snap["roles"]["subagent"]


def test_snapshot_carries_default_and_both_fallback_scopes():
    snap = linkage_snapshot(_agent(model="auto", fallback_model="auto", refusal_fallback_model=""))
    assert snap["default_model"]["configured_model"] == "auto"
    assert snap["fallback_model"]["configured_model"] == "auto"
    assert snap["refusal_fallback_model"]["configured_model"] == ""
    snap2 = linkage_snapshot(_agent(model="mimo-v2.6-pro", fallback_model="claude-opus-4.8",
                                    refusal_fallback_model="auto"))
    assert snap2["default_model"]["configured_model"] == "mimo-v2.6-pro"
    assert snap2["fallback_model"]["configured_model"] == "claude-opus-4.8"
    assert snap2["refusal_fallback_model"]["configured_model"] == "auto"


@pytest.mark.parametrize("role", CREW_ROLE_KEYS)
def test_per_role_pin_and_effort_are_surfaced(role):
    agent = _agent(role_models={role: "mimo-v2.6-pro"}, role_efforts={role: "high"})
    res = role_resolution(agent, role)
    assert res["configured_model"] == "mimo-v2.6-pro"
    assert res["selection"] == "pinned"
    assert res["configured_effort"] == "high"
    assert res["effort_selection"] == "pinned"
    # An unpinned role inherits on both axes.
    bare = role_resolution(_agent(), role)
    assert bare["selection"] == "inherited" and bare["effort_selection"] == "inherited"


def test_role_effort_falls_back_to_map_without_resolver():
    # A stub lacking resolve_effort still reports its role_efforts pin.
    agent = SimpleNamespace(role_efforts={"subagent_light": "max"})
    assert role_effort(agent, "subagent_light") == "max"
    assert role_effort(SimpleNamespace(), "subagent_light") == ""


_PLAN_KW = dict(
    target_main="kas", member_mode="keep",
    main_backends={"kas", "kiro-byo"}, member_backends={"kas", "kiro-byo"},
    byo_models={"mimo-v2.6-pro", "mimo-v2.6-flash"},
)


@pytest.mark.parametrize("role", CREW_ROLE_KEYS)
def test_change_plan_flags_byo_pin_on_any_role_when_leaving_byo(role):
    # Leaving kiro-byo with a BYO-only model pinned on ANY role is a conflict.
    snap = linkage_snapshot(_agent(role_models={role: "mimo-v2.6-pro"}))
    plan = linkage_change_plan(snap, **_PLAN_KW)
    conflicts = {c["role"]: c["model"] for c in plan["role_model_conflicts"]}
    assert conflicts.get(role) == "mimo-v2.6-pro"
    assert "role_model_conflicts" in plan["warnings"]


def test_change_plan_reports_no_conflict_for_inherited_roles():
    snap = linkage_snapshot(_agent())  # every role "auto"
    plan = linkage_change_plan(snap, **_PLAN_KW)
    assert plan["role_model_conflicts"] == []
    assert "role_model_conflicts" not in plan["warnings"]
