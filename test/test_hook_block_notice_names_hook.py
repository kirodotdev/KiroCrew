"""A PreToolUse hook's block is named as that hook, not as a Kiro Crew safety policy.

The hook's own stderr is its author's words. The notice names the hook (redacted,
one line, capped) and derives no rule id, class remediation or credential hint
from those words, because a class guessed from a hook's text does not fit the call
it refused. A refusal by a shipped deny rule keeps its rule id and remediation.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_hook_store,
    _make_slot,
    _make_state,
    _patch_stats,
    _permission_event,
    _set_stream,
)

from kiro_crew import deny_notice
from kiro_crew.constants import DENY_CAUSE_POLICY
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.state_parts.injected_turns import build_refusal_recovery_prompt
from kiro_crew.deny_notice import build_refusal_steer_notice
from kiro_crew.hook_runtime.script_hooks import ScriptHookResult
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ToolHookResult
from kiro_crew.rejection_reason import REJECTION_REASON_MAX_CHARS
from kiro_crew.security.denied_rules import DENY_REASON_PREFIX
from kiro_crew.testing.synthetic_credentials import aws_secret

#: A hook message whose words the deny classifier links to AWS credentials.
_HOOK_TEXT = "Blocked by a test rule: commands that name the aws credentials file are refused"
_POLICY_WORDS = "blocked by a Kiro Crew safety policy"
_REMEDIATION = "How to do this properly"
#: A shipped catalog rule with an AWS-credential class, named by its id.
_SHIPPED_RULE = "credential-exfil-python-boto3-get-credentials"


def test_a_hook_block_names_the_hook_and_guesses_no_remediation():
    # On main the same reason, with no hook named, is answered with AWS prose.
    unnamed = build_refusal_steer_notice("cat notes.md", _HOOK_TEXT, cause=DENY_CAUSE_POLICY)
    assert _REMEDIATION in unnamed and _POLICY_WORDS in unnamed
    named = build_refusal_steer_notice(
        "cat notes.md", _HOOK_TEXT, cause=DENY_CAUSE_POLICY, hook_name="no-cred-words"
    )
    assert 'blocked by a PreToolUse hook set up for this chat ("no-cred-words")' in named
    assert _POLICY_WORDS not in named
    assert _REMEDIATION not in named
    assert "blocked by rule" not in named
    # The parts that correct the attribution stay.
    assert "This was NOT a user action" in named
    assert f"Blocked: cat notes.md: {_HOOK_TEXT}" in named


def test_a_shipped_rule_refusal_keeps_its_rule_id_and_remediation():
    reason = f"{DENY_REASON_PREFIX}{_SHIPPED_RULE}"
    notice = build_refusal_steer_notice("python3 x.py", reason, cause=DENY_CAUSE_POLICY)
    assert f"blocked by rule {_SHIPPED_RULE}" in notice
    assert _REMEDIATION in notice
    assert _POLICY_WORDS in notice


def test_the_hook_name_is_read_from_the_block_marker():
    assert chat_runner._pre_tool_block_hook_name([f"BLOCKED:my-hook:{_HOOK_TEXT}"]) == "my-hook"
    # The gateway's own marker names no hook.
    assert chat_runner._pre_tool_block_hook_name(["BLOCKED:system:hooks unreadable"]) == ""
    assert chat_runner._pre_tool_block_hook_name(["ok", "BLOCKED:x:"]) == ""
    assert chat_runner._pre_tool_block_hook_name(None) == ""


def test_the_hook_name_is_redacted_one_line_and_capped():
    secret = aws_secret(seed=31)
    name = chat_runner._redacted_hook_name(
        [f"BLOCKED:aws_secret_access_key={secret}\nnext:{_HOOK_TEXT}"]
    )
    assert secret not in name
    assert "\n" not in name
    long = chat_runner._redacted_hook_name([f"BLOCKED:{'n' * 300}:{_HOOK_TEXT}"])
    assert len(long) == chat_runner._HOOK_NAME_MAX and long.endswith("…")


def _hook_result(**kw):
    return ScriptHookResult(
        hook_id="h1", hook_name="no-cred-words", event=HOOK_EVENT_PRE_TOOL_USE, **kw
    )


async def _steered_for(tmp_path, result) -> str:
    """The notice a dashboard turn steers when its PreToolUse hook returns *result*."""
    hook_store = _make_hook_store()
    hook_store.fire = AsyncMock(return_value=[result])
    state, client = _make_state(
        tmp_path,
        context_builder=_context_builder(ToolHookResult.auto_approve()),
        hook_store=hook_store,
    )
    _set_stream(client, [_permission_event(), _complete_event()])
    with _patch_stats():
        await _run_chat(state, _make_slot(), "hello")
    client.reject_tool.assert_called_once()
    steered = [str(c.args[0]) for c in client.steer.call_args_list if c.args]
    return next(s for s in steered if "[Kiro Crew host notice]" in s)


@pytest.mark.asyncio
async def test_a_turn_names_the_hook_that_blocked_it(tmp_path):
    notice = await _steered_for(tmp_path, _hook_result(exit_code=2, stderr=_HOOK_TEXT))
    assert '("no-cred-words")' in notice
    assert _REMEDIATION not in notice and _POLICY_WORDS not in notice


@pytest.mark.asyncio
async def test_a_hook_a_shipped_rule_refused_to_run_keeps_the_rules_notice(tmp_path):
    # The policy refused the hook itself: the rule is the cause, so it is named.
    refused = _hook_result(exit_code=2, refused=True, error=f"{DENY_REASON_PREFIX}{_SHIPPED_RULE}")
    notice = await _steered_for(tmp_path, refused)
    assert f"blocked by rule {_SHIPPED_RULE}" in notice
    assert _REMEDIATION in notice and _POLICY_WORDS in notice
    assert "no-cred-words" not in notice


class _Client:
    supports_refusal_steer = True

    def __init__(self) -> None:
        self.steered: list[str] = []
        self.rejects = 0
        self.reasons: list[str] = []

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        self.steered.append(message)
        return True

    async def reject_tool(self, request_id, **kwargs) -> None:
        self.rejects += 1
        self.reasons.append(kwargs.get("reason", ""))


class _Slot:
    agent = "kirocrew"

    def __init__(self) -> None:
        self.rows: list[tuple[str, str]] = []

    def append(self, role, content, cls, **kw):
        self.rows.append((role, content))


class _Event:
    title = "cat notes.md"
    tool_kind = "execute"
    request_id = "req-1"
    tool_call_id = ""


@pytest.mark.asyncio
async def test_a_hook_block_steers_the_named_notice(monkeypatch):
    monkeypatch.setattr(chat_runner, "sel", lambda: MagicMock())
    client, slot, notices = _Client(), _Slot(), []
    await chat_runner._reject_hook_blocked(
        client,
        slot,
        _Event(),
        session_key="s",
        pre_hook_results=[f"BLOCKED:no-cred-words:{_HOOK_TEXT}"],
        refusal_reasons=[],
        refusal_notices=notices,
    )
    [notice] = client.steered
    assert '("no-cred-words")' in notice
    assert _REMEDIATION not in notice and _POLICY_WORDS not in notice
    assert client.rejects == 1
    assert notices == [notice]


# ── The rejection reason and the recovery continuation name the hook too ──

_HOOK_CLAUSE = 'blocked by a PreToolUse hook set up for this chat ("no-cred-words")'
#: ``deny_notice.DENY_CAUSE_HOOK_BLOCK``, spelled out so the module imports without it.
DENY_CAUSE_HOOK_BLOCK = "hook_block"


def test_the_rejection_reason_names_the_hook_and_a_policy_keeps_its_sentence():
    named = deny_notice.host_reject_reason(_HOOK_TEXT, hook_name="no-cred-words")
    assert named.startswith("Not the user:") and _HOOK_CLAUSE in named
    assert "safety policy" not in named
    assert named.endswith(f"Reason: {_HOOK_TEXT}")
    # No hook named (a deny rule, or the gateway's `system` marker): the policy sentence.
    assert _POLICY_WORDS in deny_notice.host_reject_reason(_HOOK_TEXT)
    # The cap still holds with a long name and a long reason.
    long = deny_notice.host_reject_reason("x" * 5000, hook_name="n" * 80)
    assert len(long) <= REJECTION_REASON_MAX_CHARS


class _KasEvent(_Event):
    takes_rejection_reason = True  # a KAS request whose one-time Deny takes a reason


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", ["no-cred-words", "system"])
async def test_a_hook_block_on_kas_sends_a_reason_that_names_the_hook(monkeypatch, marker):
    monkeypatch.setattr(chat_runner, "sel", lambda: MagicMock())
    client, causes, reasons = _Client(), {}, []
    await chat_runner._reject_hook_blocked(
        client,
        _Slot(),
        _KasEvent(),
        session_key="s",
        pre_hook_results=[f"BLOCKED:{marker}:{_HOOK_TEXT}"],
        refusal_reasons=reasons,
        refusal_notices=[],
        refusal_causes=causes,
    )
    [reason] = client.reasons
    [notice] = client.steered
    if marker == "system":
        # The gateway's own marker: the policy sentence, as on main, and no hook cause.
        assert _POLICY_WORDS in reason and _POLICY_WORDS in notice
        assert causes == {}
    else:
        # One cause in both texts the model reads.
        assert _HOOK_CLAUSE in reason and _HOOK_CLAUSE in notice
        assert "safety policy" not in reason
        assert causes == {reasons[0]: DENY_CAUSE_HOOK_BLOCK}


@pytest.mark.asyncio
@pytest.mark.parametrize("raised", [False, True])
async def test_a_session_others_read_is_told_neither_the_hooks_name_nor_its_words(
    monkeypatch, raised
):
    """A Webex space's one session answers every member, so a later reply could repeat them."""
    audit = MagicMock()
    monkeypatch.setattr(chat_runner, "sel", lambda: audit)
    client, reasons, causes = _Client(), [], {}
    refused = {
        "session_key": "webex:kirocrew:forum:space:R1",
        "refusal_reasons": reasons,
        "refusal_notices": [],
    }
    if raised:
        await chat_runner._reject_hook_error(
            client, _Slot(), _KasEvent(), error=_HOOK_TEXT, **refused
        )
        assert audit.log_tool_invocation.call_args.kwargs["error"] == _HOOK_TEXT
    else:
        await chat_runner._reject_hook_blocked(
            client,
            _Slot(),
            _KasEvent(),
            pre_hook_results=[f"BLOCKED:no-cred-words:{_HOOK_TEXT}"],
            refusal_causes=causes,
            **refused,
        )
    assert client.rejects == 1
    [notice], [reason] = client.steered, client.reasons
    for told in (notice, reason, build_refusal_recovery_prompt(reasons, causes=causes)):
        assert _HOOK_TEXT not in told and "no-cred-words" not in told
        assert "because other people read it" in told
    assert "PreToolUse hook" in notice and "PreToolUse hook" in reason


