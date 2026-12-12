"""``hook_held_grants`` keeps its answer by the rules and candidates, and the kept
answer is the one a fresh match gives."""

from __future__ import annotations

import itertools

import pytest

from kiro_crew.acp import batch_guard
from kiro_crew.acp import kas_hook_coverage as cov

TOOLS = {"git": ["status", "commit", "push"], "fetch": ["fetch"], "time": ["now"]}


def _names(server):
    return TOOLS.get(server, [])


def _policies():
    allows = [
        {"capability": "mcp", "effect": "allow", "match": ["git/*"]},
        {"capability": "mcp", "effect": "allow", "match": ["fetch/fetch", "time/*"]},
        {"capability": "all", "effect": "allow", "match": ["*"]},
    ]
    holds = [
        {"capability": "mcp", "effect": "ask", "match": ["git/push"]},
        {"capability": "mcp", "effect": "deny", "match": ["time/now"]},
        {"capability": "mcp", "effect": "ask", "match": ["git/*"]},
    ]
    for n_allow, n_hold in itertools.product(range(1, 4), range(0, 4)):
        for allow in itertools.combinations(allows, n_allow):
            for hold in itertools.combinations(holds, n_hold):
                before = {"rules": list(allow)}
                after = {"rules": list(allow) + list(hold)}
                yield before, after


@pytest.fixture(autouse=True)
def _fresh(_floor_monkeypatch):
    _floor_monkeypatch.setattr(cov, "_HELD_GRANTS", {})


def test_the_kept_answer_equals_a_fresh_match(monkeypatch):
    for before, after in _policies():
        cov._HELD_GRANTS.clear()
        fresh = cov.hook_held_grants(before, after, mcp_tool_names=_names)
        kept = cov.hook_held_grants(before, after, mcp_tool_names=_names)
        assert kept == fresh


def test_a_second_ask_matches_nothing_again(monkeypatch):
    before, after = next(iter(_policies()))
    cov.hook_held_grants(before, after, mcp_tool_names=_names)
    calls = {"n": 0}
    real = batch_guard._auto_approved

    def counted(rules, resource):
        calls["n"] += 1
        return real(rules, resource)

    monkeypatch.setattr(batch_guard, "_auto_approved", counted)
    cov.hook_held_grants(before, after, mcp_tool_names=_names)
    assert calls["n"] == 0


def test_a_changed_rule_is_matched_afresh():
    before = {"rules": [{"capability": "mcp", "effect": "allow", "match": ["git/*"]}]}
    after = {"rules": list(before["rules"])}
    assert cov.hook_held_grants(before, after, mcp_tool_names=_names) == []
    after["rules"].append({"capability": "mcp", "effect": "ask", "match": ["git/push"]})
    assert cov.hook_held_grants(before, after, mcp_tool_names=_names) == ["@git/push"]
