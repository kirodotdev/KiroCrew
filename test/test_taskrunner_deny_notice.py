"""Every HOST deny on the task runner steers the in-band notice before it rejects.

A rejected permission reaches the model as kiro-cli's fixed "User denied tool
execution". The dashboard chat runner, ``llm_helpers`` and the messaging surfaces
steer the real reason into the running turn first; the task runner
(``task_executor`` for the step turns, ``task_planner`` for the decomposition
turn) is the surface behind autonomous projects and cron-launched runs, which
have no dashboard slot, and it must do the same.

* BEHAVIOURAL tests, one per deny verdict, drive the real ``execute_task`` /
  ``decompose`` with a provider double recording steer/reject ORDER. Order is the
  mechanism: the steer must be written while the permission request is still
  unanswered, because that is what proves the turn is in flight and gets the
  notice queued instead of dropped. The step turn is settled by the task runner's
  permission ladder (``tool_permission.settle``), whose general guarantees --
  exactly one answer, audit first, a cause exactly when the host refused -- are
  pinned once, through its interface, by ``test_tool_permission.py``.
* ``task_planner`` denies inline, so a SOURCE-LEVEL guard enumerates every
  ``reject_tool(`` site there with a per-site verdict, and fails when a host deny
  is not steered or when the SEL row is not written before the steer.
* A person-only directive (``set_project``, ...) a task runner turn calls is
  refused and audited on that turn's own key: it leads the step's
  result, and a JSON turn's text is left for its parse.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import deny_notice_checks
import pytest
from redaction_structured_cases import github_classic

from kiro_crew import llm_helpers, session_directive, task_executor, task_planner
from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
from kiro_crew.context import ContextBuilder
from kiro_crew.hooks import TOOL_ALLOW, TOOL_DENY, HookManager, ToolHookResult
from kiro_crew.providers.base import LLMEvent
from kiro_crew.sel import SecurityEventLog
from kiro_crew.task_models import Project, Task
from kiro_crew.taskrunner_parts import run_reporting

_GENERIC = "User denied tool execution"
_TAG = "[Kiro Crew host notice]"
#: Only the POLICY cause appends class-specific remediation; its guidance line
#: is the fingerprint that must be absent from every surface-policy notice.
_POLICY_GUIDANCE = "allowed alternative"
_SURFACE_CLAUSE = "tool policy of the surface"
_SRC = pathlib.Path(__file__).resolve().parents[1] / "src/kiro_crew"


# ── Doubles ──────────────────────────────────────────────────────────────────


class _Provider:
    """Permission-answering double recording steer/approve/reject ORDER."""

    def __init__(self, *, supports_steer: bool = True, pct: list[float] | None = None) -> None:
        # The notice probes the NARROWER capability: a harness can take a
        # mid-turn steer and still drop one sent while a refusal is answered.
        self.supports_refusal_steer = supports_steer
        self.calls: list[str] = []
        self.steered: list[str] = []
        self._pct = list(pct or [])
        self.compact = AsyncMock()
        self.wait_for_compaction = AsyncMock(return_value={"type": "completed"})

    async def stream(self, message: str):
        yield LLMEvent(
            kind="permission_request",
            title="Run: rm -rf build",
            request_id="req-1",
            tool_kind="tool",
        )
        yield LLMEvent(kind="text_chunk", text="done")
        yield LLMEvent(kind="complete")

    def context_usage_pct(self) -> float:
        return self._pct.pop(0) if self._pct else 0.0

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        self.calls.append("steer")
        self.steered.append(message)
        return True

    async def approve_tool(self, request_id) -> None:
        self.calls.append("approve")

    async def reject_tool(self, request_id) -> None:
        self.calls.append("reject")


class _PlannerProvider(_Provider):
    async def stream(self, message: str):
        yield LLMEvent(kind="permission_request", title="execute_bash", request_id="r1")
        yield LLMEvent(kind="text_chunk", text='{"steps": []}')
        yield LLMEvent(kind="complete")


def _sessions(provider) -> MagicMock:
    s = MagicMock()
    s.get_or_create = AsyncMock(return_value=(provider, True, False))

    async def _open_task_session(
        _pk, session_key, *, agent=None, cwd=None, approval_policy="", start_priority=None
    ):
        return await s.get_or_create(session_key, agent=agent, cwd=cwd)

    s.open_task_session = _open_task_session
    s.release_subagent_runtime = AsyncMock()
    s.release = MagicMock()
    s.reset = AsyncMock()
    s.record_success = MagicMock()
    return s


def _ctx(result: ToolHookResult) -> ContextBuilder:
    hooks = MagicMock(spec=HookManager)
    hooks.on_tool_call = MagicMock(return_value=result)
    ctx = MagicMock(spec=ContextBuilder)
    ctx.hooks = hooks
    ctx.build_message = MagicMock(return_value=("prompt", None))
    return ctx


def _planner_ctx(result: ToolHookResult) -> MagicMock:
    ctx = MagicMock()
    ctx.conversation_log.get_metadata_status.return_value = ({}, True)
    ctx.memory_mode_for_session = AsyncMock(return_value="persistent")
    ctx.hooks.on_tool_call = MagicMock(return_value=result)
    ctx.build_message = MagicMock(return_value=("prompt", None))
    return ctx


async def _run_step(
    provider, ctx, *, on_tool_approval=None, tmp_path: Path, task: Task | None = None
) -> bool:
    run = Project(spec_path="t.md", spec_content="s", status="running", task_id="tid")
    task = task or Task(index=1, title="T", description="d")
    run.tasks = [task]
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg:
        cfg.return_value.agent.provider = "acp"
        return await task_executor.execute_task(
            run=run,
            task=task,
            sessions=_sessions(provider),
            ctx=ctx,
            agent="",
            on_tool_approval=on_tool_approval,
            auto_test=False,
            test_cmd=None,
            work_dir=tmp_path,
            on_notify=AsyncMock(),
            session_key="k",
        )


def _assert_steered_then_rejected(provider: _Provider, *fragments: str) -> str:
    assert provider.calls == ["steer", "reject"], provider.calls
    (notice,) = provider.steered
    assert notice.startswith(_TAG)
    assert _GENERIC in notice, "the notice must name the string it is correcting"
    assert "NOT a user action" in notice
    for fragment in fragments:
        assert fragment in notice, (fragment, notice)
    return notice


# ── Behavioural: task_executor, one per host-deny reason ────────────────────


@pytest.mark.asyncio
async def test_hook_deny_steers_the_hooks_reason_before_rejecting(tmp_path):
    provider = _Provider()
    ctx = _ctx(ToolHookResult(action=TOOL_DENY, reason="Blocked by security policy: rm -rf"))
    await _run_step(provider, ctx, on_tool_approval=AsyncMock(return_value=True), tmp_path=tmp_path)
    notice = _assert_steered_then_rejected(
        provider, "safety policy", "Blocked by security policy: rm -rf", "Run: rm -rf build"
    )
    assert _SURFACE_CLAUSE not in notice


@pytest.mark.asyncio
async def test_spec_hook_block_steers_the_gates_reason_before_rejecting(tmp_path):
    provider = _Provider()
    ctx = _ctx(ToolHookResult(action=TOOL_ALLOW))
    gated = TurnSpecHooks([], None, False, True)
    with (
        patch.object(task_executor, "turn_spec_hooks", AsyncMock(return_value=gated)),
        patch.object(
            task_executor,
            "permission_pre_tool_block",
            AsyncMock(return_value="guard.sh: hook denied"),
        ),
    ):
        await _run_step(
            provider, ctx, on_tool_approval=AsyncMock(return_value=True), tmp_path=tmp_path
        )
    _assert_steered_then_rejected(provider, "safety policy", "guard.sh: hook denied")


@pytest.mark.asyncio
async def test_unreadable_spec_hooks_block_steers_before_rejecting(tmp_path):
    # A gate with no verdict blocks; the model is told why, not "user denied".
    provider = _Provider()
    ctx = _ctx(ToolHookResult(action=TOOL_ALLOW))
    unreadable = TurnSpecHooks([], None, True, True)
    with patch.object(task_executor, "turn_spec_hooks", AsyncMock(return_value=unreadable)):
        await _run_step(
            provider, ctx, on_tool_approval=AsyncMock(return_value=True), tmp_path=tmp_path
        )
    _assert_steered_then_rejected(provider, "the agent spec's hooks could not be read")


@pytest.mark.asyncio
async def test_headless_deny_by_default_steers_the_surface_cause(tmp_path):
    provider = _Provider()
    await _run_step(provider, _ctx(ToolHookResult(action=TOOL_ALLOW)), tmp_path=tmp_path)
    notice = _assert_steered_then_rejected(
        provider, _SURFACE_CLAUSE, "unattended", "hooks.auto_approve_tools"
    )
    # The surface refused the call; nothing about it was judged, so no
    # sanctioned alternative is offered even for a credential-shaped title.
    assert _POLICY_GUIDANCE not in notice
    assert "How to do this properly" not in notice


@pytest.mark.asyncio
async def test_interactive_rejection_gets_no_notice(tmp_path):
    # The handler said no: kiro-cli's wording is the truth there.
    provider = _Provider()
    await _run_step(
        provider,
        _ctx(ToolHookResult(action=TOOL_ALLOW)),
        on_tool_approval=AsyncMock(return_value=False),
        tmp_path=tmp_path,
    )
    assert provider.calls == ["reject"], provider.calls
    assert provider.steered == []


@pytest.mark.asyncio
async def test_mid_stream_compaction_reject_gets_no_notice(tmp_path):
    # The turn is abandoned and re-run after compaction: there is no continuing
    # turn for a notice to correct. Second attempt (context back under the
    # threshold) approves normally.
    provider = _Provider(pct=[95.0, 0.0])
    ok = await _run_step(
        provider,
        _ctx(ToolHookResult(action=TOOL_ALLOW)),
        on_tool_approval=AsyncMock(return_value=True),
        tmp_path=tmp_path,
    )
    assert ok is True
    assert provider.calls == ["reject", "approve"], provider.calls
    assert provider.steered == []
    provider.compact.assert_awaited_once()


@pytest.mark.asyncio
async def test_backend_without_steer_only_rejects(tmp_path):
    provider = _Provider(supports_steer=False)
    await _run_step(provider, _ctx(ToolHookResult(action=TOOL_ALLOW)), tmp_path=tmp_path)
    assert provider.calls == ["reject"], provider.calls


@pytest.mark.asyncio
async def test_a_failing_steer_still_rejects(tmp_path):
    provider = _Provider()

    async def _boom(message: str, *, origin: str = "user") -> bool:
        provider.calls.append("steer")
        raise RuntimeError("pipe closed")

    provider.steer = _boom  # type: ignore[method-assign]
    await _run_step(provider, _ctx(ToolHookResult(action=TOOL_ALLOW)), tmp_path=tmp_path)
    assert provider.calls == ["steer", "reject"], provider.calls


@pytest.mark.asyncio
async def test_audit_lands_before_the_steer(tmp_path, monkeypatch):
    # The SEL row is written before any wire I/O for the decision, so a pipe
    # that stalls the steer cannot leave the decision acted on and unaudited.
    order: list[str] = []
    fake_sel = MagicMock()
    fake_sel.log_tool_invocation = MagicMock(side_effect=lambda **kw: order.append("audit"))
    monkeypatch.setattr(task_executor, "sel", lambda: fake_sel)
    provider = _Provider()

    async def _steer(message: str, *, origin: str = "user") -> bool:
        order.append("steer")
        return True

    async def _reject(request_id) -> None:
        order.append("reject")

    provider.steer = _steer  # type: ignore[method-assign]
    provider.reject_tool = _reject  # type: ignore[method-assign]
    ctx = _ctx(ToolHookResult(action=TOOL_DENY, reason="denied"))
    await _run_step(provider, ctx, on_tool_approval=AsyncMock(return_value=True), tmp_path=tmp_path)
    assert order == ["audit", "steer", "reject"], order
    row = fake_sel.log_tool_invocation.call_args.kwargs
    assert row["outcome"] == "denied" and row["error"] == "hook_deny"


class _AcknowledgingProvider(_Provider):
    """kiro-cli folds the steered notice and has the model acknowledge it inline."""

    async def stream(self, message: str):
        yield LLMEvent(kind="permission_request", title="Run: git push", request_id="req-1")
        yield LLMEvent(kind="text_chunk", text="Checking. [STEERING steer-83cc1f2a: The notice")
        yield LLMEvent(kind="text_chunk", text=" named the rule.]I could not push the branch.")
        yield LLMEvent(kind="complete")


@pytest.mark.asyncio
async def test_the_notices_steer_acknowledgement_is_not_in_the_steps_result(tmp_path):
    """The ack is protocol: the step's recorded result is the answer."""
    provider = _AcknowledgingProvider()
    task = Task(index=1, title="T", description="d")
    ctx = _ctx(ToolHookResult(action=TOOL_ALLOW))
    # The refused push fails the step; its result still records the answer.
    assert await _run_step(provider, ctx, tmp_path=tmp_path, task=task) is False
    assert provider.calls == ["steer", "reject"], provider.calls
    assert task.result == "Checking. I could not push the branch."