@pytest.mark.asyncio
@pytest.mark.parametrize("session_key", ["s", "webex:kirocrew:forum:space:R1"])
async def test_hooks_that_could_not_be_read_are_no_hooks_block(monkeypatch, session_key):
    """No hook ran and no rule judged it: the notice, the reason, the card's line and the recovery."""
    monkeypatch.setattr(chat_runner, "sel", lambda: MagicMock())
    client, slot, reasons, causes = _Client(), _Slot(), [], {}
    await chat_runner._reject_hook_blocked(
        client,
        slot,
        _KasEvent(),
        session_key=session_key,
        pre_hook_results=["BLOCKED:system:the project's .kiro/hooks/a.json could not be read"],
        refusal_reasons=reasons,
        refusal_notices=[],
        refusal_causes=causes,
    )
    [notice], [reason] = client.steered, client.reasons
    for told in (notice, reason):
        assert "own checks of it failed to run" in told
    recovery = build_refusal_recovery_prompt(reasons, causes=causes)
    for told in (notice, reason, recovery):
        assert "blocked by a" not in told and _POLICY_WORDS not in told
        assert ("a.json" in told) is (session_key == "s")
    assert causes == {reasons[0]: "check_failed"}


@pytest.mark.asyncio
@pytest.mark.parametrize("session_key", ["s", "webex:kirocrew:forum:space:R1"])
@pytest.mark.parametrize("marker", ["timed out", "refused to run"])
async def test_a_hook_with_no_verdict_is_not_said_to_block(monkeypatch, session_key, marker):
    """It timed out, or a rule refused to run it: neither is the hook's own block."""
    monkeypatch.setattr(chat_runner, "sel", lambda: MagicMock())
    client, reasons, causes = _Client(), [], {}
    result = (
        deny_notice.HostSaid("BLOCKED:lint:Timed out after 5s", "check_failed")
        if marker == "timed out"
        else "BLOCKED:system:Blocked by security policy: a rule"
    )
    await chat_runner._reject_hook_blocked(
        client,
        _Slot(),
        _KasEvent(),
        session_key=session_key,
        pre_hook_results=[result],
        refusal_reasons=reasons,
        refusal_notices=[],
        refusal_causes=causes,
    )
    [notice], [reason] = client.steered, client.reasons
    for told in (notice, reason):
        assert "blocked by a PreToolUse hook" not in told
        assert ("own checks of it failed to run" in told) is (marker == "timed out")
        assert ("lint" in told) is (marker == "timed out" and session_key == "s")
    assert causes == ({reasons[0]: "check_failed"} if marker == "timed out" else {})


