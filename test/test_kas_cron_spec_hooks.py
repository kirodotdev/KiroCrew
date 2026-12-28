"""An agent spec's own hooks on a cron turn, on a backend that never runs them (P0-11),
and the spec keys nothing carries named off the dashboard (P1-9).

kiro-cli runs a spec's ``hooks`` on every session. On KAS Crew fires them in its
place; a cron turn does through :class:`kiro_crew.cron_service.turn_hooks.CronTurnHooks`.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_cron_sequence_delivery import _KINDS, _Gateway, _job, _replies

import kiro_crew.hooks as hooks_mod
import kiro_crew.sel as sel_mod
from kiro_crew import llm_helpers
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.agent_sdk.spec_hooks_reproject import stale_turn_refusal
from kiro_crew.cron_service.turn_hooks import CronTurnHooks
from kiro_crew.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_STOP,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHook,
    ScriptHookResult,
)
from kiro_crew.messaging import script_hooks
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST


def _hook(event: str, command: str, matcher: str = "") -> ScriptHook:
    return ScriptHook(
        id=f"spec:a1:{event}:0",
        name=command,
        event=event,
        matcher=matcher,
        command=command,
        spec_origin="user",
    )


class _Provider:
    def __init__(self) -> None:
        self.approved: list = []
        self.rejected: list = []
        self.session_id = "acp-1"
        self.cwd = "/w"
        self.capabilities = capabilities_for(ACP_BACKEND_KAS)

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="rq1", title="Running: ls")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


@pytest.fixture
def ran(monkeypatch) -> dict:
    """Every hook that ran (event, command, session_key), the exit each gives, and
    the hooks a policy refuses to run (``refused``)."""
    record: dict = {"runs": [], "exit": {}, "refused": set()}

    async def fake_run(hook, context="", hook_event=None, cwd=None, **_kw):
        record["runs"].append((hook.event, hook.command, (hook_event or {}).get("session_key")))
        if hook.command in record["refused"]:
            # What run_script_hook returns when governance refuses the hook.
            return ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                error="Blocked by governance policy: profile denies: capability disabled",
                exit_code=2,
                refused=True,
            )
        stdout = f"from {hook.command}" if hook.event != HOOK_EVENT_PRE_TOOL_USE else ""
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            exit_code=record["exit"].get(hook.command, 0),
            stdout=stdout,
        )

    # The store's methods run on the facade's globals (hook_runtime/__init__).
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    # No Hooks-page store in this process: only the spec's own hooks may run.
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    monkeypatch.setattr(script_hooks, "get_global_hook_store", lambda: None)
    return record


def _spec(monkeypatch, hooks, *, lost=(), stale=False, unreadable=False):
    async def fake_turn_spec_hooks(provider, agent, **_kw):
        return spec_hooks.TurnSpecHooks(list(hooks), "/w", unreadable, True, tuple(lost))

    async def fake_stale(provider, agent, **_kw):
        return stale

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    monkeypatch.setattr(spec_hooks, "hook_projection_stale", fake_stale)


def _prepare(provider, *, fresh=False) -> CronTurnHooks:
    return asyncio.run(CronTurnHooks.prepare(provider, "a1", "cron:j1", "go", fresh_session=fresh))


def _collect(provider, hooks: CronTurnHooks) -> list:
    gate: list = []
    asyncio.run(
        llm_helpers.stream_and_collect(
            provider,
            "hello",
            approval_policy=llm_helpers.ToolApprovalPolicy.AUTO_APPROVE,
            on_tool_gate=lambda title, ok, security, why, refused: gate.append(
                (ok, security, refused)
            ),
            spec_hooks=hooks,
        )
    )
    return gate


@pytest.mark.parametrize(("exit_code", "blocked"), [(2, True), (0, False), (-1, False)])
def test_a_cron_turn_gates_its_permission_requests_on_the_specs_pre_tool_hooks(
    monkeypatch, ran, exit_code, blocked
):
    ran["exit"]["guard.sh"] = exit_code
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")])
    provider = _Provider()
    gate = _collect(provider, _prepare(provider))
    # Exit 2 blocks, as under kiro-cli; a hook that crashed lets the call run.
    assert (provider.rejected, provider.approved) == ((["rq1"], []) if blocked else ([], ["rq1"]))
    # A spec-hook refusal says nothing about the job: it does not move auto-pause.
    assert gate == [(not blocked, False, False)]
    # The run is governed under the cron session's own key.
    assert (HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "cron:j1") in ran["runs"]


def test_a_cron_turn_gates_a_native_sub_agents_request_on_the_specs_pre_tool_hooks(
    monkeypatch, ran
):
    """A native sub-agent's request arrives on the cron session, so the session
    agent's spec guard meets it and its exit 2 refuses the call."""

    class _ChildProvider(_Provider):
        async def stream(self, message, **_kw):
            yield AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                request_id="rq1",
                tool_call_id="child-tc",
                title="Running: ls",
                native_child_call=True,
                requesting_subagent="kid",
            )
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    ran["exit"]["guard.sh"] = 2
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")])
    provider = _ChildProvider()

    _collect(provider, _prepare(provider))

    assert (HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "cron:j1") in ran["runs"]
    assert (provider.rejected, provider.approved) == (["rq1"], [])