@pytest.mark.asyncio
async def test_agent_authored_text_is_redacted_before_it_reaches_the_model(tmp_path):
    provider = _Provider()
    token = github_classic(seed=166)
    ctx = _ctx(ToolHookResult(action=TOOL_DENY, reason=f"denied: token {token} in args"))
    await _run_step(provider, ctx, on_tool_approval=AsyncMock(return_value=True), tmp_path=tmp_path)
    (notice,) = provider.steered
    assert token not in notice


# ── Behavioural: task_planner (decomposition) ────────────────────────────────


def test_decomposition_hook_deny_steers_before_rejecting():
    provider = _PlannerProvider()
    ctx = _planner_ctx(ToolHookResult(action=TOOL_DENY, reason="planning denies shells"))
    asyncio.run(task_planner.decompose("spec", _sessions(provider), ctx=ctx, task_id="t1"))
    _assert_steered_then_rejected(
        provider, "safety policy", "planning denies shells", "execute_bash"
    )


def test_decomposition_without_a_hook_store_steers_the_surface_cause():
    provider = _PlannerProvider()
    asyncio.run(task_planner.decompose("spec", _sessions(provider), ctx=None, task_id="t1"))
    notice = _assert_steered_then_rejected(
        provider, _SURFACE_CLAUSE, "planning phase runs no tools"
    )
    assert _POLICY_GUIDANCE not in notice


