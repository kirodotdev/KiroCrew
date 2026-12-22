"""Every HOST deny in ``llm_helpers`` steers the in-band notice before it rejects.

A rejected permission reaches the model as kiro-cli's fixed "User denied tool
execution". The dashboard chat runner steers the real reason into the running
turn first; ``llm_helpers`` is the surface behind cron, Slack, workflow,
heartbeat and background one-liner turns, none of which has a dashboard slot,
and it must do the same.

Two halves, mirroring ``test_refusal_inband_notice.py``:

* a SOURCE-LEVEL guard that walks every ``reject_tool(`` in the module and fails
  when one is not preceded by the shared steer within a few lines -- except the
  one genuine USER rejection, which must stay bare because there kiro-cli's
  wording is the truth and "this was NOT a user action" would be a lie;
* BEHAVIOURAL tests, one per deny reason, that drive the real
  ``_resolve_permission`` with a provider double recording steer/reject ORDER.
  Order is the mechanism: the steer must be written while the permission request
  is still unanswered, because that is what proves the turn is in flight and
  gets the notice queued instead of dropped.

The steer is one more await on the ACP pipe before the reject, so the guard also
pins the audit-first rule ``test_deny_audit_first`` states for the chat runner:
the SEL row is written BEFORE the steer and the reject, or a backend that stops
reading stdin would cancel the coroutine at the turn deadline with the decision
acted on and never audited.
"""

from __future__ import annotations

import asyncio
import pathlib
import re
from unittest.mock import MagicMock

import pytest

# Imported before any test here patches ``kiro_crew.sel.sel``. The gateway binds
# ``sel`` by name at import, and ``_resolve_permission`` reaches it lazily
# (``hook_runtime.gate_tiers``); a first import under the broken-factory patch
# would keep that factory for every later test in the same worker.
from denied_builtins_on import keystone_with_builtins_on, manager_with_builtins_on
from redaction_structured_cases import github_classic

import kiro_crew.slack.gateway  # noqa: F401
from kiro_crew import llm_helpers
from kiro_crew.hooks import ToolHookResult
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
from kiro_crew.llm_helpers_parts import tool_approval
from kiro_crew.name_grant import Refusal
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    LLMEvent,
)
from kiro_crew.testing.wait import async_wait_until

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_GENERIC = "User denied tool execution"
_TAG = "[Kiro Crew host notice]"
#: Only the POLICY cause appends class-specific remediation; its guidance line
#: is the fingerprint that must be absent from every surface-policy notice.
_POLICY_GUIDANCE = "allowed alternative"
_SURFACE_CLAUSE = "tool policy of the surface"


class _Provider:
    """Permission-answering double recording steer/reject ORDER."""

    def __init__(self, *, supports_steer: bool = True) -> None:
        self.supports_steer = supports_steer
        # The notice probes the NARROWER capability: a harness can take a
        # mid-turn steer and still drop one sent while a refusal is answered.
        self.supports_refusal_steer = supports_steer
        self.calls: list[str] = []
        self.steered: list[str] = []

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        self.calls.append("steer")
        self.steered.append(message)
        return True

    async def approve_tool(self, request_id) -> None:
        self.calls.append("approve")

    async def reject_tool(self, request_id) -> None:
        self.calls.append("reject")


class _NoSteerProvider(_Provider):
    """A backend with no steer channel at all -- not even the attribute."""

    def __init__(self) -> None:
        super().__init__()
        del self.supports_steer
        del self.supports_refusal_steer


def _event(title: str = "Read README.md") -> LLMEvent:
    return LLMEvent(kind=EVENT_PERMISSION_REQUEST, title=title, request_id="r1")


def _hooks(result: ToolHookResult | None = None) -> MagicMock:
    hooks = MagicMock()
    hooks.effective_denied_regexes = MagicMock(return_value=[])
    if result is not None:
        hooks.on_tool_call = MagicMock(return_value=result)
    return hooks


def _assert_steered_then_rejected(provider: _Provider, *fragments: str) -> str:
    assert provider.calls == ["steer", "reject"], provider.calls
    (notice,) = provider.steered
    assert notice.startswith(_TAG)
    assert _GENERIC in notice, "the notice must name the string it is correcting"
    assert "NOT a user action" in notice
    for fragment in fragments:
        assert fragment in notice, (fragment, notice)
    return notice