@pytest.mark.parametrize(
    ("policy_refused", "mechanism"),
    [(True, "spec_hook_refused"), (False, "spec_hook")],
    ids=["policy-refused-the-hook", "hook-exited-2"],
)
def test_a_hook_a_policy_refused_to_run_is_told_apart_from_its_own_verdict(
    monkeypatch, ran, policy_refused, mechanism
):
    """Both block the call. Only the policy's refusal reaches the gate as
    ``hook_refused``, and the audit row names it under its own mechanism."""
    if policy_refused:
        ran["refused"].add("guard.sh")
    else:
        ran["exit"]["guard.sh"] = 2
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")])
    provider = _Provider()
    rows: list[dict] = []
    stub = MagicMock()
    stub.log_tool_invocation.side_effect = lambda **kw: rows.append(kw)
    with patch.object(sel_mod, "sel", lambda: stub):
        gate = _collect(provider, _prepare(provider))
    assert provider.rejected == ["rq1"] and provider.approved == []
    assert gate == [(False, False, policy_refused)]
    denied = [r for r in rows if r.get("outcome") == "denied"]
    assert [r["metadata"]["mechanism"] for r in denied] == [mechanism]


def test_an_unreadable_spec_blocks_a_cron_turns_tools_as_in_a_dashboard_chat(monkeypatch, ran):
    async def unreadable(provider, agent, **_kw):
        return spec_hooks.TurnSpecHooks([], "/w", True, True)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", unreadable)
    provider = _Provider()
    gate = _collect(provider, _prepare(provider))
    assert provider.rejected == ["rq1"] and provider.approved == []
    # No policy refused a hook here: the spec could not be read.
    assert gate == [(False, False, False)]


def test_an_unreadable_spec_on_a_stale_batch_refuses_the_cron_turn(monkeypatch, ran):
    """Auto-approved calls send no permission request, so the unreadable guard in
    ``refusal`` never meets them: a stale batch is refused, as a chat turn's is."""
    _spec(monkeypatch, [], unreadable=True, stale=True)
    provider = _Provider()
    with pytest.raises(spec_hooks.StaleProjectionError):
        _prepare(provider)
    assert ran["runs"] == [] and provider.approved == [] and provider.rejected == []


def test_a_mid_turn_switch_to_an_unreadable_spec_on_a_stale_batch_ends_the_cron_turn(
    monkeypatch, ran
):
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")])
    provider = _Provider()
    provider.cancel = AsyncMock()
    hooks = _prepare(provider)
    _spec(monkeypatch, [], unreadable=True, stale=True)
    with pytest.raises(spec_hooks.StaleProjectionError, match="the switch to agent 'a2'"):
        asyncio.run(hooks.observe(AcpEvent(kind="agent_switched", text="a2")))
    provider.cancel.assert_awaited_once()
    assert hooks.agent == "a1"