def test_decomposition_backend_without_steer_only_rejects():
    provider = _PlannerProvider(supports_steer=False)
    asyncio.run(task_planner.decompose("spec", _sessions(provider), ctx=None, task_id="t1"))
    assert provider.calls == ["reject"], provider.calls


# ── Source-level guards: one enumeration per module ──────────────────────────


@dataclass(frozen=True)
class _Site:
    """One deny site, identified by a fingerprint near it."""

    fingerprint: str
    verdict: str  # "host" (steered) | "user" (bare) | "teardown" (bare)


#: ``task_planner`` denies inline: audit, steer, reject at each site.
_PLANNER_SITES = (
    # The agent spec's own PreToolUse hooks, asked first.
    _Site('"spec_hook_deny"', "host"),
    _Site('error="hook_deny"', "host"),
    _Site('error="no_hook_store"', "host"),
    # An organisation's web ``ask`` (``web_ask_rule``) or Antigravity's hooks-trust
    # question (``person_ask.unattended_held_phrases``): decomposition has nobody to ask.
    _Site("error=_held_term", "host"),
)

_REJECT = re.compile(r"^\s*await \w+\.reject_tool\(")
_STEER = re.compile(r"^\s*await _steer_host_deny\(")
_AUDIT = re.compile(r"^\s*sel\(\)\.log_tool_invocation\(")