# ── Behavioural: one per host-deny reason ──────────────────────────────────


@pytest.mark.asyncio
async def test_reject_all_policy_steers_before_rejecting():
    provider = _Provider()
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.REJECT_ALL, None)
    assert ok is False
    notice = _assert_steered_then_rejected(
        provider, "Read README.md", "reject-all", _SURFACE_CLAUSE
    )
    assert _POLICY_GUIDANCE not in notice


@pytest.mark.asyncio
async def test_missing_title_steers_before_rejecting():
    provider = _Provider()
    ok = await _resolve_permission(
        provider, _event(title=""), ToolApprovalPolicy.AUTO_APPROVE, None
    )
    assert ok is False
    # The empty title is the model's own malformed output -- the one deny it can
    # simply fix -- so it gets the validation wording, not a policy verdict.
    notice = _assert_steered_then_rejected(provider, "carried no title", "failed validation")
    assert _POLICY_GUIDANCE not in notice
    # The notice writes its own "Blocked: <title>: <reason>"; a title-less call is
    # named rather than rendered as a bare colon, and the lead is not doubled.
    assert "Blocked: unnamed tool call: the tool call carried no title" in notice
    assert "Blocked: :" not in notice
    assert notice.count("Blocked:") == 1


@pytest.mark.asyncio
async def test_always_deny_pattern_steers_before_rejecting():
    # The unconditional scan runs for EVERY policy, AUTO_APPROVE included -- the
    # cron ``approval_mode="auto"`` path -- so this is the deny a background turn
    # is likeliest to hit.
    provider = _Provider()
    ok = await _resolve_permission(
        provider,
        _event(title="rm -rf /opt/build"),
        ToolApprovalPolicy.AUTO_APPROVE,
        manager_with_builtins_on(),
    )
    assert ok is False
    notice = _assert_steered_then_rejected(provider, "rm -rf /opt/build", "safety policy")
    # The policy wording carries the route-around guidance; the always-deny
    # pattern needs no distinct cause text.
    assert _POLICY_GUIDANCE in notice
    # The scan's reason is forwarded VERBATIM, lead included: its fixed prefix is
    # what classify_deny reads structurally, so the notice may repeat "Blocked".
    assert "rm -rf /opt/build: Blocked" in notice or "Blocked: rm -rf /opt/build:" in notice


@pytest.mark.asyncio
async def test_no_hook_manager_still_applies_a_rule_the_owner_turned_on(monkeypatch):
    # A workflow step or a self-review turn reaches the gate with no HookManager.
    # The always-enforced scan reads the keystone there, so a built-in rule the
    # owner turned on refuses on its own, whatever the permission floor answers.
    from kiro_crew import permission_floor

    keystone_with_builtins_on(monkeypatch)
    monkeypatch.setattr(permission_floor, "refusal_for", lambda *_a, **_k: None)
    provider = _Provider()
    ok = await _resolve_permission(
        provider, _event(title="rm -rf /opt/build"), ToolApprovalPolicy.AUTO_APPROVE, None
    )
    assert ok is False
    _assert_steered_then_rejected(provider, "rm -rf /opt/build", "safety policy")


@pytest.mark.asyncio
async def test_no_hook_manager_leaves_a_rule_the_owner_never_turned_on(monkeypatch):
    monkeypatch.setattr("kiro_crew.hooks.load_denied_commands_state", lambda: {})
    provider = _Provider()
    ok = await _resolve_permission(
        provider, _event(title="rm -rf /opt/build"), ToolApprovalPolicy.AUTO_APPROVE, None
    )
    assert ok is True


@pytest.mark.asyncio
async def test_auto_approve_permission_floor_refusal_steers_before_rejecting(monkeypatch):
    # AUTO_APPROVE consults the shared identity-aware permission floor before
    # it approves; its refusal is a host verdict on the call, the same
    # class as a hook TOOL_DENY, and must reach the model the same way.
    provider = _Provider()
    seen: list[dict[str, object]] = []

    def _refuse(event, **kwargs):
        seen.append(kwargs)
        return "Blocked: governance ceiling withholds filesystem.write"

    monkeypatch.setattr(llm_helpers.permission_floor, "refusal_for", _refuse)
    ok = await _resolve_permission(
        provider, _event(title="Write notes.md"), ToolApprovalPolicy.AUTO_APPROVE, None
    )
    assert ok is False
    assert seen and seen[0].get("security_only") is False
    notice = _assert_steered_then_rejected(
        provider, "governance ceiling withholds filesystem.write", "safety policy"
    )
    assert _POLICY_GUIDANCE in notice


