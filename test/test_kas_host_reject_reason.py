"""A rejection Kiro Crew makes itself tells KAS's model "not the user" in the tool result.

KAS reads ``_meta.kiro.rejectionReason`` on its one-time Deny and puts it after its
own fixed "The user rejected this tool call:". A host refusal sends Crew's own
reason there (``deny_notice.host_reject_reason``), so the correction arrives in the
same message as the engine's words instead of only in a steer the model may read
after its next tool call. A person's own rejection and every other harness are
unchanged, and the host reason is never handled as someone's typed words.
"""

from __future__ import annotations

import dataclasses
import json
from unittest.mock import MagicMock

import pytest
from acp_runtime_helpers import _make_runtime, _register
from turn_harness import REJECTED_ONCE, ScriptedProvider, TurnScript, run_turn

from kiro_crew import deny_notice
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT, DENY_CAUSE_POLICY
from kiro_crew.dashboard.chat_turn import deny_chokepoints
from kiro_crew.rejection_reason import REJECTION_REASON_MAX_CHARS, rejection_reason_text
from kiro_crew.testing.synthetic_credentials import aws_secret

#: The words the reason opens with (``deny_notice.HOST_REJECT_REASON_OPENER``), spelled
#: out so this module still imports, and its tests fail rather than error, without the fix.
HOST_REJECT_REASON_OPENER = "Not the user:"
_RULE_LINE = "Blocked by a test rule: run pytest with -o addopts="
#: A synthetic secret the redactor masks: it must never reach the engine's reason.
_SECRET = aws_secret(seed=23)
#: What the steered notice says of a bare reject's tool result, and must not say
#: of one that carries Crew's reason.
_GENERIC_CLAIM = "is generic and wrong about who denied it"


def _event(*, takes: bool, request_id: str = "req-1") -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title="pytest -q",
        tool_kind="execute",
        takes_rejection_reason=takes,
    )


# ── The reason itself ──


def test_the_reason_opens_by_overruling_the_engine_prefix_and_names_the_rule():
    text = deny_notice.host_reject_reason(
        f"{_RULE_LINE}\nsecond line of detail", cause=DENY_CAUSE_POLICY
    )
    assert deny_notice.HOST_REJECT_REASON_OPENER == HOST_REJECT_REASON_OPENER
    assert text.startswith(f"{HOST_REJECT_REASON_OPENER} Kiro Crew refused this call itself;")
    assert "blocked by a Kiro Crew safety policy before any of it ran" in text
    assert text.endswith(f"Reason: {_RULE_LINE}")
    assert "second line" not in text


def test_the_reason_names_a_non_policy_cause_in_its_own_words():
    text = deny_notice.host_reject_reason("unanswered for 600s", cause=DENY_CAUSE_APPROVAL_TIMEOUT)
    assert "its approval prompt expired unanswered" in text
    assert "safety policy" not in text


def test_the_reason_is_redacted_and_fits_what_the_sender_accepts():
    text = deny_notice.host_reject_reason(f"blocked: aws_secret_access_key={_SECRET} " + "x" * 5000)
    assert _SECRET not in text
    assert len(text) <= REJECTION_REASON_MAX_CHARS
    # The sender refuses an over-long reason rather than cutting it: this one is sent.
    assert rejection_reason_text(text) == text


def test_only_an_event_that_takes_a_reason_gets_one():
    assert deny_notice.host_reject_kwargs(_event(takes=True), _RULE_LINE)["reason"].startswith(
        HOST_REJECT_REASON_OPENER
    )
    assert deny_notice.host_reject_kwargs(_event(takes=False), _RULE_LINE) == {}
    # A test double's truthy attribute is not a request that takes a reason.
    assert deny_notice.host_reject_kwargs(MagicMock(), _RULE_LINE) == {}


# ── The dashboard's hook-block chokepoint ──


class _Client:
    supports_refusal_steer = True

    def __init__(self) -> None:
        self.rejects: list[tuple[object, dict]] = []

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        return True

    async def reject_tool(self, request_id, **kwargs) -> None:
        self.rejects.append((request_id, kwargs))


class _Slot:
    agent = "kirocrew"

    def __init__(self) -> None:
        self.rows: list[tuple[str, str]] = []

    def append(self, role, content, cls, **kw):
        self.rows.append((role, content))


@pytest.mark.asyncio
@pytest.mark.parametrize("takes", [True, False])
async def test_a_hook_block_sends_the_host_reason_where_it_is_taken(monkeypatch, takes):
    monkeypatch.setattr(deny_chokepoints, "sel", lambda: MagicMock(), raising=False)
    client, slot = _Client(), _Slot()
    await deny_chokepoints._reject_hook_blocked(
        client,
        slot,
        _event(takes=takes),
        session_key="s",
        pre_hook_results=[f"BLOCKED:rule:{_RULE_LINE}"],
        refusal_reasons=[],
        refusal_notices=[],
    )
    [(request_id, kwargs)] = client.rejects
    assert request_id == "req-1"
    if takes:
        assert kwargs["reason"].startswith(HOST_REJECT_REASON_OPENER)
        assert kwargs["reason"].endswith(_RULE_LINE)
    else:
        assert kwargs == {}
    # The rows the person sees never carry the reason as anyone's words.
    assert not any(HOST_REJECT_REASON_OPENER in content for _, content in slot.rows)


# ── A dashboard turn: host auto-decline vs. the person's own rejection ──


