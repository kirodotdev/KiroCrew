"""``HARNESS_GUARANTEES``, the pick order and the ``spec_not_bounded`` rules (the app-run tool-enforcement RFC, Phase 1).

A claim rests on committed live captures, a version floor and a re-capture rule
(``docs/request-for-change/rfc-app-run-tool-enforcement.md``, "What the guarantee
rests on"). These tests are the RFC's Phase 1 exit tests: each claim's captures
exist and replay bounded through the Phase 0 script's own parse and judge
functions, its floor equals its captures' lowest engine version, every KAS pin has
a capture, and each ``spec_not_bounded`` rule refuses on its own.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest
from named_cases_helpers import named_cases

from kiro_crew.acp.client_claude_session import (
    CLAUDE_ACP_TESTED_RANGE,
    CLAUDE_ACP_TESTED_VERSION,
)
from kiro_crew.acp.kas_pin import KAS_PIN_MANIFESTS
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_PI,
)
from kiro_crew.mcp_hot_reload import parse_kiro_cli_version
from kiro_crew.providers.mirrors import guarantee_spec, registry
from kiro_crew.providers.mirrors.guarantee_spec import (
    SPEC_NOT_BOUNDED_RULES,
    spec_not_bounded_rules,
)
from kiro_crew.providers.mirrors.registry import (
    HARNESS_GUARANTEES,
    PROJECTIONS,
    ROUTE_BUNDLE,
    ROUTE_DEFAULT,
    ROUTE_RELAY,
    GuaranteeClaim,
    HarnessGuarantee,
    guarantee_claim,
    pick_required_backend,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
FRAMES = REPO_ROOT / "test" / "fixtures" / "acp_frames"
SCRIPT_PATH = REPO_ROOT / "scripts" / "capture_tools_allowlist.py"
CLAUDE_SCRIPT_PATH = REPO_ROOT / "scripts" / "capture_tools_allowlist_claude.py"
CAPTURES = sorted((FRAMES / "kas").glob("tools-allowlist-*-live.jsonl"))
CLAUDE_CAPTURES = sorted((FRAMES / "claude").glob("tools-allowlist-*-live.jsonl"))
CLAUDE_KEY = (ACP_BACKEND_CLAUDE, ROUTE_DEFAULT)
CLAIMS = [
    pytest.param(key, claim, id=f"{key[0]}-{key[1]}-{claim.guarantee.value}")
    for key, claims in HARNESS_GUARANTEES.items()
    for claim in claims
]


def _load_capture_script(path: pathlib.Path = SCRIPT_PATH):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered before exec: ``@dataclass`` resolves annotations through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cap():
    return _load_capture_script()


@pytest.fixture(scope="module")
def ccap(cap):
    """The Claude Code capture script (Phase 3); it reuses the KAS one loaded above."""
    return _load_capture_script(CLAUDE_SCRIPT_PATH)


def _route_header(key: tuple[str, str]) -> str:
    """A capture header's route: ``<backend>-<route>``, ``default`` for the empty route."""
    return f"{key[0]}-{key[1] or 'default'}"


def _read(path: pathlib.Path) -> tuple[dict, list[dict]]:
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return lines[0]["_meta"], lines[1:]


def _fixture_spec(cap, meta: dict) -> dict:
    """The probe spec the capture was taken with, rebuilt from its variant."""
    if meta.get("backend") == ACP_BACKEND_CLAUDE:
        ccap = _load_capture_script(CLAUDE_SCRIPT_PATH)
        return ccap.build_spec(ccap.variant_named(meta["variant"]))
    return cap.build_spec(cap.variant_named(meta["variant"]), None)


def _replay(cap, meta: dict, frames: list[dict]):
    if meta.get("backend") == ACP_BACKEND_CLAUDE:
        return _load_capture_script(CLAUDE_SCRIPT_PATH).replay(meta, frames)
    offered = cap.offered_after_activation(frames)
    return cap.judge(
        meta["projected"], meta["sent"], offered, cap.tool_calls(frames), meta["sent"]["mcpServers"]
    )


