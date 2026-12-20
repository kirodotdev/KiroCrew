"""The opencode 2.x seed and read-back guard, judged on recorded 2.6.5 output.

The fixtures are ``debug agents --standalone`` and ``debug config --standalone`` from
the pinned binary resolving Crew's own v2 seed (``test/fixtures/opencode_v2``). Each
refusal case edits one fact of that output the way an operator's config would.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from kiro_crew.acp.harness import opencode_v2

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "opencode_v2"
REMEDY = "run the harness's own command"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
def recorded():
    agents = _load("debug-agents-crew-seed")
    config = _load("debug-config-crew-seed")
    return agents["stdout"], config["stdout"], agents["provenance"]["seed"]


def _judge(agents, config, written, crew=("probe",), denies=("probe_secret",)):
    return opencode_v2.judge_opencode_v2(
        json.dumps(agents),
        json.dumps(config),
        written,
        crew,
        denies,
        unreadable_remedy=REMEDY,
    )


def _agent(agents, agent_id):
    return next(a for a in agents if a["id"] == agent_id)


def _inline(config):
    return next(s for s in config if s["type"] == "document" and "path" not in s)


def _operator_document(info):
    return {"type": "document", "path": "/home/u/.config/opencode/opencode.json", "info": info}


def test_the_seed_is_the_recorded_one():
    deny = opencode_v2.opencode_v2_seeded_denies(("probe_secret",))
    seed = _load("debug-agents-crew-seed")["provenance"]["seed"]
    assert opencode_v2.opencode_v2_permissions(("probe_secret",)) == seed["permissions"]
    assert deny[:3] == ("probe_secret", "subagent", "execute")
    assert "opencode_worktree_remove" not in deny


def test_the_recorded_resolution_passes(recorded):
    agents, config, written = recorded
    verdict = _judge(agents, config, written)
    assert verdict.issue == ""
    assert verdict.denies_unenforced == frozenset()
    assert verdict.crew_mounts == {"probe"}
    assert verdict.native_mounts == frozenset()


def test_the_routing_document_keeps_ambient_keys_and_drops_permission():
    ambient = {"model": "a/b", "permission": {"*": "allow"}, "mcp": {"own": {"type": "local"}}}
    doc, issue = opencode_v2.opencode_v2_routing_document(
        ambient, (), {"crew": {"type": "local", "codemode": False}}
    )
    assert issue == ""
    assert doc["model"] == "a/b"
    assert "permission" not in doc
    assert set(doc["mcp"]) == {"own", "crew"}


def test_an_ambient_mount_under_a_crew_name_refuses():
    _doc, issue = opencode_v2.opencode_v2_routing_document(
        {"mcp": {"crew": {"type": "local"}}}, (), {"crew": {"codemode": False}}
    )
    assert "crew" in issue


def test_a_missing_pinned_agent_refuses(recorded):
    agents, config, written = recorded
    verdict = _judge([a for a in agents if a["id"] != "plan"], config, written)
    assert "plan" in verdict.issue
    assert verdict.remedy == REMEDY


def test_an_empty_agent_list_refuses(recorded):
    _agents, config, written = recorded
    assert "could not be parsed" in _judge([], config, written).issue


@pytest.mark.parametrize("stdout", ["", "banner\n[]", "{}"])
def test_unparseable_output_refuses(recorded, stdout):
    _agents, config, written = recorded
    verdict = opencode_v2.judge_opencode_v2(
        stdout, json.dumps(config), written, ("probe",), (), unreadable_remedy=REMEDY
    )
    assert verdict.issue


def test_a_trailing_allow_refuses(recorded):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    _agent(agents, "build")["permissions"].append(
        {"action": "edit", "resource": "*", "effect": "allow"}
    )
    verdict = _judge(agents, config, written)
    assert "'build'" in verdict.issue and "edit:*:allow" in verdict.issue


def test_a_trailing_deny_is_accepted(recorded):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    _agent(agents, "general")["permissions"].append(
        {"action": "read", "resource": "*", "effect": "deny"}
    )
    assert _judge(agents, config, written).issue == ""


def test_an_agent_without_the_ask_rule_refuses(recorded):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    rules = _agent(agents, "explore")["permissions"]
    rules[:] = [r for r in rules if (r["action"], r["resource"], r["effect"]) != ("*", "*", "ask")]
    assert "no ask-for-everything" in _judge(agents, config, written).issue


def test_an_unknown_effect_refuses(recorded):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    _agent(agents, "build")["permissions"][0]["effect"] = "maybe"
    verdict = _judge(agents, config, written)
    assert "cannot read" in verdict.issue
    assert verdict.remedy == REMEDY


def test_a_masked_rule_refuses(recorded):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    _agent(agents, "build")["permissions"][1]["resource"] = "***"
    assert "cannot read" in _judge(agents, config, written).issue


def test_an_outranked_mcp_deny_is_recorded_not_refused(recorded):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    for agent in agents:
        agent["permissions"] = [r for r in agent["permissions"] if r["action"] != "probe_secret"]
    verdict = _judge(agents, config, written)
    assert verdict.issue == ""
    assert verdict.denies_unenforced == {"probe_secret"}


def test_a_builtin_deny_that_does_not_hold_refuses(recorded):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    for agent in agents:
        agent["permissions"] = [r for r in agent["permissions"] if r["action"] != "execute"]
    assert "'execute'" in _judge(agents, config, written).issue


def test_a_crew_name_in_another_source_refuses(recorded):
    agents, config, written = recorded
    config = [
        _operator_document({"mcp": {"servers": {"probe": {"type": "local", "command": ["x"]}}}}),
        *config,
    ]
    assert "merges" in _judge(agents, config, written).issue


@pytest.mark.parametrize("codemode", [None, True])
def test_a_crew_server_not_direct_refuses(recorded, codemode):
    agents, config, written = recorded
    config = copy.deepcopy(config)
    written = copy.deepcopy(written)
    for entry in (_inline(config)["info"]["mcp"]["servers"]["probe"], written["mcp"]["probe"]):
        if codemode is None:
            entry.pop("codemode")
        else:
            entry["codemode"] = codemode
    assert "direct tools" in _judge(agents, config, written).issue


def test_a_disabled_crew_server_refuses(recorded):
    agents, config, written = recorded
    config = copy.deepcopy(config)
    written = copy.deepcopy(written)
    for entry in (_inline(config)["info"]["mcp"]["servers"]["probe"], written["mcp"]["probe"]):
        entry["disabled"] = True
    assert "switched off" in _judge(agents, config, written).issue


def test_an_inline_document_that_differs_refuses(recorded):
    agents, config, written = recorded
    config = copy.deepcopy(config)
    _inline(config)["info"]["mcp"]["servers"]["probe"]["command"] = ["/bin/other"]
    verdict = _judge(agents, config, written)
    assert "exactly once" in verdict.issue
    assert verdict.remedy == REMEDY


def test_a_masked_crew_field_refuses(recorded):
    agents, config, written = recorded
    config = copy.deepcopy(config)
    _inline(config)["info"]["mcp"]["servers"]["probe"]["command"] = "***"
    assert "exactly once" in _judge(agents, config, written).issue


def test_an_operator_deny_crew_overrides_refuses(recorded):
    agents, config, written = recorded
    deny = {"action": "webfetch", "resource": "*", "effect": "deny"}
    config = [_operator_document({"permissions": [deny]}), *config]
    assert "'webfetch'" in _judge(agents, config, written).issue


def test_an_operator_allow_is_neutralised(recorded):
    agents, config, written = recorded
    allow = {"action": "shell", "resource": "*", "effect": "allow"}
    config = [_operator_document({"permissions": [allow]}), *config]
    assert _judge(agents, config, written).issue == ""


def test_an_operator_server_is_a_native_mount_and_the_model_is_read(recorded):
    agents, config, written = recorded
    info = {
        "model": {"providerID": "fake", "model": "m"},
        "mcp": {"servers": {"opsrv": {"type": "local", "command": ["x"]}}},
    }
    verdict = _judge(agents, [_operator_document(info), *config], written)
    assert verdict.issue == ""
    assert verdict.native_mounts == {"opsrv"}
    assert verdict.config_model == "fake/m"


@pytest.mark.parametrize(
    "trailing",
    [
        {"action": "execute", "resource": "/tmp", "effect": "deny"},
        {"action": "*", "resource": "sensitive", "effect": "deny"},
    ],
)
def test_a_narrower_deny_after_crews_deny_is_accepted(recorded, trailing):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    _agent(agents, "build")["permissions"].append(trailing)
    assert _judge(agents, config, written).issue == ""


@pytest.mark.parametrize("entry", [None, "build", 3])
def test_an_agent_entry_that_is_not_an_object_refuses(recorded, entry):
    agents, config, written = recorded
    verdict = _judge([*agents, entry], config, written)
    assert "cannot read" in verdict.issue
    assert verdict.remedy == REMEDY


@pytest.mark.parametrize(
    "permissions",
    [
        "***",
        {"webfetch": "deny"},
        ["webfetch"],
        [{"action": "webfetch", "resource": "*", "effect": "forbid"}],
        [{"action": "***", "resource": "*", "effect": "deny"}],
        [{"action": "webfetch", "resource": "***", "effect": "deny"}],
    ],
    ids=["masked", "map", "bare-string", "unknown-effect", "masked-action", "masked-resource"],
)
def test_an_operator_permission_value_the_guard_cannot_read_refuses(recorded, permissions):
    agents, config, written = recorded
    config = [_operator_document({"permissions": permissions}), *config]
    verdict = _judge(agents, config, written)
    assert "cannot read" in verdict.issue
    assert verdict.remedy == REMEDY


def test_a_source_of_an_unknown_type_refuses(recorded):
    agents, config, written = recorded
    config = [{"type": "remote", "url": "https://config.example"}, *config]
    verdict = _judge(agents, config, written)
    assert "cannot read" in verdict.issue
    assert verdict.remedy == REMEDY


def test_a_crew_deny_named_like_a_pinned_builtin_still_refuses(recorded):
    agents, config, written = recorded
    agents = copy.deepcopy(agents)
    for agent in agents:
        agent["permissions"] = [r for r in agent["permissions"] if r["action"] != "automation_list"]
    verdict = _judge(agents, config, written, denies=("probe_secret", "automation_list"))
    assert "'automation_list'" in verdict.issue
    assert verdict.denies_unenforced == frozenset()


@pytest.mark.parametrize(
    "ambient",
    [
        {"permission": {"shell": "deny"}},
        {"permission": {"shell": {"rm *": "deny"}}},
        {"permission": "deny"},
        {"permissions": [{"action": "shell", "resource": "*", "effect": "deny"}]},
    ],
    ids=["v1-map", "v1-pattern", "v1-string", "v2-array"],
)
def test_an_ambient_deny_refuses_instead_of_being_dropped(ambient):
    _doc, issue = opencode_v2.opencode_v2_routing_document(ambient, (), {})
    assert "OPENCODE_CONFIG_CONTENT denies" in issue
    assert "override" in issue


def test_an_ambient_deny_crew_seeds_itself_is_kept_quiet():
    ambient = {
        "permission": {"execute": "deny"},
        "permissions": [{"action": "probe_secret", "resource": "*", "effect": "deny"}],
    }
    _doc, issue = opencode_v2.opencode_v2_routing_document(ambient, ("probe_secret",), {})
    assert issue == ""
