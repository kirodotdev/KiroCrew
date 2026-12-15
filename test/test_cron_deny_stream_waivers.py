"""A cron run's allowed deny rules, carried by ``stream_and_collect`` itself.

The waivers a run's owner allowed reach the real permission resolver and the real
hook gate through ``stream_and_collect``: no step between them is patched. A call
a native sub-agent made gets none of them, and its refusal is told as one no
allow could reach.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from denied_builtins_on import manager_with_builtins_on

from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import cron_deny_allow
from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_SUBAGENT_ACTIVITY,
    LLMEvent,
)
from kiro_crew.security.deny_waiver import deny_reason_key

_COMMAND = "terraform destroy -auto-approve"
_CALL = "call-1"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (config_dir() / ".vault").mkdir(parents=True)


@pytest.fixture()
def audit_ok(monkeypatch):
    """Record every ``deny_exception`` a waiver writes, and report each written."""
    written: list[str] = []

    def _emit(_tool: Any, key: str, mechanism: str = "") -> bool:
        written.append(key)
        return True

    monkeypatch.setattr("kiro_crew.security.deny_gate._emit_deny_exception_event", _emit)
    return written


def _key() -> str:
    """The deny-rule key the built-in rules refuse the command under."""
    refused = manager_with_builtins_on().on_tool_call(_COMMAND, command=_COMMAND, is_shell=True)
    key = deny_reason_key(refused.reason or "")
    assert key
    return key


def _job() -> SimpleNamespace:
    return SimpleNamespace(
        id="job1",
        message="nightly teardown",
        agent_id="",
        agent_sequence=[],
        script="",
        command="",
        deny_rule_allows=[],
        deny_rule_allows_pin="",
    )


def _allowed_job(key: str) -> SimpleNamespace:
    """A job whose owner allowed *key* through the owner's own route."""
    job = _job()
    pin, staged = cron_deny_allow.mint_allows(job, [key], revoke=False)
    assert cron_deny_allow.commit_allows(job.id, staged)
    job.deny_rule_allows, job.deny_rule_allows_pin = [key], pin
    return job


def _request(**fields: Any) -> LLMEvent:
    params = {"command": _COMMAND}
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=_COMMAND,
        request_id="r1",
        tool_call_id=_CALL,
        tool_kind="execute",
        tool_input=json.dumps(params),
        raw_tool_params=params,
        raw_params_trusted=True,
        child_calls_marked=True,
        **fields,
    )


class _Provider:
    """A transport that carries waivers to its floor and records each answer."""

    def __init__(self, *events: LLMEvent) -> None:
        self._events = events
        self.answers: list[tuple[str, dict[str, Any]]] = []

    async def approve_tool(self, request_id: str, **kwargs: Any) -> bool:
        self.answers.append(("approve", kwargs))
        return True

    async def reject_tool(self, request_id: str, **kwargs: Any) -> None:
        self.answers.append(("reject", kwargs))

    async def stream(self, message: str) -> AsyncIterator[LLMEvent]:
        for event in self._events:
            yield event
        yield LLMEvent(kind=EVENT_COMPLETE, text="")


async def _run(provider: _Provider, waivers: frozenset[str]) -> list[tuple[str, str, bool]]:
    hits: list[tuple[str, str, bool]] = []
    await stream_and_collect(
        provider,  # type: ignore[arg-type]
        "q",
        approval_policy=ToolApprovalPolicy.AUTO_APPROVE,
        hooks=manager_with_builtins_on(),
        retry_transient=False,
        session_key="cron:job1",
        unattended=True,
        deny_waivers=waivers,
        on_deny_hit=lambda what, why, waivable: hits.append((what, why, waivable)),
    )
    return hits


@pytest.mark.asyncio
async def test_a_cron_runs_allowed_rule_approves_the_call_through_the_stream(
    home, audit_ok
) -> None:
    key = _key()
    waivers = cron_deny_allow.run_waivers(_allowed_job(key))
    assert waivers == frozenset({key})
    provider = _Provider(_request())
    hits = await _run(provider, waivers)
    assert provider.answers == [("approve", {"deny_waivers": waivers})]
    assert hits == []
    assert audit_ok and set(audit_ok) == {key}


@pytest.mark.asyncio
async def test_a_native_sub_agents_call_gets_no_waiver_and_is_told_as_not_waivable(
    home, audit_ok
) -> None:
    key = _key()
    waivers = cron_deny_allow.run_waivers(_allowed_job(key))
    assert waivers == frozenset({key})
    # The child is named before its request; the request itself carries no child id.
    child = LLMEvent(kind=EVENT_SUBAGENT_ACTIVITY, sub_session_id="child-1", tool_call_id=_CALL)
    provider = _Provider(child, _request())
    hits = await _run(provider, waivers)
    assert [kind for kind, _kw in provider.answers] == ["reject"]
    assert all("deny_waivers" not in kw for _kind, kw in provider.answers)
    assert [(what, waivable) for what, _why, waivable in hits] == [(_COMMAND, False)]
    assert deny_reason_key(hits[0][1]) == key
    assert audit_ok == []