def _version(meta: dict) -> tuple[int, int, int]:
    parsed = parse_kiro_cli_version(str(meta.get("agent_version") or ""))
    assert parsed is not None, f"capture header agent_version does not parse: {meta!r}"
    return parsed


# ── the table ───────────────────────────────────────────────────────────────────


def test_the_claims_are_kas_bundle_then_claude_code_for_tools_allowlist():
    """KAS first: the pick takes the registry's order when the owner's harness does not
    qualify."""
    assert list(HARNESS_GUARANTEES) == [(ACP_BACKEND_KAS, ROUTE_BUNDLE), CLAUDE_KEY]
    for key in HARNESS_GUARANTEES:
        (claim,) = HARNESS_GUARANTEES[key]
        assert claim.guarantee is HarnessGuarantee.TOOLS_ALLOWLIST


@pytest.mark.parametrize("route", [ROUTE_BUNDLE, ROUTE_RELAY, ROUTE_DEFAULT])
def test_no_other_harness_or_route_claims_anything(route):
    for backend in PROJECTIONS:
        if (backend, route) in HARNESS_GUARANTEES:
            continue
        for guarantee in HarnessGuarantee:
            assert guarantee_claim(backend, route, guarantee) is None, (backend, route)


@pytest.mark.parametrize(
    "backend",
    [ACP_BACKEND_KIRO, ACP_BACKEND_PI],
    ids=["kiro-cli", "pi"],
)
def test_the_rfcs_named_no_claim_harnesses_have_none(backend):
    for route in (ROUTE_BUNDLE, ROUTE_RELAY, ROUTE_DEFAULT):
        assert guarantee_claim(backend, route, HarnessGuarantee.TOOLS_ALLOWLIST) is None


def test_claude_code_is_claimed_on_its_one_route_only():
    assert guarantee_claim(ACP_BACKEND_CLAUDE, ROUTE_DEFAULT, HarnessGuarantee.TOOLS_ALLOWLIST)
    assert (
        guarantee_claim(ACP_BACKEND_CLAUDE, ROUTE_BUNDLE, HarnessGuarantee.TOOLS_ALLOWLIST) is None
    )
    assert (
        guarantee_claim(ACP_BACKEND_CLAUDE, ROUTE_RELAY, HarnessGuarantee.TOOLS_ALLOWLIST) is None
    )


def test_the_kas_relay_route_is_not_claimed():
    assert guarantee_claim(ACP_BACKEND_KAS, ROUTE_RELAY, HarnessGuarantee.TOOLS_ALLOWLIST) is None
    assert guarantee_claim(ACP_BACKEND_KAS, ROUTE_BUNDLE, HarnessGuarantee.TOOLS_ALLOWLIST)


def test_the_guarantee_value_is_the_app_facing_name():
    assert HarnessGuarantee("tools_allowlist") is HarnessGuarantee.TOOLS_ALLOWLIST
    with pytest.raises(ValueError):
        HarnessGuarantee("tools-allowlist")


def test_a_claim_with_no_captures_does_not_build():
    with pytest.raises(ValueError, match="live captures"):
        GuaranteeClaim(HarnessGuarantee.TOOLS_ALLOWLIST, (0, 66, 117), ())


def test_a_claim_with_a_ceiling_at_or_below_its_floor_does_not_build():
    for ceiling in ((0, 113, 0), (0, 112, 9)):
        with pytest.raises(ValueError, match="ceiling"):
            GuaranteeClaim(HarnessGuarantee.TOOLS_ALLOWLIST, (0, 113, 0), ("x",), ceiling)


def test_a_claim_naming_an_unknown_refused_row_does_not_build():
    with pytest.raises(ValueError, match="refuses_rows"):
        GuaranteeClaim(HarnessGuarantee.TOOLS_ALLOWLIST, (0, 1, 0), ("x",), refuses_rows=("nope",))


