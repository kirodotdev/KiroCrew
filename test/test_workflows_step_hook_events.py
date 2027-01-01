"""A workflow agent step fires every hook event a chat turn does, not only PreToolUse.

``stream_and_collect`` fires the Hooks page's PreToolUse and asks the spec's gate; the
step's caller fires ``AgentSpawn``, ``UserPromptSubmit``, ``PostToolUse`` and ``Stop``
(``workflows.step_hooks``), for the cold path and the pool's warm and unpooled turns.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.hook_runtime.hook_dispatch as dispatch_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.providers.base import (
    EVENT_AGENT_SWITCHED,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    EVENT_TOOL_RESULT,
)
from kiro_crew.workflows.agent_exec import build_agent_fn
from kiro_crew.workflows.agent_pool import build_pooled_agent_fn
from kiro_crew.workflows.step_hooks import StepTurnHooks  # noqa: F401  (the module under test)

#: The session a test's workflow run was launched from.
_ORIGIN = "dashboard:slot-1"

_EVENTS = ["AgentSpawn", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"]


class _Session:
    """A KAS step session whose agent runs one shell call and answers DONE."""

    def __init__(self) -> None:
        self.capabilities = capabilities_for(ACP_BACKEND_KAS)
        self._agent = "a1"
        self.session_id = "acp-1"
        self.cwd = "/w"

    def set_delete_delay(self, _secs) -> None:
        pass

    async def stream(self, message, **_kw):
        yield AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="c1", title="Running: echo hi", tool_name="shell"
        )
        yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True, tool_output="hi")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.fixture
def fired(monkeypatch, tmp_path):
    """One Hooks-page hook per event; each run is recorded as (event, session_key)."""
    store = hooks_mod.ScriptHookStore(tmp_path / "hooks")
    for event in _EVENTS:
        store.create({"name": f"h-{event}", "event": event, "command": "x"})
    runs: list[tuple[str, str | None]] = []

    async def fake_run(hook, context="", hook_event=None, **_kw):
        runs.append((hook.event, (hook_event or {}).get("session_key")))
        return hooks_mod.ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event)

    async def no_spec(provider, agent, **_kw):
        return spec_hooks.TurnSpecHooks([], None, False, False)

    dispatch_mod.set_global_hook_store(store)
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", no_spec)
    monkeypatch.setattr(usage_mod, "_write_token_record", lambda record, now: None)
    yield runs
    dispatch_mod.set_global_hook_store(None)


def _sessions(session: _Session):
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(session, True, False))
    return sessions


def test_a_cold_step_fires_every_hook_event(fired):
    fn = build_agent_fn(_sessions(_Session()), run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    assert sorted(e for e, _ in fired) == sorted(_EVENTS)
    assert {k for e, k in fired if e != "PreToolUse"} == {"wf:wf1:0"}


@pytest.mark.parametrize("opts", [{}, {"session": "named"}], ids=["warm-pool", "unpooled"])
def test_a_pooled_step_fires_every_hook_event(fired, opts):
    async def _run() -> str:
        fn, pool = build_pooled_agent_fn(
            _sessions(_Session()), run_id="wf1", default_agent="a1", max_workers=1
        )
        try:
            return await fn("do work", opts)
        finally:
            await pool.shutdown()

    assert asyncio.run(_run()) == "DONE"
    assert sorted(e for e, _ in fired) == sorted(_EVENTS)


def test_a_failing_hook_observer_does_not_end_the_step(fired, monkeypatch):
    async def _boom(self, event):
        raise RuntimeError("observer failed")

    from kiro_crew.messaging.tool_hooks import ChannelTurnHooks

    monkeypatch.setattr(ChannelTurnHooks, "on_tool_result", _boom)
    fn = build_agent_fn(_sessions(_Session()), run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    assert "PostToolUse" not in [e for e, _ in fired]


def test_a_step_reads_the_hooks_of_the_agent_its_live_session_runs(fired, monkeypatch):
    asked: list[str] = []

    async def spec(provider, agent, **_kw):
        asked.append(agent)
        return spec_hooks.TurnSpecHooks([], None, False, False)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", spec)
    sessions = _sessions(_Session())
    sessions.get_agent = lambda _key: "live-agent"
    fn = build_agent_fn(sessions, run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {"agent": "asked-agent", "session": "named"})) == "DONE"
    assert set(asked) == {"live-agent"}


@pytest.mark.parametrize("pooled", [False, True], ids=["cold", "warm-pool"])
def test_every_step_hook_is_judged_as_the_steps_agent_and_app(monkeypatch, tmp_path, pooled):
    from kiro_crew import hook_event_governance as gov
    from kiro_crew.hook_event_governance import governed_identity

    store = hooks_mod.ScriptHookStore(tmp_path / "hooks")
    for event in _EVENTS:
        store.create({"name": f"h-{event}", "event": event, "command": "x"})
    judged: list[tuple[str, dict]] = []

    async def fake_run(hook, context="", hook_event=None, **_kw):
        judged.append((hook.event, {**governed_identity(), "from": gov._GOVERNED_FROM.get()}))
        return hooks_mod.ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event)

    async def no_spec(provider, agent, **_kw):
        return spec_hooks.TurnSpecHooks([], None, False, False)

    dispatch_mod.set_global_hook_store(store)
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", no_spec)
    monkeypatch.setattr(usage_mod, "_write_token_record", lambda record, now: None)

    async def _run() -> str:
        sessions = _sessions(_Session())
        if not pooled:
            return await build_agent_fn(
                sessions, run_id="wf1", default_agent="a1", app="my-app", session_key=_ORIGIN
            )("do work", {})
        fn, pool = build_pooled_agent_fn(
            sessions,
            run_id="wf1",
            default_agent="a1",
            app="my-app",
            max_workers=1,
            session_key=_ORIGIN,
        )
        try:
            return await fn("do work", {})
        finally:
            await pool.shutdown()

    try:
        assert asyncio.run(_run()) == "DONE"
    finally:
        dispatch_mod.set_global_hook_store(None)
    assert sorted(e for e, _ in judged) == sorted(_EVENTS)
    assert all(who == {"agent": "a1", "app": "my-app", "from": _ORIGIN} for _, who in judged)


def test_the_hook_runner_checks_ask_the_surface_then_the_steps_agent_and_app(monkeypatch):
    import kiro_crew.platform.governance_profiles as profiles
    from kiro_crew import hook_event_governance as gov
    from kiro_crew.hook_runtime.governance_gate import _script_hooks_capability_denied

    asked: list[tuple[str, str]] = []

    def _permits(scope, item, **kw):
        asked.append((kw.get("agent", ""), kw.get("app", "")))
        return MagicMock(permitted=True, explicit_deny=False, rule="r", layer="profile")

    monkeypatch.setattr(profiles, "governance_permits", _permits)
    monkeypatch.setattr(
        profiles, "vet_and_audit", lambda scope, item, **kw: _permits(scope, item, **kw)
    )
    monkeypatch.setattr(gov, "_names_row", lambda bind_type, bind_id: True)
    hook = hooks_mod.ScriptHook(id="h1", name="h1", event="Stop", command="x")
    each = [("", ""), ("a1", ""), ("", "my-app")]
    with gov.governed_as("a1", "my-app"):
        _script_hooks_capability_denied("wf:wf1:0")
        assert asked == each
        asked.clear()
        assert gov.event_refusal("wf:wf1:0", "Stop") is None
        assert asked == each
        asked.clear()
        assert gov.hook_refusal("wf:wf1:0", hook) is None
        assert set(asked) == set(each) and asked[0] == ("", "")
    asked.clear()
    gov.event_refusal("wf:wf1:0", "Stop")
    assert asked == [("", "")]


def test_any_one_refusal_refuses_a_step_hook(monkeypatch):
    import kiro_crew.platform.governance_profiles as profiles
    from kiro_crew import hook_event_governance as gov

    def _permits(scope, item, **kw):
        refused = kw.get("app", "") == "my-app"
        return MagicMock(permitted=not refused, explicit_deny=refused, rule="r", layer="profile")

    monkeypatch.setattr(profiles, "governance_permits", _permits)
    monkeypatch.setattr(gov, "_names_row", lambda bind_type, bind_id: True)
    assert gov.event_refusal("wf:wf1:0", "Stop") is None
    with gov.governed_as("a1", "my-app"):
        assert gov.event_refusal("wf:wf1:0", "Stop")


class _SwitchingSession(_Session):
    """A step session that switches to agent ``b2`` before its call's result."""

    async def stream(self, message, **_kw):
        yield AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="c1", title="Running: echo hi", tool_name="shell"
        )
        yield AcpEvent(kind=EVENT_AGENT_SWITCHED, text="b2")
        yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True, tool_output="hi")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def test_a_mid_step_agent_switch_fires_the_new_agents_spec_hooks(fired, monkeypatch):
    from kiro_crew.hooks import ScriptHook

    async def spec(provider, agent, **_kw):
        hooks = [
            ScriptHook(
                id=f"spec:{agent}:{event}",
                name=f"{agent}-{event}",
                event=event,
                matcher="*",
                command=f"{agent}-{event}",
                spec_origin="user",
            )
            for event in ("PostToolUse", "Stop")
        ]
        return spec_hooks.TurnSpecHooks(hooks, "/w", False, False)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", spec)
    ran: list[str] = []
    original = hooks_mod.run_script_hook

    async def _run(hook, context="", hook_event=None, **kw):
        ran.append(hook.command)
        return await original(hook, context, hook_event, **kw)

    monkeypatch.setattr(hooks_mod, "run_script_hook", _run)
    fn = build_agent_fn(_sessions(_SwitchingSession()), run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    spec_runs = [c for c in ran if c.startswith(("a1-", "b2-"))]
    assert spec_runs == ["b2-PostToolUse", "b2-Stop"]


class _RetitlingSession(_Session):
    """A step session whose call's title is refined by an update before it ends."""

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="c1", title="Terminal", tool_name="shell")
        yield AcpEvent(kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="c1", title="Create made.txt")
        yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True, tool_output="")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def test_post_tool_use_names_the_calls_refined_title(monkeypatch, fired):
    seen: list[str] = []
    original = hooks_mod.ScriptHookStore.fire

    async def _fire(self, event, *args, **kw):
        if event == "PostToolUse":
            seen.append(kw.get("tool_name", ""))
        return await original(self, event, *args, **kw)

    monkeypatch.setattr(hooks_mod.ScriptHookStore, "fire", _fire)
    fn = build_agent_fn(_sessions(_RetitlingSession()), run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    assert seen == ["Create made.txt"]


class _SwitchThenCallSession(_Session):
    """A step session that switches to agent ``b2`` and then starts a call."""

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_AGENT_SWITCHED, text="b2")
        yield AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="c1", title="Running: echo hi", tool_name="shell"
        )
        yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True, tool_output="hi")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def test_a_hook_after_a_mid_step_switch_is_judged_as_the_new_agent(fired, monkeypatch):
    from kiro_crew.hook_event_governance import governed_identity

    judged: list[tuple[str, dict]] = []
    original = hooks_mod.run_script_hook

    async def _run(hook, context="", hook_event=None, **kw):
        judged.append((hook.event, governed_identity()))
        return await original(hook, context, hook_event, **kw)

    monkeypatch.setattr(hooks_mod, "run_script_hook", _run)
    fn = build_agent_fn(_sessions(_SwitchThenCallSession()), run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    after = {e: who for e, who in judged if e in ("PreToolUse", "PostToolUse", "Stop")}
    assert after == {e: {"agent": "b2"} for e in ("PreToolUse", "PostToolUse", "Stop")}


class _CompletionOnlySession(_Session):
    """A step session whose only frame for a call is its result, then its title."""

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c9", tool_final=True, tool_output="")
        yield AcpEvent(
            kind=EVENT_TOOL_CALL_UPDATE,
            tool_call_id="c9",
            title="Tool Load",
            raw_tool_params={"tool_ids": ["t1"]},
        )
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def test_post_tool_use_meets_a_title_that_follows_its_result(monkeypatch, fired):
    seen: list[tuple[str, object]] = []
    original = hooks_mod.ScriptHookStore.fire

    async def _fire(self, event, *args, **kw):
        if event == "PostToolUse":
            seen.append((kw.get("tool_name", ""), kw.get("tool_input")))
        return await original(self, event, *args, **kw)

    monkeypatch.setattr(hooks_mod.ScriptHookStore, "fire", _fire)
    fn = build_agent_fn(_sessions(_CompletionOnlySession()), run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    assert seen == [("Tool Load", {"tool_ids": ["t1"]})]


class _ResultThenSwitchSession(_Session):
    """A step session whose call's result comes right before a switch to ``b2``."""

    async def stream(self, message, **_kw):
        yield AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="c1", title="Running: echo hi", tool_name="shell"
        )
        yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True, tool_output="hi")
        self.kas_projected_agent = "b2"
        yield AcpEvent(kind=EVENT_AGENT_SWITCHED, text="b2")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def test_a_result_held_across_a_switch_is_judged_as_the_agent_that_ran_it(fired, monkeypatch):
    from kiro_crew.hook_event_governance import governed_identity

    judged: list[tuple[str, dict]] = []
    original = hooks_mod.run_script_hook

    async def _run(hook, context="", hook_event=None, **kw):
        judged.append((hook.event, governed_identity()))
        return await original(hook, context, hook_event, **kw)

    monkeypatch.setattr(hooks_mod, "run_script_hook", _run)
    fn = build_agent_fn(_sessions(_ResultThenSwitchSession()), run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    assert [who for e, who in judged if e == "PostToolUse"] == [{"agent": "a1"}]
    assert [who for e, who in judged if e == "Stop"] == [{"agent": "b2"}]


class _HangsAfterResultSession(_Session):
    """A step session that finishes a call, says so, then waits until it is cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.result_delivered = asyncio.Event()

    async def stream(self, message, **_kw):
        yield AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="c1", title="Running: echo hi", tool_name="shell"
        )
        yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True, tool_output="hi")
        # Resumed only once the observer has taken the result in.
        self.result_delivered.set()
        await asyncio.Event().wait()
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def test_a_cancelled_step_still_fires_its_last_calls_post_tool_use(fired):
    async def _run() -> None:
        session = _HangsAfterResultSession()
        fn = build_agent_fn(_sessions(session), run_id="wf1", default_agent="a1")
        step = asyncio.ensure_future(fn("do work", {}))
        await asyncio.wait_for(session.result_delivered.wait(), timeout=30)
        step.cancel()
        with pytest.raises(asyncio.CancelledError):
            await step

    asyncio.run(_run())
    assert "PostToolUse" in [e for e, _ in fired]
    assert "Stop" not in [e for e, _ in fired]


class _CoTenantSwitchSession(_Session):
    """A step session on a shared runtime that sees a co-tenant's ownerless switch."""

    async def stream(self, message, **_kw):
        yield AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="c1", title="Running: echo hi", tool_name="shell"
        )
        yield AcpEvent(kind=EVENT_AGENT_SWITCHED, text="b2", runtime_global=True)
        yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True, tool_output="hi")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def test_a_co_tenants_ownerless_switch_leaves_the_steps_agent(fired, monkeypatch):
    from kiro_crew.hook_event_governance import governed_identity
    from kiro_crew.hooks import ScriptHook

    async def spec(provider, agent, **_kw):
        hook = ScriptHook(
            id=f"spec:{agent}:PostToolUse",
            name=f"{agent}-PostToolUse",
            event="PostToolUse",
            matcher="*",
            command=f"{agent}-PostToolUse",
            spec_origin="user",
        )
        return spec_hooks.TurnSpecHooks([hook], "/w", False, False)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", spec)
    ran: list[tuple[str, dict]] = []

    async def _run(hook, context="", hook_event=None, **kw):
        ran.append((hook.command, dict(governed_identity())))
        return hooks_mod.ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event)

    monkeypatch.setattr(hooks_mod, "run_script_hook", _run)
    fn = build_agent_fn(_sessions(_CoTenantSwitchSession()), run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    assert ("a1-PostToolUse", {"agent": "a1"}) in ran
    assert not [c for c, _ in ran if c.startswith("b2-")]


@pytest.mark.parametrize("pooled", [False, True], ids=["cold", "warm-pool"])
def test_stop_hears_the_reply_without_the_executors_refusal_lines(fired, monkeypatch, pooled):
    import kiro_crew.workflows.agent_exec as exec_mod
    import kiro_crew.workflows.agent_pool as pool_mod

    def _with_refusal(refusals, text, opts):
        return "[refused: a person-only directive]\n" + text

    monkeypatch.setattr(exec_mod, "step_text", _with_refusal)
    monkeypatch.setattr(pool_mod, "step_text", _with_refusal)
    heard: list[str] = []
    original = StepTurnHooks.stop

    async def _stop(self, reply):
        heard.append(reply)
        await original(self, reply)

    monkeypatch.setattr(StepTurnHooks, "stop", _stop)

    async def _run() -> str:
        sessions = _sessions(_Session())
        if not pooled:
            return await build_agent_fn(sessions, run_id="wf1", default_agent="a1")("go", {})
        fn, pool = build_pooled_agent_fn(sessions, run_id="wf1", default_agent="a1", max_workers=1)
        try:
            return await fn("go", {})
        finally:
            await pool.shutdown()

    assert asyncio.run(_run()).endswith("DONE")
    assert heard == ["DONE"]