def _lines(module: str) -> list[str]:
    return (_SRC / module).read_text(encoding="utf-8").splitlines()


def _matches(rx: re.Pattern[str], lines: list[str]) -> list[int]:
    return [i for i, line in enumerate(lines) if rx.match(line)]


def _site_for(sites: tuple[_Site, ...], lines: list[str], lo: int, hi: int) -> _Site:
    span = "\n".join(lines[lo:hi])
    hits = [s for s in sites if s.fingerprint in span]
    assert len(hits) == 1, (
        f"lines {lo + 1}-{hi}: a deny site must match exactly one enumerated fingerprint "
        f"(matched {[s.fingerprint for s in hits]}); a new site needs its own per-site "
        "verdict here, not a wider marker"
    )
    return hits[0]


class TestEveryHostDenyInTaskPlannerSteersFirst(
    deny_notice_checks.EveryHostDenyIsPrecededByTheSharedSteer,
    deny_notice_checks.EveryRejectAuditsBeforeTheSteer,
    deny_notice_checks.EverySteerNamesItsCauseExplicitly,
):
    MODULE = "task_planner.py"
    WINDOW = 8
    AUDIT_WINDOW = 20

    def test_the_scan_finds_every_reject_the_source_contains(self):
        lines = _lines(self.MODULE)
        src = "\n".join(lines)
        textual = src.count(".reject_tool(")
        found = len(_matches(_REJECT, lines))
        assert found == textual == len(_PLANNER_SITES), (found, textual, len(_PLANNER_SITES))

    def test_every_site_carries_exactly_one_verdict(self):
        lines = _lines(self.MODULE)
        seen = sorted(site.fingerprint for _i, site in self._walk(lines))
        assert seen == sorted(s.fingerprint for s in _PLANNER_SITES)

    def test_the_module_uses_the_shared_helper(self):
        assert task_planner._steer_host_deny is llm_helpers._steer_host_deny

    def _walk(self, lines: list[str]) -> list[tuple[int, _Site]]:
        out: list[tuple[int, _Site]] = []
        previous = -1
        for i in _matches(_REJECT, lines):
            lo = max(0, i - self.AUDIT_WINDOW, previous + 1)
            out.append((i, _site_for(_PLANNER_SITES, lines, lo, i + 1)))
            previous = i
        return out