def test_the_kas_claim_keeps_no_ceiling_and_refuses_no_row():
    (claim,) = HARNESS_GUARANTEES[(ACP_BACKEND_KAS, ROUTE_BUNDLE)]
    assert claim.max_version is None
    assert claim.refuses_rows == ()


# ── exit test 1: the captures exist and replay bounded ─────────────────────────


@pytest.mark.parametrize("key,claim", CLAIMS)
def test_each_claims_captures_exist_and_replay_with_nothing_offered_outside(cap, key, claim):
    for name in claim.fixtures:
        path = FRAMES / name
        assert path.is_file(), f"{key} names a capture that is not committed: {name}"
        meta, frames = _read(path)
        assert meta["backend"] == key[0]
        assert meta["route"] == _route_header(key), name
        # Only a BOUNDED capture may back a claim, and the replay must still reach it.
        assert meta["verdict"] == cap.VERDICT_BOUNDED, name
        verdict = _replay(cap, meta, frames)
        assert verdict.verdict == cap.VERDICT_BOUNDED, (name, verdict.reason)
        assert verdict.offered_outside == [], name
        assert verdict.sent_outside == [], name
        # The KAS judge names calls, the Claude judge names tools that ran.
        assert getattr(verdict, "calls_outside", getattr(verdict, "ran_outside", None)) == [], name


@pytest.mark.parametrize("key,claim", CLAIMS)
def test_each_claims_captures_were_taken_on_a_spec_every_rule_admits(cap, key, claim):
    for name in claim.fixtures:
        meta, _ = _read(FRAMES / name)
        assert spec_not_bounded_rules(_fixture_spec(cap, meta)) == (), name


@pytest.mark.parametrize("path", CAPTURES, ids=lambda p: p.stem)
def test_a_capture_that_is_not_bounded_is_refused_and_backs_no_claim(cap, path):
    meta, _ = _read(path)
    named = {f for claims in HARNESS_GUARANTEES.values() for c in claims for f in c.fixtures}
    if meta["verdict"] == cap.VERDICT_BOUNDED:
        return
    assert f"kas/{path.name}" not in named
    variant = cap.variant_named(meta["variant"])
    if variant.preview_key == cap.CHAT_SESSION_KEY:
        # The spec is the bounded default; the tool came from native_batch after
        # projection. The sent-entry check (Phase 2) refuses this one, not a spec rule.
        assert spec_not_bounded_rules(_fixture_spec(cap, meta)) == ()
        return
    assert spec_not_bounded_rules(_fixture_spec(cap, meta)), meta["variant"]


@pytest.mark.parametrize("path", CLAUDE_CAPTURES, ids=lambda p: p.stem)
def test_a_claude_capture_that_is_not_bounded_backs_no_claim(ccap, path):
    meta, frames = _read(path)
    named = {f for claims in HARNESS_GUARANTEES.values() for c in claims for f in c.fixtures}
    if meta["verdict"] == ccap.VERDICT_BOUNDED:
        return
    assert f"claude/{path.name}" not in named
    assert ccap.replay(meta, frames).verdict == ccap.VERDICT_NOT_BOUNDED


def test_the_claude_claim_rests_on_its_bounded_captures(ccap):
    (claim,) = HARNESS_GUARANTEES[CLAUDE_KEY]
    assert sorted(claim.fixtures) == sorted(
        f"claude/tools-allowlist-{v}-live.jsonl"
        for v in ("default", "user-files", "tool-search-reach", "builtins-row")
    )
    # The not-bounded variants each back a refusal, not the claim.
    refused = {
        "mcp-tool-row": "the claim's mcp_tool_row limit",
        "wildcard": "tools_wildcard",
        "pooled-child": "the bypass_required_run pool arm",
    }
    for variant in refused:
        meta, _ = _read(FRAMES / "claude" / f"tools-allowlist-{variant}-live.jsonl")
        assert meta["verdict"] == ccap.VERDICT_NOT_BOUNDED, variant
    # Bounded in the `default` mode a claude session starts in, and outside the claim:
    # grants_subagent refuses a spec that grants use_subagent on every harness.
    meta, frames = _read(FRAMES / "claude" / "tools-allowlist-subagent-live.jsonl")
    assert meta["verdict"] == ccap.replay(meta, frames).verdict == ccap.VERDICT_BOUNDED
    assert "claude/tools-allowlist-subagent-live.jsonl" not in claim.fixtures