class _ReasonProvider(ScriptedProvider):
    """The scripted provider, also recording the reason a reject carried."""

    async def reject_tool(self, request_id, reason: str = "") -> None:
        self.record("reject_tool", request_id, reason)


def _script(*, answers: dict[str, str] | None = None) -> TurnScript:
    prompt = dataclasses.replace(_event(takes=True), title="fs_write", tool_kind="edit")
    return TurnScript(
        events=[
            prompt,
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="after the denial"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ],
        answers=answers or {},
        provider=_ReasonProvider,
    )


def _everything_shown(record) -> str:
    return json.dumps(
        [
            [dict(row) for row in record.history_rows],
            [dict(row) for row in record.window],
            [repr(frame.payload) for frame in record.ws_frames],
            [repr(call) for call in record.audit_events],
        ],
        default=repr,
    )


@pytest.mark.asyncio
async def test_an_expired_approval_sends_the_host_reason_and_not_as_a_person(monkeypatch):
    forgotten: list[object] = []
    monkeypatch.setattr(
        "kiro_crew.slack.turn_requester.forget_turn_requester", lambda slot: forgotten.append(slot)
    )
    record = await run_turn(_script())
    [reject] = [call for call in record.calls("reject_tool") if call.args[0] == "req-1"]
    reason = reject.args[1]
    assert reason.startswith(HOST_REJECT_REASON_OPENER)
    assert "its approval prompt expired unanswered" in reason
    # The notice steered before it does not call that tool result generic.
    notices = [call.args[0] for call in record.calls("steer")]
    assert notices and all(_GENERIC_CLAIM not in notice for notice in notices)
    # Not the branch that treats a sent reason as someone else's words.
    assert forgotten == []
    # No card, transcript row, broadcast or audit field shows it.
    assert HOST_REJECT_REASON_OPENER not in _everything_shown(record)


@pytest.mark.asyncio
async def test_the_persons_own_reject_is_unchanged():
    record = await run_turn(_script(answers={"req-1": REJECTED_ONCE}))
    [reject] = [call for call in record.calls("reject_tool") if call.args[0] == "req-1"]
    # No typed reason: the bare reject, and never Crew's "not the user".
    assert reject.args[1] == ""


# ── The transport: KAS only ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend",
    [
        ACP_BACKEND_KAS,
        ACP_BACKEND_KIRO,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_OPENCODE,
    ],
)
async def test_a_handle_refusal_carries_the_reason_on_kas_only(backend):
    rt, _, proc = _make_runtime()
    rt._acp_backend = backend
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle._permission_options[7] = {"once": "accept", "reject": "reject"}
    event = dataclasses.replace(_event(takes=True), request_id=7)
    await handle._reject_with_host_notice(event, _RULE_LINE, cause=DENY_CAUSE_POLICY)
    frames = [json.loads(call.args[0].decode()) for call in proc.stdin.write.call_args_list]
    sent = frames[-1]["result"]
    assert sent["outcome"] == {"outcome": "selected", "optionId": "reject"}
    # The steered notice (on a backend that takes one) agrees with that reject.
    notices = [f["params"]["message"] for f in frames if f.get("method") == "_session/steer"]
    if backend == ACP_BACKEND_KAS:
        assert sent["_meta"]["kiro"]["rejectionReason"].startswith(HOST_REJECT_REASON_OPENER)
        assert notices and all(_GENERIC_CLAIM not in n for n in notices)
    else:
        assert "_meta" not in sent


# ── The steered notice: no "generic" claim when the reason went out ──


@pytest.mark.parametrize("reason_sent", [True, False])
def test_the_notice_calls_the_tool_result_generic_only_when_it_is(reason_sent):
    notice = deny_notice.build_refusal_steer_notice(
        "pytest -q", _RULE_LINE, reason_sent=reason_sent
    )
    if reason_sent:
        assert _GENERIC_CLAIM not in notice
        assert deny_notice.RESULT_CARRIES_REASON_NOTE in notice
    else:
        assert f'{_GENERIC_CLAIM} — on kiro-cli it reads "User denied tool execution"' in notice
        assert deny_notice.RESULT_CARRIES_REASON_NOTE not in notice


class _SteerClient(_Client):
    def __init__(self) -> None:
        super().__init__()
        self.steers: list[str] = []

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        self.steers.append(message)
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize("takes", [True, False])
async def test_a_hook_block_notice_matches_the_reject_it_precedes(monkeypatch, takes):
    monkeypatch.setattr(deny_chokepoints, "sel", lambda: MagicMock(), raising=False)
    client = _SteerClient()
    await deny_chokepoints._reject_hook_blocked(
        client,
        _Slot(),
        _event(takes=takes),
        session_key="s",
        pre_hook_results=[f"BLOCKED:rule:{_RULE_LINE}"],
        refusal_reasons=[],
        refusal_notices=[],
    )
    [notice] = client.steers
    [(_, kwargs)] = client.rejects
    assert bool(kwargs) is takes
    assert (_GENERIC_CLAIM in notice) is not takes


@pytest.mark.asyncio
async def test_a_host_steer_passes_on_that_the_reason_went_out(monkeypatch):
    from kiro_crew.llm_helpers_parts import tool_approval

    client = _SteerClient()
    await tool_approval._steer_host_deny(
        client, _event(takes=True), _RULE_LINE, cause=DENY_CAUSE_POLICY, reason_sent=True
    )
    [notice] = client.steers
    assert _GENERIC_CLAIM not in notice