@pytest.mark.asyncio
@pytest.mark.parametrize("session_key", ["s", "webex:kirocrew:forum:space:R1"])
@pytest.mark.parametrize("order", [1, -1])
async def test_a_hooks_verdict_is_told_before_one_that_gave_none(monkeypatch, session_key, order):
    """Every matching hook runs: one timing out beside a real block does not hide the block."""
    monkeypatch.setattr(chat_runner, "sel", lambda: MagicMock())
    client, reasons, causes = _Client(), [], {}
    slow = deny_notice.HostSaid("BLOCKED:slow:Timed out after 5s", "check_failed")
    guard = "BLOCKED:guard:no writes to prod"
    # The same call twice: the slow hook beside a real block, then the slow hook alone.
    for results in ([slow, guard][::order], ["BLOCKED:", slow][::order]):
        await chat_runner._reject_hook_blocked(
            client,
            _Slot(),
            _KasEvent(),
            session_key=session_key,
            pre_hook_results=results,
            refusal_reasons=reasons,
            refusal_notices=[],
            refusal_causes=causes,
        )
    for told in (client.steered[0], client.reasons[0]):
        assert "blocked by a PreToolUse hook" in told and "Timed out" not in told
        assert ("no writes to prod" in told) is (session_key == "s")
        assert ("guard" in told) is (session_key == "s")
    for told in (client.steered[1], client.reasons[1]):
        assert ("slow: Timed out" in told) is (session_key == "s")
        assert (
            "blocked by a PreToolUse hook" not in told and "own checks of it failed to run" in told
        )
    assert [causes[r] for r in reasons] == [DENY_CAUSE_HOOK_BLOCK, "check_failed"]