@pytest.mark.asyncio
async def test_read_only_without_hooks_steers_before_rejecting():
    provider = _Provider()
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.READ_ONLY, None)
    assert ok is False
    notice = _assert_steered_then_rejected(provider, "read-only", _SURFACE_CLAUSE)
    assert _POLICY_GUIDANCE not in notice


@pytest.mark.asyncio
async def test_hook_deny_steers_the_hooks_reason_before_rejecting():
    provider = _Provider()
    hooks = _hooks(ToolHookResult.deny("Blocked: exfiltration to evil.example"))
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.HOOK_BASED, hooks)
    assert ok is False
    # A hook deny is a verdict on the call itself: policy wording, with guidance.
    notice = _assert_steered_then_rejected(
        provider, "exfiltration to evil.example", "safety policy"
    )
    assert _POLICY_GUIDANCE in notice
    assert "Blocked: Read README.md: Blocked: exfiltration to evil.example" in notice


@pytest.mark.asyncio
async def test_hook_policy_deny_steers_the_same_way():
    # The governance ceiling (``deny_policy``) is still a host verdict, not a user
    # one: the mechanism label differs for the audit, the notice does not.
    provider = _Provider()
    hooks = _hooks(ToolHookResult.deny_policy("Blocked: governance ceiling"))
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.HOOK_BASED, hooks)
    assert ok is False
    _assert_steered_then_rejected(provider, "governance ceiling")


@pytest.mark.asyncio
async def test_read_only_unclassified_auto_approve_steers_before_rejecting():
    provider = _Provider()
    # An auto-approve WITHOUT the read_only tag under READ_ONLY is refused as
    # policy state -- no approver on this surface to hand it to.
    hooks = _hooks(ToolHookResult.auto_approve(read_only=False))
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.READ_ONLY, hooks)
    assert ok is False
    notice = _assert_steered_then_rejected(provider, "read-only", _SURFACE_CLAUSE)
    assert _POLICY_GUIDANCE not in notice


@pytest.mark.asyncio
async def test_headless_name_grant_refusal_steers_before_rejecting(monkeypatch):
    provider = _Provider()
    hooks = _hooks(ToolHookResult.auto_approve())

    async def _refuse(event):
        return Refusal(code="shadowed", detail="ls resolves through /tmp/bin")

    monkeypatch.setattr(llm_helpers.name_grant, "refusal_for_event", _refuse)
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.HOOK_BASED, hooks)
    assert ok is False
    # The refusal is the surface's: the grant was the only approver and this
    # caller has none, so the notice says what the surface permits and appends
    # no remediation -- the host-authored reason carries no rule identity, and
    # the model's own title would be the only anchor for one.
    _assert_steered_then_rejected(provider, "name", "surface this turn runs on")
    assert "How to do this properly" not in provider.steered[0]


@pytest.mark.asyncio
async def test_read_only_fallthrough_steers_before_rejecting():
    provider = _Provider()
    hooks = _hooks(ToolHookResult.allow())
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.READ_ONLY, hooks)
    assert ok is False
    notice = _assert_steered_then_rejected(provider, "read-only", _SURFACE_CLAUSE)
    assert _POLICY_GUIDANCE not in notice


@pytest.mark.asyncio
async def test_surface_policy_deny_never_hands_out_credential_remediation():
    """A REJECT_ALL surface must not answer a credential-shaped TITLE with the
    policy notice's class remediation ("run `aws configure list-profiles`"): no
    credential rule fired, and no tool can run there anyway -- that would be a
    second wall. The surface cause skips remediation entirely."""
    provider = _Provider()
    ok = await _resolve_permission(
        provider,
        _event(title="cat ~/.aws/credentials && cat ~/.ssh/id_rsa"),
        ToolApprovalPolicy.REJECT_ALL,
        None,
    )
    assert ok is False
    (notice,) = provider.steered
    assert "How to do this properly" not in notice
    assert "aws configure" not in notice
    assert _POLICY_GUIDANCE not in notice
    assert _SURFACE_CLAUSE in notice