# ── The step turn answers only through its ladder ────────────────────────────
#
# A source pin kept on purpose: no behaviour test can see a FUTURE answer path
# that bypasses ``tool_permission.settle`` (no audit row, no notice). The ladder's
# one answering adapter is pinned in ``test_tool_permission.py``.

_ANSWER_CALLS = frozenset({"approve_tool", "reject_tool", "_steer_host_deny"})
# The ``tool_permission.Wire`` port's own answers, called as methods (``wire.allow(ask)``).
_WIRE_ANSWERS = frozenset({"allow", "refuse"})


def _answer_calls_in(source: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and (
            getattr(node.func, "attr", None) in _ANSWER_CALLS | _WIRE_ANSWERS
            or getattr(node.func, "id", None) in _ANSWER_CALLS
        )
    ]


def _answer_calls(module: str) -> list[int]:
    return _answer_calls_in((_SRC / module).read_text(encoding="utf-8"))


def _ladder_entries(module: str) -> dict[str, int]:
    """How often *module* calls ``tool_permission.settle`` / ``tool_permission.bail``."""
    counts: dict[str, int] = {}
    for node in ast.walk(ast.parse((_SRC / module).read_text(encoding="utf-8"))):
        func = getattr(node, "func", None) if isinstance(node, ast.Call) else None
        if (
            isinstance(func, ast.Attribute)
            and func.attr in ("settle", "bail")
            and getattr(func.value, "id", None) == "tool_permission"
        ):
            counts[func.attr] = counts.get(func.attr, 0) + 1
    return counts


def test_the_scanned_module_holds_the_step_ladder():
    # The scan below means something only while the step turn's request arm
    # lives in the file it scans.
    assert _ladder_entries("task_executor.py") == {"settle": 1}