@pytest.mark.asyncio
async def test_a_hook_refusal_of_any_cause_is_answered_in_a_shared_chat(monkeypatch):
    monkeypatch.setattr(chat_runner, "sel", lambda: MagicMock())
    client = _Client()
    await chat_runner._reject_hook_blocked(
        client,
        _Slot(),
        _KasEvent(),
        session_key="webex:kirocrew:forum:space:R1",
        pre_hook_results=[deny_notice.HostSaid("BLOCKED:guard:secret words", "turn_ended")],
        refusal_reasons=[],
        refusal_notices=[],
    )
    assert client.rejects == 1
    assert "guard" not in client.reasons[0] and "secret words" not in client.reasons[0]


def test_a_recovery_reads_a_failed_check_from_the_words_alone():
    refusal = ("ls", "Blocked: the tool security gate could not be consulted")
    assert "not judged by a safety policy" in build_refusal_recovery_prompt([refusal])


def test_the_recovery_continuation_names_the_hook():
    assert getattr(deny_notice, "DENY_CAUSE_HOOK_BLOCK", None) == DENY_CAUSE_HOOK_BLOCK
    hook = ("cat notes.md", _HOOK_TEXT)
    shipped = ("python3 x.py", f"{DENY_REASON_PREFIX}{_SHIPPED_RULE}")
    only_hook = build_refusal_recovery_prompt([hook], causes={hook: DENY_CAUSE_HOOK_BLOCK})
    assert "blocked by a PreToolUse hook set up for this chat" in only_hook
    assert "safety policy" not in only_hook
    assert _REMEDIATION not in only_hook
    assert "Calls the gateway refused without judging them" not in only_hook
    both = build_refusal_recovery_prompt([hook, shipped], causes={hook: DENY_CAUSE_HOOK_BLOCK})
    assert "a Kiro Crew safety policy or a PreToolUse hook set up for this chat" in both
    # The shipped rule's remediation stays; none is guessed for the hook.
    assert both.count(_REMEDIATION) == 1
    # A hook's words that spell a catalog rule do not make it one.
    spelled = ("cat notes.md", f"{DENY_REASON_PREFIX}{_SHIPPED_RULE}")
    named = build_refusal_recovery_prompt([spelled], causes={spelled: DENY_CAUSE_HOOK_BLOCK})
    assert "blocked by rule" not in named
    # A turn with no hook cause reads as on main.
    assert _POLICY_WORDS in build_refusal_recovery_prompt([hook])