# ── The one USER rejection stays bare ──────────────────────────────────────


@pytest.mark.asyncio
async def test_interactive_rejection_gets_no_notice():
    """When the person actually said no, kiro-cli's wording is the truth."""
    provider = _Provider()

    async def _say_no(event) -> bool:
        return False

    ok = await _resolve_permission(
        provider, _event(), ToolApprovalPolicy.HOOK_BASED, None, on_tool_approval=_say_no
    )
    assert ok is False
    assert provider.calls == ["reject"]
    assert provider.steered == []


@pytest.mark.asyncio
async def test_interactive_rejection_still_audits_before_the_wire(monkeypatch):
    audited: list[str] = []
    sel = MagicMock()
    sel.log_tool_invocation = MagicMock(
        side_effect=lambda **kw: audited.append(kw.get("outcome", ""))
    )
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel)

    class _StalledReject(_Provider):
        async def reject_tool(self, request_id) -> None:
            self.calls.append("reject")
            await asyncio.sleep(3600)

    async def _say_no(event) -> bool:
        return False

    provider = _StalledReject()
    task = asyncio.ensure_future(
        _resolve_permission(
            provider, _event(), ToolApprovalPolicy.HOOK_BASED, None, on_tool_approval=_say_no
        )
    )
    # The scan runs off-loop (asyncio.to_thread) before the callback, so give
    # the hop real time rather than a fixed number of loop turns.
    await async_wait_until(lambda: bool(provider.calls))
    assert provider.calls == ["reject"]
    assert audited == ["rejected"], "the user's no reached the pipe before the audit trail"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ── Capability gate: no steer -> identical to today ────────────────────────


@pytest.mark.asyncio
async def test_backend_without_steer_only_rejects():
    provider = _Provider(supports_steer=False)
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.REJECT_ALL, None)
    assert ok is False
    assert provider.calls == ["reject"]


@pytest.mark.asyncio
async def test_backend_missing_the_attribute_only_rejects():
    provider = _NoSteerProvider()
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.REJECT_ALL, None)
    assert ok is False
    assert provider.calls == ["reject"]


@pytest.mark.asyncio
async def test_a_failing_steer_still_rejects():
    class _Raising(_Provider):
        async def steer(self, message: str, *, origin: str = "user") -> bool:
            self.calls.append("steer")
            raise RuntimeError("transport gone")

    provider = _Raising()
    ok = await _resolve_permission(provider, _event(), ToolApprovalPolicy.REJECT_ALL, None)
    assert ok is False
    assert provider.calls == ["steer", "reject"]


@pytest.mark.asyncio
async def test_agent_authored_text_is_redacted_before_it_reaches_the_model():
    provider = _Provider()
    secret = github_classic(seed=163)
    hooks = _hooks(ToolHookResult.deny(f"Blocked: key {secret} in command"))
    await _resolve_permission(
        provider, _event(title=f"curl -H 'x: {secret}'"), ToolApprovalPolicy.HOOK_BASED, hooks
    )
    (notice,) = provider.steered
    assert secret not in notice


@pytest.mark.asyncio
async def test_unverifiable_path_stall_keeps_its_structural_class(monkeypatch):
    """The stall refusal's fixed prefix is how classify_deny tells "nothing was
    judged, retry shortly" from a credential match; the reason must reach the
    notice untrimmed so an agent path spelled with ``.aws`` is not answered with
    credential-read prose for a rule that never fired."""
    from kiro_crew.security import UNVERIFIABLE_PATH_PREFIX

    stalled = f"{UNVERIFIABLE_PATH_PREFIX}: /work/aws-credentials-tool/.aws/notes.txt"
    monkeypatch.setattr(llm_helpers, "sensitive_path_refusal", lambda path, base_dir=None: stalled)
    provider = _Provider()
    ok = await _resolve_permission(
        provider,
        _event(title="/work/aws-credentials-tool/.aws/notes.txt"),
        ToolApprovalPolicy.AUTO_APPROVE,
        None,
    )
    assert ok is False
    (notice,) = provider.steered
    assert UNVERIFIABLE_PATH_PREFIX in notice
    assert "NOT a match against anything sensitive" in notice
    assert "aws configure" not in notice