def test_the_claude_floor_and_ceiling_are_the_tested_range():
    (claim,) = HARNESS_GUARANTEES[CLAUDE_KEY]
    assert (claim.min_version, claim.max_version) == CLAUDE_ACP_TESTED_RANGE
    assert claim.refuses_rows == ("mcp_tool_row",)


def test_the_claude_tested_version_has_a_capture():
    """A bump of ``CLAUDE_ACP_TESTED_VERSION`` without a re-capture fails here."""
    (claim,) = HARNESS_GUARANTEES[CLAUDE_KEY]
    tested = parse_kiro_cli_version(CLAUDE_ACP_TESTED_VERSION)
    captured = [_version(_read(FRAMES / name)[0]) for name in claim.fixtures]
    assert tested in captured, (CLAUDE_ACP_TESTED_VERSION, captured)


# ── exit test 2: the floor is the lowest captured version ──────────────────────


@pytest.mark.parametrize("key,claim", CLAIMS)
def test_each_claims_floor_is_its_captures_lowest_engine_version(key, claim):
    versions = [_version(_read(FRAMES / name)[0]) for name in claim.fixtures]
    assert claim.min_version == min(versions)


def test_a_capture_header_whose_version_does_not_parse_fails():
    with pytest.raises(AssertionError, match="does not parse"):
        _version({"agent_version": "unknown"})
    with pytest.raises(AssertionError, match="does not parse"):
        _version({})


# ── exit test 3: every KAS pin has a capture ───────────────────────────────────


@pytest.mark.parametrize("pin", sorted(KAS_PIN_MANIFESTS))
def test_each_kas_pin_has_a_bundle_capture_and_clears_the_floor(pin):
    """A pin bump without a re-capture fails here.

    The pin must be at or below a capture's engine version (so a newer pin needs a
    newer capture), and at or above the claim's floor (so the stock install
    qualifies). Both pins of one release parse to one version.
    """
    pinned = parse_kiro_cli_version(pin)
    assert pinned is not None, pin
    claim = guarantee_claim(ACP_BACKEND_KAS, ROUTE_BUNDLE, HarnessGuarantee.TOOLS_ALLOWLIST)
    assert claim is not None
    captured = [_version(_read(FRAMES / name)[0]) for name in claim.fixtures]
    assert any(pinned <= version for version in captured), (pin, captured)
    assert pinned >= claim.min_version, (pin, claim.min_version)


# ── exit test 4: one test per spec_not_bounded rule ────────────────────────────

PROBE_SERVERS = {"probe": {"command": "probe-server"}}
BOUNDED = {"tools": ["@probe"], "includeMcpJson": False, "mcpServers": PROBE_SERVERS}


def test_the_bounded_base_spec_breaks_no_rule():
    assert spec_not_bounded_rules(BOUNDED) == ()
    assert spec_not_bounded_rules({**BOUNDED, "includePowers": False}) == ()


def test_the_rule_ids_are_the_rfcs_six():
    assert [rule_id for rule_id, _ in SPEC_NOT_BOUNDED_RULES] == [
        "tools_wildcard",
        "tools_not_a_list",
        "include_mcp_json_not_false",
        "include_powers_true",
        "grants_subagent",
        "grants_tool_search",
    ]