def test_the_step_turn_never_answers_the_wire_itself():
    assert _answer_calls("task_executor.py") == [], (
        "task_executor.py answers a permission request outside tool_permission.settle, "
        "which skips the audit row and the deny notice"
    )


def test_the_answer_scan_sees_an_inline_surface():
    # Non-vacuity: the planner answers inline, so the same scan finds it.
    assert len(_answer_calls("task_planner.py")) >= len(_PLANNER_SITES)


def test_the_answer_scan_flags_the_wire_ports_own_answers():
    # Non-vacuity for the port's answers, which no inline surface calls.
    source = (
        "async def f(wire, ask):\n    await wire.allow(ask)\n    await wire.refuse(ask, None)\n"
    )
    assert _answer_calls_in(source) == [2, 3]


# ── Person-only directives on a task runner turn ─────────────────────────────

_REFUSAL = "Error: set_project only works from a user-facing session"


class _DirectiveProvider(_Provider):
    """A turn that completes a ``set_project`` call, then answers *text*."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self._text = text

    async def stream(self, message: str):
        yield LLMEvent(
            kind="tool_call",
            tool_call_id="tc-1",
            tool_name="set_project",
            mcp_server_name=session_directive.CORE_MCP_SERVER,
        )
        yield LLMEvent(kind="tool_result", tool_call_id="tc-1", tool_final=True)
        yield LLMEvent(kind="text_chunk", text=self._text)
        yield LLMEvent(kind="complete")


@pytest.fixture(name="directive_rows")
def directive_rows_fixture(tmp_path, monkeypatch):
    """A synchronous SEL under ``tmp_path``; returns a reader of its directive rows."""
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    path = tmp_path / "sel" / "security_events.jsonl"

    def _rows():
        if not path.exists():
            return []
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [
            (e["caller_identity"], e["operation"], e["outcome"])
            for e in events
            if e.get("source") == "mcp-directive"
        ]

    return _rows


@pytest.mark.asyncio
async def test_a_step_turns_person_only_directive_leads_the_result(tmp_path, directive_rows):
    task = Task(index=1, title="T", description="d")
    ok = await _run_step(
        _DirectiveProvider("Step done."),
        _ctx(ToolHookResult(action=TOOL_ALLOW)),
        tmp_path=tmp_path,
        task=task,
    )
    assert ok is True
    assert task.result.startswith(_REFUSAL), task.result
    assert "(this turn is 'k')" in task.result
    assert task.result.endswith(" Nothing was changed.\n\nStep done."), task.result
    assert directive_rows() == [("k", "set_project", "denied")]


async def _review(provider) -> tuple[object, str]:
    run = Project(spec_path="t.md", spec_content="s", task_id="tid")
    task = Task(index=1, title="T", description="d")
    run.tasks = [task]
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg:
        cfg.return_value.agent.provider = "acp"
        ok = await task_executor.self_review(run, task, _sessions(provider), "")
    return ok, task.error


async def _lesson(provider) -> object:
    runner = SimpleNamespace(_ctx=None, _sessions=_sessions(provider))
    return await run_reporting._call_llm_for_lesson(
        runner, "p", runtime_key="taskrunner:tid:runtime"
    )


async def _decompose(provider) -> object:
    tasks = await task_planner.decompose("spec", _sessions(provider), None, task_id="tid")
    return [(t.index, t.title) for t in tasks]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turn", "text", "parsed", "key"),
    [
        (
            _review,
            '{"ok": false, "issue": "missing test"}',
            (False, "Self-review: missing test"),
            "taskrunner:tid:review",
        ),
        (_lesson, '{"rule": "pin it"}', {"rule": "pin it"}, "taskrunner:tid:runtime:lesson"),
        (
            _decompose,
            '{"steps": [{"title": "A", "description": "a"}]}',
            [(1, "A")],
            "taskrunner:tid:decompose",
        ),
    ],
    ids=["self_review", "lesson", "decompose"],
)
async def test_a_json_turns_person_only_directive_is_audited_and_parses(
    directive_rows, turn, text, parsed, key
):
    assert await turn(_DirectiveProvider(text)) == parsed
    assert directive_rows() == [(key, "set_project", "denied")]