def test_a_readable_spec_with_no_hooks_on_a_stale_batch_refuses_the_cron_turn(monkeypatch, ran):
    """A mode with no hooks of its own is still stale when a registered native
    target keeps one (``native_targets_stale``): cron asks the stale check as the
    chat path does, whatever the spec holds."""
    _spec(monkeypatch, [], stale=True)
    provider = _Provider()
    with pytest.raises(spec_hooks.StaleProjectionError):
        _prepare(provider)
    assert ran["runs"] == [] and provider.approved == [] and provider.rejected == []


def test_a_mid_turn_switch_to_a_spec_with_no_hooks_on_a_stale_batch_ends_the_cron_turn(
    monkeypatch, ran
):
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")])
    provider = _Provider()
    provider.cancel = AsyncMock()
    hooks = _prepare(provider)
    _spec(monkeypatch, [], stale=True)
    with pytest.raises(spec_hooks.StaleProjectionError, match="the switch to agent 'a2'"):
        asyncio.run(hooks.observe(AcpEvent(kind="agent_switched", text="a2")))
    provider.cancel.assert_awaited_once()
    assert hooks.agent == "a1"


def test_the_specs_prompt_and_stop_hooks_fire_on_a_cron_turn(monkeypatch, ran):
    _spec(
        monkeypatch,
        [
            _hook(HOOK_EVENT_AGENT_SPAWN, "spawn.sh"),
            _hook(HOOK_EVENT_USER_PROMPT_SUBMIT, "submit.sh"),
            _hook(HOOK_EVENT_STOP, "stop.sh"),
        ],
    )
    hooks = _prepare(_Provider(), fresh=True)
    assert asyncio.run(hooks.prompt_context()) == ["from spawn.sh", "from submit.sh"]
    asyncio.run(hooks.stop("done"))
    assert [r[:2] for r in ran["runs"]] == [
        (HOOK_EVENT_AGENT_SPAWN, "spawn.sh"),
        (HOOK_EVENT_USER_PROMPT_SUBMIT, "submit.sh"),
        (HOOK_EVENT_STOP, "stop.sh"),
    ]


def test_a_stale_batch_refuses_the_cron_turn_as_a_chat_turn_is_refused(monkeypatch, ran):
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")], stale=True)
    provider = _Provider()
    with pytest.raises(spec_hooks.StaleProjectionError) as refused:
        _prepare(provider)
    # The chat turn's own refusal, word for word.
    assert str(refused.value) == str(stale_turn_refusal("a1"))
    assert ran["runs"] == [] and provider.approved == [] and provider.rejected == []


def test_a_fresh_batch_still_runs_the_cron_turn_under_its_hooks(monkeypatch, ran):
    ran["exit"]["guard.sh"] = 2
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")], stale=False)
    provider = _Provider()
    hooks = _prepare(provider)
    _collect(provider, hooks)
    assert [run[1] for run in ran["runs"]] == ["guard.sh"] and provider.rejected == ["rq1"]
    assert hooks.notices() == ""


def test_a_mid_turn_switch_to_a_stale_batch_ends_the_cron_turn(monkeypatch, ran):
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")])
    provider = _Provider()
    provider.cancel = AsyncMock()
    hooks = _prepare(provider)

    async def stale_for_a2(_provider, agent, **_kw):
        return agent == "a2"

    monkeypatch.setattr(spec_hooks, "hook_projection_stale", stale_for_a2)
    with pytest.raises(spec_hooks.StaleProjectionError, match="the switch to agent 'a2'"):
        asyncio.run(hooks.observe(AcpEvent(kind="agent_switched", text="a2")))
    provider.cancel.assert_awaited_once()
    assert hooks.agent == "a1"