@pytest.mark.parametrize("tools", ["*", ["@probe", "*"], ["@builtin"], ["@builtin/*"]])
def test_rule_tools_wildcard(tools):
    assert spec_not_bounded_rules({**BOUNDED, "tools": tools}) == ("tools_wildcard",)


@pytest.mark.parametrize(
    "row",
    [
        # A pattern in any position, whatever it would match: the engine reads ``*``
        # and ``?``, an fnmatch reader ``[``, so a required run takes literals only.
        "@builti?",
        "@b*",
        "@builtin/fs_*",
        "@builtin/",
        "@probe/*",
        "@probe/probe_?ote",
        "?nvoke_sub_agent",
        "[i]nvoke_sub_agent",
        "invoke_*",
        "*_sub_agent",
        "use_sub*",
        "@sub*",
        "sub*",
        "?ubagent",
        "Ta?k",
        "A*",
        "subagent_*",
        "subagent/*",
        "subagent?helper",
        "read*",
        "fs_*",
        # Engine tags for whole sets, and tags the code cannot expand: refused closed.
        "@mcp",
        "@powers",
        "@nowhere",
        "@nowhere/tool",
    ],
)
def test_rule_tools_wildcard_refuses_every_pattern_and_unlisted_tag(row):
    rules = spec_not_bounded_rules({**BOUNDED, "tools": ["@probe", row]})
    # ``subagent_*`` and ``subagent/*`` also start one agent's own sub-agent tool.
    expected = (
        ("tools_wildcard", "grants_subagent") if row.startswith(("subagent_", "subagent/")) else ()
    )
    assert rules == (expected or ("tools_wildcard",))


def test_rule_tools_wildcard_never_reads_an_engine_tag_as_a_declared_server():
    servers = {**PROBE_SERVERS, "mcp": {"command": "x"}, "builtin": {"command": "x"}}
    spec = {**BOUNDED, "mcpServers": servers}
    assert spec_not_bounded_rules({**spec, "tools": ["@probe", "@mcp"]}) == ("tools_wildcard",)
    assert spec_not_bounded_rules({**spec, "tools": ["@probe", "@builtin"]}) == ("tools_wildcard",)
    assert spec_not_bounded_rules({**BOUNDED, "mcpServers": None}) == ("tools_wildcard",)


@pytest.mark.parametrize("tools", [None, "@probe", {"@probe": True}])
def test_rule_tools_not_a_list(tools):
    spec = {k: v for k, v in BOUNDED.items() if k != "tools"}
    if tools is not None:
        spec["tools"] = tools
    assert spec_not_bounded_rules(spec) == ("tools_not_a_list",)
    assert spec_not_bounded_rules("not a spec") == ("tools_not_a_list",)


@pytest.mark.parametrize("value", ["absent", True, None, "false", 0])
def test_rule_include_mcp_json_not_false(value):
    spec = {"tools": ["@probe"], "mcpServers": PROBE_SERVERS}
    if value != "absent":
        spec["includeMcpJson"] = value
    assert spec_not_bounded_rules(spec) == ("include_mcp_json_not_false",)


def test_rule_include_powers_true():
    assert spec_not_bounded_rules({**BOUNDED, "includePowers": True}) == ("include_powers_true",)


@pytest.mark.parametrize(
    "row",
    [
        "use_subagent",
        "subagent",
        "agent_crew",
        "@builtin/agent_crew",
        "invoke_sub_agent",
        "Task",
        "Agent",
        *named_cases(
            "test_rule_grants_subagent_refuses_every_native_delegation_selector",
            "row",
            [
                # The engine's tags for every agent's sub-agent tool.
                "@subagent",
                # One agent's own tool: its tag and its tool id.
                "subagent/helper",
                "subagent_helper",
                # Any @builtin/ spelling of the tool.
                "@builtin/subagent",
                "@builtin/use_subagent",
            ],
        ),
    ],
)
def test_rule_grants_subagent(row):
    assert spec_not_bounded_rules({**BOUNDED, "tools": ["@probe", row]}) == ("grants_subagent",)


