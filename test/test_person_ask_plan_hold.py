"""``person_ask``'s plan source, and every ladder that reads a person-only hold.

A Kiro Agent workflow plan handoff is one of the calls no rule may approve
(``person_ask.PLAN_TERM``), so it passes no auto-approve rule on any approval
ladder; a live YOLO or a Trust grant answers it (``person_ask.held_past_trust``).
:data:`_LADDERS` lists every module that asks ``person_ask`` for all its
sources, :data:`_WEB_ASK_ONLY` the ones no plan reaches, which read only an
organisation's ``ask`` through ``web_ask_rule``, and :data:`_OWN_HOLD` the ones
that hold a plan on their own path. A new module that reads one of the holds fails
here until it is listed, and each ladder names the test that drives a plan handoff
through it.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew
from kiro_crew import person_ask, web_ask_rule
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent
from kiro_crew.aws_vend import hold as aws_hold
from kiro_crew.security import soft_confirm

_SRC = Path(kiro_crew.__file__).parent
_TESTS = Path(__file__).parent

#: Every approval ladder that asks ``person_ask`` for all its sources, with the tests
#: that drive a plan handoff through it.
_LADDERS: dict[str, tuple[str, ...]] = {
    "channel.py": (
        "test_kas_channel_person_hold.py::TestAgentChannelHolds",
        "test_kas_bulk_grant_person_hold.py::test_a_bulk_grant_answers_a_waiting_channel_plan_handoff",
    ),
    # ``messaging.driver.TurnDriver``'s holds.
    "messaging/person_holds.py": (
        "test_kas_channel_person_hold.py::TestTurnDriverHoldsForAPerson",
    ),
    "slack/gateway_runtime/turn_approvals.py": (
        "test_kas_channel_person_hold.py::TestGatewayBackgroundApprovalHolds",
        "test_kas_channel_person_hold.py::TestHeartbeatNeverApprovesIt",
        "test_kas_bulk_grant_person_hold.py::test_a_bulk_grant_answers_a_waiting_background_plan_handoff",
    ),
    "slack/handler_runtime/permission_ladder.py": (
        "test_slack_ladder_held_bot_limit.py::test_auto_trust_or_yolo_answers_a_kas_plan_handoff",
        "test_slack_ladder_held_bot_limit.py::test_a_kas_plan_handoff_reaches_the_prompt_past_a_hook_or_spawn_rule",
    ),
    "llm_helpers_parts/tool_approval.py": (
        "test_kas_unattended_person_hold.py::test_the_caller_less_default_does_not_answer_a_kas_request",
        "test_kas_unattended_person_hold.py::test_a_hook_auto_approve_does_not_answer_a_kas_request",
    ),
    "tool_permission.py": (
        "test_kas_unattended_person_hold.py::test_settle_grants_do_not_answer_a_kas_request",
    ),
    "dashboard/crew_api_unattended.py": (
        "test_crew_api_unattended.py::test_a_kas_plan_approval_on_a_listed_tool_is_left_to_the_owner",
    ),
    "dashboard/crew_api_structured_output.py": (
        "test_crew_api_responses_json_schema.py::test_a_kas_plan_approval_is_left_to_the_owner",
    ),
    "dashboard/work_dispatch_batch.py": (
        "test_batch_restart_tool_gate.py::test_the_pass_holds_a_plan_handoff_for_a_person",
    ),
}

#: Webhook turns, task decomposition and eval runs read an organisation's ``ask``
#: through ``web_ask_rule`` alone. No plan reaches them: Kiro Crew starts only a dashboard chat
#: with Kiro Agent's workflow tools (``kas_workflows.chat.wants_workflows``).
_WEB_ASK_ONLY = frozenset({"dashboard/handlers/hooks.py", "task_planner.py", "eval/runner.py"})

#: Ladders that hold a plan handoff on their own path, with the tests that drive a
#: plan handoff through them.
_OWN_HOLD: dict[str, tuple[str, ...]] = {
    # Drops the plan term ``person_ask`` answers: a plan takes the path of any
    # other request there, which a hook rule, Trust or YOLO may answer.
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
    {"mate_held_rules.py", "web_ask_rule.py", "person_ask.py", "kas_workflows/chat.py"}
)

#: The names that compute a hold, per module that defines them.
_HOLD_NAMES: dict[str, frozenset[str]] = {
    "mate_held_rules": frozenset({"held_for"}),
    "web_ask_rule": frozenset({"held_phrases", "needs_person", "unattended_refusal"}),
    "person_ask": frozenset({"held_phrases", "needs_person", "plan_handoff"}),
    "chat": frozenset({"needs_a_person"}),
}
_MODULE_PATHS = {
    "kiro_crew.mate_held_rules": "mate_held_rules",
    "kiro_crew.web_ask_rule": "web_ask_rule",
    "kiro_crew.person_ask": "person_ask",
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


_ALL = {**_LADDERS, **_OWN_HOLD}


def test_every_module_that_reads_a_person_only_hold_is_listed():
    assert set(_ladder_reads()) == set(_ALL) | _WEB_ASK_ONLY


@pytest.mark.parametrize("ladder", sorted(_LADDERS))
def test_a_listed_ladder_asks_person_ask_for_every_source(ladder):
    reads = _ladder_reads()[ladder]
    assert reads & {("person_ask", "needs_person"), ("person_ask", "held_phrases")}, reads
    assert not any(owner in ("web_ask_rule", "chat") for owner, _ in reads), reads


@pytest.mark.parametrize("path", sorted(_WEB_ASK_ONLY))
def test_a_path_no_plan_reaches_reads_only_the_web_ask(path):
    reads = _ladder_reads()[path]
    assert reads and all(owner == "web_ask_rule" for owner, _ in reads), reads


@pytest.mark.parametrize("ladder", sorted(_ALL))
def test_every_ladder_names_a_test_that_drives_a_plan_handoff_through_it(ladder):
    refs = _ALL[ladder]
    assert refs and all(_test_exists(ref) for ref in refs), refs


@pytest.mark.asyncio
async def test_a_plan_handoff_is_held_in_every_build():
    event = _plan()
    assert person_ask.plan_handoff(event) == person_ask.PLAN_TERM == "kas_plan_handoff"
    assert await person_ask.needs_person(event) == person_ask.PLAN_TERM
    assert await person_ask.held_phrases(event) == [
        "this request hands a Kiro Workflows run its plan"
    ]
    assert person_ask.audit_reason(person_ask.PLAN_TERM) == "kas_plan_handoff"
    assert person_ask.held_audit_reason(person_ask.PLAN_TERM) == "kas_plan_handoff"
    assert person_ask.decline_audit(person_ask.PLAN_TERM) == (
        "this request hands a Kiro Workflows run its plan, so a person must approve it",
        "kas_plan_handoff",
    )
    assert person_ask.headless_reason([person_ask.PLAN_HELD_PHRASE]) == "kas_plan_handoff_headless"
    assert person_ask.PLAN_HELD_PHRASE in person_ask.card_notice(person_ask.PLAN_TERM)
    assert person_ask.aws_card_mark(person_ask.PLAN_TERM) == {}


@pytest.mark.parametrize(
    "phrases",
    [
        [],
        [person_ask.PLAN_HELD_PHRASE],
        [aws_hold.HELD_PHRASE],
        ["deny shell", person_ask.PLAN_HELD_PHRASE],
        ["deny shell", aws_hold.HELD_PHRASE],
        [person_ask.PLAN_HELD_PHRASE, "the organization's policy asks"],
        [soft_confirm.HELD_PHRASE, aws_hold.HELD_PHRASE],
    ],
)
def test_a_mode_leaves_every_held_phrase_but_a_plans_and_a_first_aws_uses_to_a_person(phrases):
    # Given: the held phrases of a call
    # When: Trust or YOLO reads which of them still need a person
    kept = person_ask.held_past_trust(phrases)
    # Then: all of them but a plan handoff's and a first AWS use's, in order, and reading
    # it twice changes nothing
    answered = {person_ask.PLAN_HELD_PHRASE, aws_hold.HELD_PHRASE}
    assert kept == [p for p in phrases if p not in answered]
    assert person_ask.held_past_trust(kept) == kept


@pytest.mark.parametrize("mode", ["yolo", "trust", ""])
def test_a_dashboard_chat_holds_a_first_aws_use_only_while_no_mode_answers(mode):
    # A plan handoff takes the path of any other request there, whatever the mode.
    assert person_ask.term_past_mode(person_ask.PLAN_TERM, mode) == ""
    assert person_ask.term_past_mode(aws_hold.TERM, mode) == ("" if mode else aws_hold.TERM)
    # A mode answers neither a dangerous cloud command nor an organization's ask by itself.
    for term in (soft_confirm.TERM, "web_fetch"):
        assert person_ask.term_past_mode(term, mode) == term


@pytest.mark.asyncio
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
async def test_any_other_request_is_not_held(event):
    assert person_ask.plan_handoff(event) == ""
    assert await person_ask.needs_person(event) == ""
    assert await person_ask.held_phrases(event) == []


@pytest.mark.asyncio
async def test_an_organisations_web_ask_keeps_its_own_phrase_and_code(monkeypatch):
    monkeypatch.setattr(web_ask_rule, "edition", SimpleNamespace(is_lts=lambda: True))
    event = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Fetching https://example.com",
        harness_tool_id="web_fetch",
        kas_builtin_ids=True,
        kas_managed_ask=True,
    )
    assert person_ask.plan_handoff(event) == ""
    assert await person_ask.held_phrases(event) == web_ask_rule.held_phrases(event) != []
    term = await person_ask.needs_person(event)
    assert term and term == web_ask_rule.needs_person(event)
    assert person_ask.audit_reason(term) == "web_ask_rule"
    assert person_ask.headless_reason(web_ask_rule.held_phrases(event)) == "web_ask_rule_headless"
