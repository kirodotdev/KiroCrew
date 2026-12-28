"""A Hooks-page PreToolUse hook on a cron turn gates the call (P602650311).

A cron turn asks :class:`kiro_crew.cron_service.turn_hooks.CronTurnHooks` on each
permission request, before any approval. The Hooks page's saved hooks gate there
as on a channel turn: a delivered deny (exit 2) refuses the call, so no approval
is asked. On KAS the gate is where the hook runs, so it runs once, not also on
the call's tool-call frame.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest

import kiro_crew.hooks as hooks_mod
import kiro_crew.llm_helpers_parts.turn_stream as turn_stream
from kiro_crew import llm_helpers
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.cron_service.turn_hooks import CronTurnHooks
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook, ScriptHookResult, ScriptHookStore
from kiro_crew.messaging import script_hooks
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, EVENT_TOOL_CALL


class _Provider:
    """A call's tool-call frame, then its permission request, as KAS sends them."""

    def __init__(
        self,
        backend: str,
        request_title: str = "Running: email_send",
        frame_title: str = "Running: email_send",
    ) -> None:
        self.request_title = request_title
        self.frame_title = frame_title
        self.approved: list[str] = []
        self.rejected: list[str] = []
        self.session_id = "acp-1"
        self.cwd = "/w"
        self.capabilities = capabilities_for(backend)

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc1", title=self.frame_title)
        yield AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="rq1",
            tool_call_id="tc1",
            title=self.request_title,
        )
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)

    async def reject_tool(self, request_id, **_kw):
        self.rejected.append(request_id)


@pytest.fixture
def page(monkeypatch) -> dict:
    """A Hooks-page PreToolUse hook on ``*email_send``; ``exit`` sets its exit code."""
    record: dict = {"runs": 0, "exit": 2}

    async def fake_run(hook, context="", hook_event=None, cwd=None, **_kw):
        record["runs"] += 1
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            exit_code=record["exit"],
            stderr="sends are off on schedules" if record["exit"] == 2 else "",
        )

    store = ScriptHookStore(load=False)
    store._hooks = {
        "no-send": ScriptHook(
            id="no-send",
            name="no-send",
            event=HOOK_EVENT_PRE_TOOL_USE,
            matcher="*email_send",
            command="no-send.sh",
        )
    }
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: store)
    monkeypatch.setattr(turn_stream, "get_global_hook_store", lambda: store)
    monkeypatch.setattr(script_hooks, "get_global_hook_store", lambda: store)
    return record


def _no_spec_hooks(monkeypatch, *, gated: bool) -> None:
    async def fake_turn_spec_hooks(provider, agent, **_kw):
        return spec_hooks.TurnSpecHooks([], "/w", False, gated)

    async def fresh(provider, agent, **_kw):
        return False

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    monkeypatch.setattr(spec_hooks, "hook_projection_stale", fresh)


def _run(provider: _Provider) -> None:
    hooks = asyncio.run(CronTurnHooks.prepare(provider, "a1", "cron:j1", "go", fresh_session=False))
    asyncio.run(
        llm_helpers.stream_and_collect(
            provider,
            "send it",
            approval_policy=llm_helpers.ToolApprovalPolicy.AUTO_APPROVE,
            spec_hooks=hooks,
        )
    )


@pytest.mark.parametrize(("exit_code", "refused"), [(2, True), (0, False)])
def test_a_hooks_page_deny_refuses_a_cron_call_on_kas_and_runs_once(
    monkeypatch, page, exit_code, refused
):
    page["exit"] = exit_code
    _no_spec_hooks(monkeypatch, gated=True)
    provider = _Provider(ACP_BACKEND_KAS)
    _run(provider)
    # Exit 2 refuses the call before any approval; exit 0 lets it run.
    assert (provider.rejected, provider.approved) == ((["rq1"], []) if refused else ([], ["rq1"]))
    # The gate ran the hook; the tool-call frame before it did not run it again.
    assert page["runs"] == 1


@pytest.mark.parametrize(
    "request_title",
    ["Running: email_send", "Send mail to me@example.com"],
    ids=["same-title", "request-retitled"],
)
def test_a_hooks_page_deny_refuses_a_cron_call_on_claude(monkeypatch, page, request_title):
    """claude approves some calls itself, so the hook fires on the tool-call frame;
    a call that then asks is refused by that verdict, even when its request is
    titled otherwise, with no approval sent and no second run."""
    _no_spec_hooks(monkeypatch, gated=False)
    provider = _Provider(ACP_BACKEND_CLAUDE, request_title)
    _run(provider)
    assert (provider.rejected, provider.approved) == (["rq1"], [])
    assert page["runs"] == 1


def test_a_request_that_names_more_than_its_frame_is_judged_again_on_claude(monkeypatch, page):
    """claude's frame says ``Read File``; its request then names the path. A hook
    on the path does not meet the frame, so the request is judged on what it says."""
    store = hooks_mod.get_global_hook_store()
    store._hooks["no-send"] = dataclasses.replace(store._hooks["no-send"], matcher="Read .env")
    _no_spec_hooks(monkeypatch, gated=False)
    provider = _Provider(ACP_BACKEND_CLAUDE, request_title="Read .env", frame_title="Read File")
    _run(provider)
    assert (provider.rejected, provider.approved) == (["rq1"], [])
    assert page["runs"] == 1


def test_an_allowed_frame_lets_a_claude_cron_call_run_without_a_second_fire(monkeypatch, page):
    page["exit"] = 0
    _no_spec_hooks(monkeypatch, gated=False)
    provider = _Provider(ACP_BACKEND_CLAUDE)
    _run(provider)
    assert (provider.rejected, provider.approved) == ([], ["rq1"])
    assert page["runs"] == 1