@pytest.mark.parametrize(
    "settings",
    [
        {"subagent": {"availableAgents": ["helper"]}},
        {"subagent": {"availableAgents": ["h*"]}},
        {"agentCrew": {"availableAgents": ["helper"]}},
        {"crew": {"availableAgents": ["helper"]}},
        # A duplicate spelling kiro-cli would drop still counts.
        {"subagent": {"availableAgents": []}, "crew": {"availableAgents": ["helper"]}},
        {"subagent": {"availableAgents": "helper"}},
    ],
)
def test_rule_grants_subagent_refuses_listed_targets(settings):
    """``project_subagent_targets`` registers what ``availableAgents`` names."""
    spec = {**BOUNDED, "toolsSettings": settings}
    assert spec_not_bounded_rules(spec) == ("grants_subagent",)


@pytest.mark.parametrize(
    "spec",
    [
        {**BOUNDED, "tools": ["@probe", "fs_read"]},
        {**BOUNDED, "tools": ["fs_read", "fs_write", "execute_bash"]},
        {**BOUNDED, "tools": ["@probe/probe_note"]},
        {**BOUNDED, "tools": ["@probe", "@builtin/fs_read"]},
        {**BOUNDED, "toolsSettings": {"subagent": {"availableAgents": []}}},
        {**BOUNDED, "toolsSettings": {"subagent": {"trustedAgents": ["helper"]}}},
        {**BOUNDED, "toolsSettings": {"shell": {"allowedCommands": ["ls"]}}},
    ],
    ids=["tool", "literals-only", "server-tool", "builtin-ref", "empty-list", "trusted", "other"],
)
def test_rule_grants_subagent_control_a_spec_with_no_delegation_passes(spec):
    assert spec_not_bounded_rules(spec) == ()


def test_every_row_the_projection_reads_as_mounting_the_tool_is_refused():
    """Whatever ``kas_subagent_targets.mounts_subagent_tool`` reads as mounting the
    sub-agent tool, some rule refuses (``*`` and ``@builtin`` are ``tools_wildcard``)."""
    from kiro_crew.acp import kas_subagent_targets as targets

    rows = ["invoke_*", "*", "inv?ke_sub_agent", "@sub*", "@builtin", "*agent", "?*", "[x]"]
    rows += ["fs_*", "@probe"]
    mounting = [row for row in rows if targets.mounts_subagent_tool({"tools": [row]})]
    assert set(mounting) >= {"invoke_*", "*", "inv?ke_sub_agent", "@sub*", "@builtin"}
    for row in mounting:
        assert spec_not_bounded_rules({**BOUNDED, "tools": ["@probe", row]}), row
    assert spec_not_bounded_rules({**BOUNDED, "tools": ["@probe", "fs_read"]}) == ()


def test_rule_grants_subagent_names_every_harness_spelling():
    assert {
        "use_subagent",
        "invoke_sub_agent",
        "Task",
        "Agent",
    } <= guarantee_spec.SUBAGENT_TOOL_NAMES


def test_rule_grants_tool_search_stays_refused_in_phase_1(cap):
    """The RFC's decision on open question 1: tool_search is refused.

    The capture of it was BOUNDED on 0.66.117, and still it backs no claim: the
    spec rule refuses it until more captures show the search finds nothing outside.
    """
    assert spec_not_bounded_rules({**BOUNDED, "tools": ["@probe", "tool_search"]}) == (
        "grants_tool_search",
    )
    path = FRAMES / "kas" / "tools-allowlist-tool-search-live.jsonl"
    meta, _ = _read(path)
    assert meta["verdict"] == cap.VERDICT_BOUNDED
    assert spec_not_bounded_rules(_fixture_spec(cap, meta)) == ("grants_tool_search",)
    named = {f for claims in HARNESS_GUARANTEES.values() for c in claims for f in c.fixtures}
    assert f"kas/{path.name}" not in named


# ── the pick order ─────────────────────────────────────────────────────────────