def test_a_stale_refusal_is_never_transient_whatever_the_agent_is_named():
    # An agent id holding a transient marker must not make the refusal retryable.
    agent = "throttle-monitor"
    assert llm_helpers.acp_error_is_transient(stale_turn_refusal(agent)) is False
    provider = SimpleNamespace(cancel=AsyncMock())
    with pytest.raises(spec_hooks.StaleProjectionError) as refused:
        asyncio.run(spec_hooks.stop_stale_switch(provider, agent))
    assert llm_helpers.acp_error_is_transient(refused.value) is False


@_KINDS
def test_a_cron_run_on_a_stale_batch_fails_with_the_refusal_and_sends_no_prompt(
    monkeypatch, ran, agent_sequence
):
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")], stale=True)
    # No scripted reply: a prompt sent would raise StopAsyncIteration, not the refusal.
    gateway = _Gateway([])
    job = _job(agent_sequence)
    with pytest.raises(spec_hooks.StaleProjectionError, match="the turn was not run"):
        gateway.fire(job)
    # Counted as a failed run, and the owner's bell names the refusal.
    assert job.failure_recorded and job.consecutive_failures == 1
    (rang,) = gateway.rang()
    assert rang.startswith("Error: Job failed") and "could not be re-projected" in rang


@_KINDS
def test_a_cron_run_on_a_fresh_batch_with_hooks_still_delivers(monkeypatch, ran, agent_sequence):
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")], stale=False)
    replies = _replies(agent_sequence)
    gateway = _Gateway(replies)
    assert gateway.fire(_job(agent_sequence)) == [replies[-1]]


def test_a_mid_turn_switch_rereads_the_spec_for_the_new_agent(monkeypatch, ran):
    seen: list = []

    async def fake_turn_spec_hooks(provider, agent, **_kw):
        seen.append(agent)
        return spec_hooks.TurnSpecHooks([], "/w", False, True)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    hooks = _prepare(_Provider())
    asyncio.run(hooks.observe(AcpEvent(kind="agent_switched", text="a2")))
    assert seen == ["a1", "a2"] and hooks.agent == "a2"


# ── P1-9: the spec keys nothing carries ───────────────────────────────────────


def test_turn_spec_hooks_returns_the_keys_nothing_carries(monkeypatch):
    seen: dict = {}

    def fake_fired(agent, project_dir=None, **kw):
        seen.update(kw)
        return [], ["toolsSettings"], 0

    monkeypatch.setattr(spec_hooks, "crew_fired_spec_hooks", fake_fired)
    provider = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), cwd="/w")
    out = asyncio.run(spec_hooks.turn_spec_hooks(provider, "a1"))
    assert out.lost == ("toolsSettings",)
    # Read as the dashboard chat reads it: KAS translates toolsSettings.
    assert seen["translates_tools_settings"] is True


def test_a_cron_turn_names_the_lost_keys_as_the_dashboard_does(monkeypatch, ran):
    from kiro_crew.dashboard.chat_turn.tool_approval import _spec_keys_notice

    _spec(monkeypatch, [], lost=("permissions",))
    hooks = _prepare(_Provider())
    assert hooks.notices() == _spec_keys_notice("a1", ["permissions"])


def test_a_hooks_page_pre_tool_hook_stays_informational_on_a_cron_turn(monkeypatch, ran):
    """Only the spec's PreToolUse hooks gate; a failing Hooks-page one does not refuse."""
    from kiro_crew.hooks import ScriptHookStore

    page = ScriptHookStore(load=False)
    page._hooks = {"audit": ScriptHook(id="audit", event=HOOK_EVENT_PRE_TOOL_USE, command="audit")}
    ran["exit"]["audit"] = 1
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: page)
    # A spec with only a Stop hook does not gate the turn at all.
    _spec(monkeypatch, [_hook(HOOK_EVENT_STOP, "stop.sh")])
    provider = _Provider()
    hooks = _prepare(provider)
    assert hooks.gated is False
    _collect(provider, hooks)
    assert provider.approved == ["rq1"] and provider.rejected == []
    # With a spec PreToolUse hook that allows, the failing page hook still does not refuse.
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")])
    hooks = _prepare(provider)
    event = AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="rq2", title="Running: ls")
    before = len(ran["runs"])
    assert hooks.gated is True and asyncio.run(hooks.refusal(event)) is None
    # The gate ran the spec's hook alone, never the Hooks-page one.
    assert [r[1] for r in ran["runs"][before:]] == ["guard.sh"]