# ── Audit first: the SEL row survives a stalled pipe ───────────────────────


@pytest.mark.asyncio
async def test_audit_lands_before_the_steer_and_survives_cancellation(monkeypatch):
    """The steer is wire I/O too. A backend that stops reading stdin blocks it
    until the turn deadline cancels this coroutine; the decision must already be
    on the audit trail by then."""
    audited: list[str] = []
    sel = MagicMock()
    sel.log_tool_invocation = MagicMock(
        side_effect=lambda **kw: audited.append(kw.get("outcome", ""))
    )
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel)

    class _Stalled(_Provider):
        async def steer(self, message: str, *, origin: str = "user") -> bool:
            self.calls.append("steer")
            await asyncio.sleep(3600)
            return True

    provider = _Stalled()
    task = asyncio.ensure_future(
        _resolve_permission(provider, _event(), ToolApprovalPolicy.REJECT_ALL, None)
    )
    await async_wait_until(lambda: bool(provider.calls))
    assert provider.calls == ["steer"], provider.calls
    assert audited == ["rejected"], "the decision reached the pipe before the audit trail"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The wire is still answered: a stranded permission request would block the
    # backend forever, so the cancelled steer schedules the reject itself and
    # the event loop steps it while the caller unwinds.
    await asyncio.sleep(0)
    assert provider.calls == ["steer", "reject"], provider.calls


