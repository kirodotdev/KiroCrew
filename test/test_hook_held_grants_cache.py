"""``hook_held_grants`` keeps its answer by the rules and candidates, and the kept
answer is the one a fresh match gives."""

from __future__ import annotations

import itertools

import pytest

from kiro_crew.acp import batch_guard
from kiro_crew.acp import fabric_kas_hook_coverage as memo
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
    _floor_monkeypatch.setattr(memo, "_HELD_GRANTS", {})


@pytest.fixture
def fabric(request):
    """The answer is kept only with the runtime fabric on; main keeps none."""
    request.getfixturevalue("runtime_fabric_on")


def test_the_kept_answer_equals_a_fresh_match(fabric, monkeypatch):
    for before, after in _policies():
        memo._HELD_GRANTS.clear()
        fresh = cov.hook_held_grants(before, after, mcp_tool_names=_names)
        kept = cov.hook_held_grants(before, after, mcp_tool_names=_names)
        assert kept == fresh


def test_a_second_ask_matches_nothing_again(fabric, monkeypatch):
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


def test_a_changed_rule_is_matched_afresh(fabric):
    before = {"rules": [{"capability": "mcp", "effect": "allow", "match": ["git/*"]}]}
    after = {"rules": list(before["rules"])}
    assert cov.hook_held_grants(before, after, mcp_tool_names=_names) == []
    after["rules"].append({"capability": "mcp", "effect": "ask", "match": ["git/push"]})
    assert cov.hook_held_grants(before, after, mcp_tool_names=_names) == ["@git/push"]


def test_off_nothing_is_kept_and_each_ask_matches_afresh(monkeypatch):
    """Off, as on main, the answer is matched on every call and nothing is stored."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    before, after = next(iter(_policies()))
    first = cov.hook_held_grants(before, after, mcp_tool_names=_names)
    assert memo._HELD_GRANTS == {}
    calls = {"n": 0}
    real = batch_guard._auto_approved

    def counted(rules, resource):
        calls["n"] += 1
        return real(rules, resource)

    monkeypatch.setattr(batch_guard, "_auto_approved", counted)
    assert cov.hook_held_grants(before, after, mcp_tool_names=_names) == first
    assert calls["n"] > 0


class _EvictedMeanwhile(dict):
    """A full table whose oldest key another start evicts just as this one reads it:
    the interleaving of two worker threads evicting at once, made deterministic."""

    def __iter__(self):
        first = next(super().__iter__())
        super().__delitem__(first)
        return iter([first])


def test_on_an_eviction_raced_by_another_start_still_answers(fabric, _floor_monkeypatch):
    full = _EvictedMeanwhile({("x", "y", (str(i),)): () for i in range(memo._HELD_GRANTS_MAX)})
    _floor_monkeypatch.setattr(memo, "_HELD_GRANTS", full)
    before = {"rules": [{"capability": "mcp", "effect": "allow", "match": ["git/*"]}]}
    after = {
        "rules": [*before["rules"], {"capability": "mcp", "effect": "ask", "match": ["git/push"]}]
    }
    assert cov.hook_held_grants(before, after, mcp_tool_names=_names) == ["@git/push"]
    assert len(full) <= memo._HELD_GRANTS_MAX


class _RacedOnce(dict):
    """A full table where, once, another start evicts the oldest key and stores its
    own just as this one reads it: the eviction this start meant is already done,
    and the table is full again."""

    raced = False

    def __iter__(self):
        if not self.raced:
            self.raced = True
            first = next(super().__iter__())
            super().__delitem__(first)
            super().__setitem__(("x", "y", ("other",)), ())
            return iter([first])
        return super().__iter__()


def test_on_a_lost_eviction_race_the_table_stays_within_its_cap(fabric, _floor_monkeypatch):
    """A start that loses the race evicts again before it stores its key: storing it
    anyway leaves the table one row past the cap, and each later insert evicts only
    one, so it would stay over the cap for the gateway's life."""
    full = _RacedOnce({("x", "y", (str(i),)): () for i in range(memo._HELD_GRANTS_MAX)})
    _floor_monkeypatch.setattr(memo, "_HELD_GRANTS", full)
    for tool in ("push", "commit"):
        before = {"rules": [{"capability": "mcp", "effect": "allow", "match": ["git/*"]}]}
        held = {"capability": "mcp", "effect": "ask", "match": [f"git/{tool}"]}
        after = {"rules": [*before["rules"], held]}
        assert cov.hook_held_grants(before, after, mcp_tool_names=_names) == [f"@git/{tool}"]
        assert len(full) <= memo._HELD_GRANTS_MAX


def _allow_server_then_hold(resource: str) -> tuple[dict, dict]:
    server = resource.partition("/")[0]
    before = {"rules": [{"capability": "mcp", "effect": "allow", "match": [f"{server}/*"]}]}
    held = {"capability": "mcp", "effect": "ask", "match": [resource]}
    return before, {"rules": [*before["rules"], held]}


def test_a_large_catalog_costs_a_kept_row_no_more_than_a_small_one(fabric):
    before, after = _allow_server_then_hold("big/t0")
    names = [f"t{i}" for i in range(5_000)]
    first = memo.held_grants(before["rules"], after["rules"], {f"big/{n}" for n in names})
    assert first == ["@big/t0"] and len(memo._HELD_GRANTS) == 1
    assert len(repr(memo._HELD_GRANTS)) < 1_000


def test_an_answer_past_the_bound_is_given_whole_and_not_kept(fabric):
    before, after = _allow_server_then_hold("big/*")
    candidates = {f"big/{i:05d}{'t' * 100}" for i in range(2_000)}
    got = memo.held_grants(before["rules"], after["rules"], candidates)
    assert got == sorted(f"@{c}" for c in candidates)
    assert memo._HELD_GRANTS == {}


class _EvictedAfterTheLook(dict):
    """The row a look finds is evicted by another start before it is read."""

    def __contains__(self, key):
        found = super().__contains__(key)
        self.clear()
        return found


def test_a_row_evicted_between_the_look_and_the_read_is_matched_afresh(fabric, _floor_monkeypatch):
    before, after = _allow_server_then_hold("git/push")
    cov.hook_held_grants(before, after, mcp_tool_names=_names)
    _floor_monkeypatch.setattr(memo, "_HELD_GRANTS", _EvictedAfterTheLook(memo._HELD_GRANTS))
    candidates = {f"{s}/{t}" for s, ts in TOOLS.items() for t in ts}
    assert memo.held_grants(before["rules"], after["rules"], candidates) == ["@git/push"]