def test_a_hooks_page_pre_tool_hook_leaves_a_cron_turns_batch_fresh(tmp_path, monkeypatch):
    """A built-in mode's batch that auto-approves what only a Hooks-page hook covers is
    stale for a chat turn, and fresh for the check cron asks (``store_hooks=False``)."""
    from kiro_crew.acp import kas_agents
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.hooks import ScriptHookStore

    page = ScriptHookStore(load=False)
    page._hooks = {
        "audit": ScriptHook(
            id="audit", event=HOOK_EVENT_PRE_TOOL_USE, matcher="web_fetch", command="audit"
        )
    }
    monkeypatch.setattr(kas_agents, "get_global_hook_store", lambda: page)
    monkeypatch.setattr(kas_agents, "user_hook_files", lambda: [])
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: tmp_path / "agents")
    live = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        kas_auto_approved_capabilities=frozenset({"web_fetch"}),
    )
    stale = spec_hooks.hook_projection_stale
    assert asyncio.run(stale(live, "vibe")) is True
    assert asyncio.run(stale(live, "vibe", project_hooks=False, store_hooks=False)) is False


def test_a_cron_turn_asks_the_stale_check_for_only_what_it_applies(monkeypatch, ran):
    # Folder hooks and the Hooks page's store never refuse on a cron turn, so
    # the cron stale check leaves both out.
    _spec(monkeypatch, [_hook(HOOK_EVENT_PRE_TOOL_USE, "guard.sh", "*")])
    asked: list[dict] = []

    async def record(provider, agent, **kw):
        asked.append(kw)
        return False

    monkeypatch.setattr(spec_hooks, "hook_projection_stale", record)
    _prepare(_Provider())
    assert asked == [{"project_hooks": False, "store_hooks": False}]


def test_a_cron_stale_check_reads_a_target_without_the_folder_hooks_it_never_applies(
    tmp_path, monkeypatch
):
    """A cron run on a person-kind batch reads each target as the run applies it."""
    from kiro_crew.acp import kas_target_hooks
    from kiro_crew.acp.harness import kas_spec_projection
    from kiro_crew.config import paths as paths_mod

    def resolve(_dir, name, _cwd, *, project_hooks=True, read_from=None):
        hooks = {"preToolUse": [{"command": "folder-guard"}]} if project_hooks else {}
        return {"name": name, "prompt": "p", "hooks": hooks}, None

    monkeypatch.setattr(kas_spec_projection, "resolve_projected_spec", resolve)
    monkeypatch.setattr(kas_target_hooks, "session_cover", lambda *_a: [])
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: tmp_path / "agents")
    batch = SimpleNamespace(
        kas_registered_agents=[{"id": "vibe"}, {"id": "reviewer"}],
        kas_folder_hooks_projected=True,
        cwd=str(tmp_path),
    )
    stale = kas_target_hooks.native_targets_stale
    assert stale(batch, "vibe", "cron:job-1") is True
    assert stale(batch, "vibe", "cron:job-1", project_hooks=False) is False


def test_the_cron_stale_check_hands_project_hooks_to_the_native_target_check(monkeypatch):
    import kiro_crew.acp.kas_target_hooks as target_hooks

    asked: list[dict] = []

    def record(provider, agent, session_key, **kw):
        asked.append(kw)
        return True

    monkeypatch.setattr(target_hooks, "native_targets_stale", record)
    live = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        kas_auto_approved_capabilities=frozenset(),
        _session_key="cron:j1",
    )
    stale = spec_hooks.hook_projection_stale
    assert asyncio.run(stale(live, "a1", project_hooks=False, store_hooks=False)) is True
    assert asyncio.run(stale(live, "a1")) is True
    assert asked == [{"project_hooks": False}, {"project_hooks": True}]