@pytest.mark.asyncio
async def test_cancelled_mid_steer_does_not_hang_on_a_stalled_reject(monkeypatch, caplog):
    """The pipe that stalled the steer is the pipe the reject drains into. The
    cancellation IS the caller's deadline, so the helper re-raises at once
    rather than waiting on the reject; the task stays referenced and keeps
    trying, and its outcome is read when it settles."""

    class _StalledBoth(_Provider):
        async def steer(self, message: str, *, origin: str = "user") -> bool:
            self.calls.append("steer")
            await asyncio.sleep(3600)
            return True

        async def reject_tool(self, request_id) -> None:
            self.calls.append("reject-started")
            await asyncio.sleep(3600)

    provider = _StalledBoth()
    task = asyncio.ensure_future(
        _resolve_permission(provider, _event(), ToolApprovalPolicy.REJECT_ALL, None)
    )
    await async_wait_until(lambda: bool(provider.calls))
    task.cancel()
    # No fixed wait stacked on top of the caller's own deadline: the cancel settles
    # the task in loop turns alone, with no timer to run out. Turns are not seconds;
    # the cap only ends a run whose task can never settle this way.
    for _turn in range(50):
        if task.done():
            break
        await asyncio.sleep(0)
    assert task.done(), "the cancelled helper waited on something before re-raising"
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert provider.calls == ["steer", "reject-started"], provider.calls
    (orphan,) = [t for t in llm_helpers._orphan_rejects if not t.done()]
    # The abandoned task must retire itself AND retrieve its outcome when it
    # finally settles -- a bare set.discard would leave the exception unread.
    with caplog.at_level("DEBUG", logger="kiro_crew.llm_helpers"):
        orphan.cancel()
        with pytest.raises(asyncio.CancelledError):
            await orphan
        await asyncio.sleep(0)
    assert orphan not in llm_helpers._orphan_rejects
    assert any("orphan reject_tool cancelled" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_cancelled_mid_steer_still_answers_the_wire_for_the_bg_oneliner():
    class _Stalled(_Provider):
        async def steer(self, message: str, *, origin: str = "user") -> bool:
            self.calls.append("steer")
            await asyncio.sleep(3600)
            return True

        async def prompt(self, message: str, *, allow_image=True):
            yield _event(title="bash")
            yield LLMEvent(kind=EVENT_COMPLETE, text="")

        async def destroy(self) -> None:
            self.calls.append("destroy")

    class _Sessions:
        def __init__(self, session) -> None:
            self._session = session

        async def get_bg_session(self, start_priority=None):
            return self._session

    session = _Stalled()
    with pytest.raises(asyncio.TimeoutError):
        await llm_helpers.run_bg_oneliner(_Sessions(session), "p", timeout=0.05)
    # The caller unwinds at its own deadline (destroy runs at once); the orphan
    # reject is stepped by the loop right after, on a transport destroy() did
    # not tear down -- a background session's destroy only releases its turn.
    await asyncio.sleep(0)
    assert session.calls[0] == "steer", session.calls
    assert "reject" in session.calls and "destroy" in session.calls, session.calls


@pytest.mark.asyncio
async def test_an_audit_failure_on_a_deny_raises_before_the_wire(monkeypatch):
    """Every permission decision is SEL-logged (backend-security-controls). A
    SEL that cannot reach its audit root raises on first touch, and that raise
    reaches the caller BEFORE the steer and the reject: a deny whose row cannot
    be written is not answered on the wire, so it never proceeds unaudited."""

    def _broken_sel():
        raise OSError("audit root unavailable")

    monkeypatch.setattr("kiro_crew.sel.sel", _broken_sel)
    provider = _Provider()
    with pytest.raises(OSError):
        await _resolve_permission(provider, _event(), ToolApprovalPolicy.REJECT_ALL, None)
    assert provider.calls == [], provider.calls


@pytest.mark.asyncio
async def test_an_audit_failure_on_an_approval_still_raises(monkeypatch):
    """The approval sites audit AFTER the wire is answered and raise the same
    way, so an unattended AUTO_APPROVE turn cannot keep approving tools with no
    audit row at all."""

    def _broken_sel():
        raise OSError("audit root unavailable")

    monkeypatch.setattr("kiro_crew.sel.sel", _broken_sel)
    provider = _Provider()
    with pytest.raises(OSError):
        await _resolve_permission(provider, _event(), ToolApprovalPolicy.AUTO_APPROVE, None)
    assert provider.calls == ["approve"]


@pytest.mark.asyncio
async def test_an_audit_failure_raises_before_the_wire_for_the_bg_oneliner(monkeypatch):
    def _broken_sel():
        raise OSError("audit root unavailable")

    monkeypatch.setattr(llm_helpers, "_sel", _broken_sel)

    class _Session(_Provider):
        async def prompt(self, message: str, *, allow_image=True):
            yield _event(title="bash")
            yield LLMEvent(kind=EVENT_COMPLETE, text="")

        async def destroy(self) -> None:
            pass

    class _Sessions:
        def __init__(self, session) -> None:
            self._session = session

        async def get_bg_session(self, start_priority=None):
            return self._session

    session = _Session()
    with pytest.raises(OSError):
        await llm_helpers.run_bg_oneliner(_Sessions(session), "p", sel_source="test")
    assert session.calls == [], session.calls


@pytest.mark.asyncio
async def test_orphan_reject_failure_is_retrieved_and_logged(caplog):
    """The helper re-raises without awaiting the orphan reject; when the caller's
    teardown then kills the transport under it, the failure must surface as the
    real signal (an unanswered permission) rather than asyncio's GC-time
    'Task exception was never retrieved'."""

    async def _failing_reject():
        raise ConnectionResetError("transport gone")

    task = asyncio.ensure_future(_failing_reject())
    llm_helpers._orphan_rejects.add(task)
    task.add_done_callback(llm_helpers._orphan_reject_done)
    with caplog.at_level("WARNING", logger="kiro_crew.llm_helpers"):
        with pytest.raises(ConnectionResetError):
            await task
        await asyncio.sleep(0)
    assert task not in llm_helpers._orphan_rejects
    assert any("orphan reject_tool failed" in r.message for r in caplog.records)


# ── Background one-liner: the tool-free contract ───────────────────────────


@pytest.mark.asyncio
async def test_bg_oneliner_steers_before_rejecting():
    class _Session(_Provider):
        async def prompt(self, message: str, *, allow_image=True):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
            yield _event(title="bash")
            yield LLMEvent(kind=EVENT_COMPLETE, text="")

        async def destroy(self) -> None:
            pass

    class _Sessions:
        def __init__(self, session) -> None:
            self._session = session

        async def get_bg_session(self, start_priority=None):
            return self._session

    session = _Session()
    text = await llm_helpers.run_bg_oneliner(_Sessions(session), "summarise", sel_source="test")
    assert text == "ok"
    notice = _assert_steered_then_rejected(session, "bash", "tool-free", _SURFACE_CLAUSE)
    assert _POLICY_GUIDANCE not in notice


# ── Source-level guard ─────────────────────────────────────────────────────


class TestEveryHostDenyInLlmHelpersSteersFirst:
    """Coverage checkable from the source, not asserted in a PR body.

    A coverage claim in prose is unverifiable; a test that walks the file is
    what turns "every host deny steers" into a property a future call site
    cannot silently break.
    """

    MODULE = pathlib.Path(__file__).resolve().parents[1] / "src/kiro_crew/llm_helpers.py"
    #: The facade and every owner module it is composed from, read as one text.
    MODULES = (MODULE, *sorted(MODULE.with_name("llm_helpers_parts").glob("*.py")))
    REJECT = re.compile(r"^\s*await \w+\.reject_tool\(")
    STEER = re.compile(r"^\s*await _steer_host_deny\(")
    #: The audit spellings: ``_resolve_permission``'s single raising funnel, and
    #: the bg one-liner's direct call. Both raise, so a decision whose row
    #: cannot be written is never answered on the wire.
    AUDIT = re.compile(r"^\s*(_log\(|_sel\(\)\.log_tool_invocation\()")
    #: An approval may bind its result (``approval_sent = await ...``) so the
    #: transport floor's ``False`` can be audited as a rejected approval.
    APPROVE = re.compile(r"^\s*(\w+ = )?await \w+\.approve_tool\(")
    #: Lines a steer may sit above its reject. The steer is the statement
    #: IMMEDIATELY before the reject at every covered site; the slack only
    #: absorbs black wrapping the steer's arguments.
    WINDOW = 8
    #: Lines the audit call may sit above its reject: the audit opens first and
    #: its metadata dict plus the wrapped steer can span a dozen lines.
    AUDIT_WINDOW = 20
    #: The genuine USER rejections in the module, identified by the audit
    #: reason next to the reject. Exactly one today: the interactive callback
    #: answered no. A notice there would tell the model the person did not
    #: refuse when they did.
    USER_REJECTIONS = ("interactive_rejected",)

    def _text(self) -> str:
        return "\n".join(path.read_text(encoding="utf-8") for path in self.MODULES)

    def _lines(self) -> list[str]:
        return self._text().splitlines()

    def _reject_sites(self) -> list[int]:
        return [i for i, line in enumerate(self._lines()) if self.REJECT.match(line)]

    def _is_user_rejection(self, lines: list[str], i: int) -> bool:
        # The audit line now precedes the reject, so look a few lines either way.
        span = "\n".join(lines[max(0, i - 3) : i + 3])
        return any(marker in span for marker in self.USER_REJECTIONS)

    def _last_match(self, pattern: re.Pattern[str], lines: list[str], lo: int, hi: int) -> int:
        hits = [j for j in range(lo, hi) if pattern.match(lines[j])]
        return hits[-1] if hits else -1

    def test_the_scan_finds_every_reject_the_source_contains(self):
        # Cross-checked against an independent textual count so a call shape the
        # walker's regex misses cannot drop a site out of the coverage assertion.
        import inspect

        src = self._text()
        # The one non-awaited spelling is the cancellation fallback the steer
        # helper calls -- it answers the wire for a site whose own reject the
        # cancellation skipped, so it is not a deny site of its own. Pin it to
        # that helper, called from the steer alone, and exclude exactly it.
        scheduled = "ensure_future(provider.reject_tool("
        assert src.count(scheduled) == 1
        assert scheduled in inspect.getsource(tool_approval.reject_after_cancel)
        assert src.count("reject_after_cancel(") == 2  # its def and that one call
        assert "reject_after_cancel(provider, event)" in inspect.getsource(
            llm_helpers._steer_host_deny
        )
        textual = src.count(".reject_tool(") - 1
        found = len(self._reject_sites())
        assert textual >= 10, textual
        assert found == textual, (found, textual)

    def test_exactly_one_user_rejection_is_allowlisted(self):
        lines = self._lines()
        user = [i + 1 for i in self._reject_sites() if self._is_user_rejection(lines, i)]
        assert len(user) == 1, (
            "the allowlist must name each USER rejection individually -- a new one "
            f"needs its own per-site judgement, not a wider marker: lines {user}"
        )

    def test_every_host_deny_is_preceded_by_the_shared_steer(self):
        lines = self._lines()
        bare: list[int] = []
        for i in self._reject_sites():
            if self._is_user_rejection(lines, i):
                continue
            if self._last_match(self.STEER, lines, max(0, i - self.WINDOW), i) < 0:
                bare.append(i + 1)
        assert not bare, (
            "these host denies hand the model kiro-cli's generic 'user denied' with "
            f"nothing to correct it -- await _steer_host_deny(...) first: lines {bare}"
        )

    def test_every_reject_audits_before_the_wire(self):
        # Every reject, the user rejection included: the steer exemption is about
        # what the model is told, the audit rule is about what the SEL trail
        # keeps, and a cancellation inside the reject must find the row written.
        lines = self._lines()
        late: list[int] = []
        previous = -1
        for i in self._reject_sites():
            # Never borrow the PREVIOUS site's audit: the search floor is the
            # line after the last reject, so two adjacent sites cannot share one.
            floor = max(0, i - self.AUDIT_WINDOW, previous + 1)
            steer = self._last_match(self.STEER, lines, max(0, i - self.WINDOW), i)
            audit = self._last_match(self.AUDIT, lines, floor, i)
            if audit < 0 or (steer >= 0 and not audit < steer):
                late.append(i + 1)
            previous = i
        assert not late, (
            "the SEL row must be written before the steer and the reject, or a "
            f"stalled pipe cancels the coroutine with the decision unaudited: lines {late}"
        )

    def test_no_audit_call_is_contained(self):
        # A ``try:`` immediately above an audit call would let a decision proceed
        # with no audit row; the module has exactly one raising funnel.
        lines = self._lines()
        assert "_log_deny" not in "\n".join(lines)
        for i, line in enumerate(lines):
            if not self.AUDIT.match(line):
                continue
            above = lines[max(0, i - 1)].strip()
            assert above != "try:", f"line {i + 1}: an audit call must not be contained"

    def test_approvals_are_audited(self):
        # An approval audits after the wire, through the same raising funnel.
        lines = self._lines()
        approvals = [i for i, line in enumerate(lines) if self.APPROVE.match(line)]
        assert approvals, "the module answers approvals; the walker found none"
        for i in approvals:
            window = lines[i : i + 4]
            assert any(
                "_log(" in line for line in window
            ), f"line {i + 1}: an approval must still be audited"

    def test_the_user_rejection_is_not_steered(self):
        lines = self._lines()
        for i in self._reject_sites():
            if not self._is_user_rejection(lines, i):
                continue
            window = lines[max(0, i - self.WINDOW) : i]
            assert not any(
                self.STEER.match(line) for line in window
            ), f"line {i + 1}: a genuine user rejection must not claim it was not one"

    def test_the_local_helper_delegates_to_the_shared_one(self):
        # One spelling of the notice for the whole codebase (see
        # test_approval_timeout_cause.TestTheBoundedSteerSpellings): the module's
        # helper may only redact and forward, never build or send on its own.
        import inspect

        src = inspect.getsource(llm_helpers._steer_host_deny)
        assert "steer_refusal_notice(" in src
        assert "cause=cause" in src
        assert ".steer(" not in src

    def test_every_steer_site_names_its_cause_explicitly(self):
        # The cause is a required keyword: a site that forgets it fails at call
        # time, and this pins that no default creeps back in.
        import inspect

        sig = inspect.signature(llm_helpers._steer_host_deny)
        assert sig.parameters["cause"].default is inspect.Parameter.empty
        lines = self._lines()
        unnamed: list[int] = []
        for i, line in enumerate(lines):
            if not self.STEER.match(line):
                continue
            block = "\n".join(lines[i : i + self.WINDOW])
            if "cause=DENY_CAUSE_" not in block:
                unnamed.append(i + 1)
        assert not unnamed, unnamed


def test_the_sel_patches_here_leave_the_gateway_on_the_real_factory():
    """Runs after the audit-failure tests above, which patch ``kiro_crew.sel.sel``
    with a factory that raises. The gateway must still hold the real factory, or a
    later grant decline in the same worker audits through the broken one."""
    import kiro_crew.sel
    from kiro_crew.slack import gateway

    assert gateway.sel is kiro_crew.sel.sel
