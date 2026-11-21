"""``person_holds``: the requests only a person may answer, and every ladder that reads them.

A request the module names (an organisation's ``ask`` on a KAS web call, a Kiro
Agent workflow plan handoff) passes no auto-approve rung on any approval ladder.
:data:`_LADDERS` lists every module that decides a permission request with a
person-only hold, so a new ladder that reads one of the holds fails here until it
is listed, and each entry names the test that drives a plan handoff through it.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew
from kiro_crew import person_holds, web_ask_rule
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent

_SRC = Path(kiro_crew.__file__).parent
_TESTS = Path(__file__).parent

#: Every approval ladder that reads its person-only holds through ``person_holds``,
#: with the tests that drive a plan handoff through it.
_LADDERS: dict[str, tuple[str, ...]] = {
    "channel.py": (
        "test_kas_channel_person_hold.py::TestAgentChannelHolds",
        "test_kas_bulk_grant_person_hold.py::test_a_bulk_grant_leaves_a_held_channel_handoff_pending",
    ),
    "messaging/driver.py": ("test_kas_channel_person_hold.py::TestTurnDriverHoldsForAPerson",),
    "slack/gateway_runtime/turn_approvals.py": (
        "test_kas_channel_person_hold.py::TestGatewayBackgroundApprovalHolds",
        "test_kas_channel_person_hold.py::TestHeartbeatNeverApprovesIt",
    ),
    "slack/handler_runtime/permission_ladder.py": (
        "test_slack_ladder_held_bot_limit.py::test_a_kas_plan_handoff_reaches_the_prompt_on_every_auto_rung",
    ),
    "llm_helpers_parts/tool_approval.py": (
        "test_kas_unattended_person_hold.py::test_the_caller_less_default_does_not_answer_a_kas_request",
        "test_kas_unattended_person_hold.py::test_a_hook_auto_approve_does_not_answer_a_kas_request",
    ),
    "tool_permission.py": (
        "test_kas_unattended_person_hold.py::test_settle_grants_do_not_answer_a_kas_request",
    ),
    "dashboard/handlers/hooks.py": (
        "test_webhook_permission_requests.py::test_a_kas_plan_handoff_is_refused_by_a_webhook_turn",
    ),
    "task_planner.py": (
        "test_task_planner_decompose_gate.py::test_a_kas_plan_handoff_is_refused_during_decomposition",
    ),
    "eval/runner.py": (
        "test_eval_subagent_deny_notice.py::test_a_kas_plan_handoff_steers_the_surface_cause",
    ),
}

#: Ladders that hold a plan handoff on their own and read ``web_ask_rule`` directly,
#: with the tests that drive a plan handoff through them.
_OWN_HOLD: dict[str, tuple[str, ...]] = {
    # Waits for the person past the approval window, marks the card ``person_only``
    # for the mode-switch sweep, and names the web term on its card.
    "dashboard/chat_turn/tool_approval.py": (
        "test_chat_runner_coverage_approval.py::TestRunChatAutoApproveRungs",
    ),
    # A workflow step's gate: the router holds a step's plan handoff itself.
    "kas_workflows/policy.py": (
        "test_kas_workflows_router.py::test_a_plan_handoff_always_asks_even_in_trust",
    ),
}

#: The modules that define the holds, which every ladder reads.
_DEFINERS = frozenset(
    {"mate_held_rules.py", "web_ask_rule.py", "person_holds.py", "kas_workflows/chat.py"}
)

#: The names that compute a hold, per module that defines them.
_HOLD_NAMES: dict[str, frozenset[str]] = {
    "mate_held_rules": frozenset({"held_for"}),
    "web_ask_rule": frozenset({"held_phrases", "needs_person", "unattended_refusal"}),
    "person_holds": frozenset({"held_phrases", "hold_code", "unattended_refusal"}),
    "chat": frozenset({"needs_a_person"}),
}
_MODULE_PATHS = {
    "kiro_crew.mate_held_rules": "mate_held_rules",
    "kiro_crew.web_ask_rule": "web_ask_rule",
    "kiro_crew.person_holds": "person_holds",
    "kiro_crew.kas_workflows.chat": "chat",
}


def _plan() -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="rq1",
        title="Approve the workflow plan",
        harness_tool_id="update_workflow",
        kas_builtin_ids=True,
    )


#: A file that names none of these reads no hold, so only the rest are parsed.
_CANDIDATE = re.compile(r"\b(" + "|".join(sorted(set().union(*_HOLD_NAMES.values()))) + r")\b")


def _reads(source: str) -> set[tuple[str, str]]:
    """The (defining module, name) pairs of every hold *source* reads."""
    found: set[tuple[str, str]] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module in _MODULE_PATHS:
            owner = _MODULE_PATHS[node.module]
            found |= {(owner, a.name) for a in node.names if a.name in _HOLD_NAMES[owner]}
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in _HOLD_NAMES
            and node.attr in _HOLD_NAMES[node.value.id]
        ):
            found.add((node.value.id, node.attr))
    return found


@functools.cache
def _ladder_reads() -> dict[str, set[tuple[str, str]]]:
    out: dict[str, set[tuple[str, str]]] = {}
    for path in sorted(_SRC.rglob("*.py")):
        rel = path.relative_to(_SRC).as_posix()
        if rel in _DEFINERS:
            continue
        source = path.read_text(encoding="utf-8")
        if not _CANDIDATE.search(source):
            continue
        reads = _reads(source)
        if reads:
            out[rel] = reads
    return out


def _test_exists(ref: str) -> bool:
    file_name, _, name = ref.partition("::")
    path = _TESTS / file_name
    if not path.is_file():
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(
        isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
        for node in tree.body
    )


def test_every_module_that_reads_a_person_only_hold_is_a_listed_ladder():
    assert set(_ladder_reads()) == set(_LADDERS) | set(_OWN_HOLD)


@pytest.mark.parametrize("ladder", sorted(_LADDERS))
def test_a_listed_ladder_reads_web_asks_and_plans_through_person_holds(ladder):
    reads = _ladder_reads()[ladder]
    assert any(owner == "person_holds" for owner, _ in reads), reads
    assert not any(owner in ("web_ask_rule", "chat") for owner, _ in reads), reads


@pytest.mark.parametrize("ladder", sorted({**_LADDERS, **_OWN_HOLD}))
def test_every_ladder_names_a_test_that_drives_a_plan_handoff_through_it(ladder):
    refs = {**_LADDERS, **_OWN_HOLD}[ladder]
    assert refs and all(_test_exists(ref) for ref in refs), refs


def test_a_plan_handoff_is_held_in_every_build():
    event = _plan()
    assert person_holds.held_phrases(event) == ["this request hands a Kiro Workflows run its plan"]
    assert person_holds.hold_code(event) == person_holds.PLAN_HANDOFF_CODE
    assert person_holds.hold_code(event) in person_holds.HOLD_CODES
    assert person_holds.unattended_refusal(event) == (
        "this request hands a Kiro Workflows run its plan, so a person must approve it, "
        "and this surface has no approver"
    )


@pytest.mark.parametrize(
    "event",
    [
        pytest.param(AcpEvent(kind=EVENT_PERMISSION_REQUEST, title="fs_write"), id="plain"),
        pytest.param(
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="Run",
                harness_tool_id="execute_bash",
                kas_builtin_ids=True,
            ),
            id="other-kas-tool",
        ),
        pytest.param(
            AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="Run the workflow",
                harness_tool_id="run_workflow",
                kas_builtin_ids=True,
            ),
            id="run-workflow",
        ),
    ],
)
def test_any_other_request_is_not_held(event):
    assert person_holds.held_phrases(event) == []
    assert person_holds.hold_code(event) == ""
    assert person_holds.unattended_refusal(event) == ""


def test_an_organisations_web_ask_keeps_its_own_phrase_and_code(monkeypatch):
    monkeypatch.setattr(web_ask_rule, "edition", SimpleNamespace(is_lts=lambda: True))
    event = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Fetching https://example.com",
        harness_tool_id="web_fetch",
        kas_builtin_ids=True,
        kas_managed_ask=True,
    )
    assert person_holds.held_phrases(event) == web_ask_rule.held_phrases(event) != []
    assert person_holds.hold_code(event) == "web_ask_rule"
    assert person_holds.hold_code(event) in person_holds.HOLD_CODES
    assert person_holds.unattended_refusal(event) == web_ask_rule.unattended_refusal(event)