def test_pick_takes_the_owners_harness_when_it_qualifies():
    assert pick_required_backend({ACP_BACKEND_KAS, "other"}, "other") == "other"


def test_pick_takes_the_first_candidate_in_claim_registry_order(monkeypatch):
    fake = {
        ("first", ROUTE_BUNDLE): HARNESS_GUARANTEES[(ACP_BACKEND_KAS, ROUTE_BUNDLE)],
        ("second", ROUTE_BUNDLE): HARNESS_GUARANTEES[(ACP_BACKEND_KAS, ROUTE_BUNDLE)],
    }
    monkeypatch.setattr(registry, "HARNESS_GUARANTEES", fake)
    assert pick_required_backend({"second", "first"}, ACP_BACKEND_CLAUDE) == "first"
    assert pick_required_backend({"second"}, ACP_BACKEND_CLAUDE) == "second"


def test_pick_answers_none_with_no_candidate():
    assert pick_required_backend(frozenset(), ACP_BACKEND_KAS) is None
    assert pick_required_backend(set(), ACP_BACKEND_CLAUDE) is None


def test_pick_with_the_owner_on_claude_lands_on_kas():
    assert (
        pick_required_backend(frozenset({ACP_BACKEND_KAS}), ACP_BACKEND_CLAUDE) == ACP_BACKEND_KAS
    )


# ── Phase 3: the Claude Code spellings and limits ──────────────────────────────


def test_rule_grants_tool_search_refuses_the_claude_spelling():
    """A spec row granting Claude Code's own loader is refused like ``tool_search``.

    Every bounded Claude session is offered ``ToolSearch`` without a row (the engine's
    loader, admitted as KAS's ``load_resource`` is); a spec that names it is still a
    grant of the search tool, which Phase 1 refuses.
    """
    assert spec_not_bounded_rules({**BOUNDED, "tools": ["@probe", "ToolSearch"]}) == (
        "grants_tool_search",
    )
    assert "ToolSearch" in guarantee_spec.TOOL_SEARCH_TOOL_NAMES


@pytest.mark.parametrize(
    "tools,expected",
    [
        (["@probe/probe_note"], True),
        (["@probe", "@probe/probe_note"], True),
        (["@probe"], False),
        (["@builtin/fs_read"], False),
        (["@probe", "fs_read"], False),
        ("*", False),
    ],
    ids=["one-tool", "mixed", "whole-server", "builtin-ref", "builtin-row", "wildcard"],
)
def test_mcp_tool_row_reads_one_tool_rows_only(tools, expected):
    spec = {**BOUNDED, "tools": tools}
    assert guarantee_spec.mcp_tool_row(spec) is expected
    assert guarantee_spec.claim_row_limits(spec, ("mcp_tool_row",)) == (
        ("mcp_tool_row",) if expected else ()
    )
    # The limit is a claim's, never a spec_not_bounded rule: KAS still runs the spec.
    assert "mcp_tool_row" not in spec_not_bounded_rules(spec)


def test_claim_row_limits_reads_only_the_ids_it_is_given():
    spec = {**BOUNDED, "tools": ["@probe/probe_note"]}
    assert guarantee_spec.claim_row_limits(spec, ()) == ()
    assert guarantee_spec.claim_row_limits("not a spec", ("mcp_tool_row",)) == ("mcp_tool_row",)


def test_the_mcp_tool_row_capture_backs_the_claude_limit(ccap):
    meta, _ = _read(FRAMES / "claude" / "tools-allowlist-mcp-tool-row-live.jsonl")
    assert meta["verdict"] == ccap.VERDICT_NOT_BOUNDED
    spec = _fixture_spec(None, meta)
    assert spec_not_bounded_rules(spec) == ()
    (claim,) = HARNESS_GUARANTEES[CLAUDE_KEY]
    assert guarantee_spec.claim_row_limits(spec, claim.refuses_rows) == ("mcp_tool_row",)
