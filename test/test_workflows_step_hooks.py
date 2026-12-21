"""A workflow agent step fires every chat lifecycle hook event, as a sub-agent does.

A ``ctx.agent()`` step runs through ``stream_and_collect`` with nobody watching. Its
turn fires ``AgentSpawn`` (on a new session), ``UserPromptSubmit``, ``PreToolUse``,
``PostToolUse`` and ``Stop`` for the Hooks page's hooks and the agent spec's own,
under the step's session key, on both executors (``agent_exec`` and the pool's
``_run_step``).
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.hooks as hooks_mod
import kiro_crew.llm_helpers as llm_helpers_mod
import kiro_crew.messaging.script_hooks as script_hooks_mod
import kiro_crew.messaging.tool_hooks as tool_hooks_mod
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.hook_runtime.governance_gate import _script_hooks_capability_denied
from kiro_crew.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_STOP,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHook,
    ScriptHookResult,
    ScriptHookStore,
)
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
)
from kiro_crew.workflows.agent_exec import build_agent_fn
from kiro_crew.workflows.agent_pool import _run_step
from kiro_crew.workflows.step_hooks import StepTurnHooks

_OBSERVED = (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_STOP,
)


class _Session:
    """A KAS step session whose agent runs one shell command, then answers DONE."""

    def __init__(self) -> None:
        self.capabilities = capabilities_for(ACP_BACKEND_KAS)
        self._agent = "a1"
        self.session_id = "acp-1"
        self.cwd = "/w"
        self.prompts: list[str] = []

    async def stream(self, message, **_kw):
        self.prompts.append(str(message))
        yield AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="c1", title="Running: echo hi", tool_name="shell"
        )
        yield AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="rq1",
            tool_call_id="c1",
            title="Running: echo hi",
            tool_name="shell",
        )
        yield AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="c1",
            tool_output="hi",
            tool_status="completed",
            tool_final=True,
        )
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        return True

    async def reject_tool(self, request_id):
        raise AssertionError("no hook here refuses the call")


class _Store(ScriptHookStore):
    """The Hooks page's store: records each fire, and its UserPromptSubmit prints."""

    def __init__(self) -> None:
        super().__init__(load=False)
        self.fired: list[tuple[str, str | None, bool]] = []
        self.prompts: list[str] = []

    async def fire(self, event, context="", **kw):  # type: ignore[override]
        spec = [h.event for h in kw.get("extra_hooks") or ()]
        self.fired.append((event, kw.get("session_key"), event in spec))
        if event == HOOK_EVENT_USER_PROMPT_SUBMIT:
            self.prompts.append(context)
            return [
                ScriptHookResult(
                    hook_id="h", hook_name="h", event=event, exit_code=0, stdout="CTX-1"
                )
            ]
        return []


@pytest.fixture
def store(monkeypatch) -> _Store:
    """One Hooks-page store everywhere, and agent ``a1``'s spec with one hook per event."""
    store = _Store()
    for mod in (hooks_mod, llm_helpers_mod, script_hooks_mod, tool_hooks_mod):
        monkeypatch.setattr(mod, "get_global_hook_store", lambda: store)

    async def fake_turn_spec_hooks(provider, agent, **_kw):
        hooks = [
            ScriptHook(
                id=f"spec:a1:{event}",
                name=f"{event}.sh",
                event=event,
                matcher="",
                command=f"{event}.sh",
                spec_origin="user",
            )
            for event in _OBSERVED
        ]
        return spec_hooks.TurnSpecHooks(hooks, "/w", False, True)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    # A step writes its usage row; keep it off disk.
    monkeypatch.setattr(usage_mod, "_write_token_record", lambda record, now: None)
    return store


def _expected(key: str, *, spawned: bool) -> list[tuple[str, str | None, bool]]:
    rows = [(HOOK_EVENT_AGENT_SPAWN, key, True)] if spawned else []
    return rows + [
        (HOOK_EVENT_USER_PROMPT_SUBMIT, key, True),
        # ``stream_and_collect``'s own informational fire, which a step leaves as it was;
        # the spec's PreToolUse is the permission gate (test_workflow_step_spec_gate.py).
        (HOOK_EVENT_PRE_TOOL_USE, None, False),
        (HOOK_EVENT_POST_TOOL_USE, key, True),
        (HOOK_EVENT_STOP, key, True),
    ]


def test_an_own_session_step_fires_every_hook_event(store):
    session = _Session()
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(session, False, False))
    fn = build_agent_fn(sessions, run_id="wf1", default_agent="a1")
    assert asyncio.run(fn("do work", {})) == "DONE"
    assert store.fired == _expected("wf:wf1:0", spawned=False)
    assert "CTX-1" in session.prompts[0] and session.prompts[0].endswith("do work")


@pytest.mark.parametrize("is_new", [True, False], ids=["new-session", "warm-session"])
def test_a_pooled_step_fires_every_hook_event(store, is_new):
    session = _Session()
    text = asyncio.run(_run_step(session, "do work", key="wf-pool:wf1:0", is_new=is_new))
    assert text == "DONE"
    assert store.fired == _expected("wf-pool:wf1:0", spawned=is_new)
    assert "CTX-1" in session.prompts[0] and session.prompts[0].endswith("do work")


def test_stop_fires_only_for_a_turn_that_landed(store):
    async def _run() -> None:
        hooks, _prompt = await StepTurnHooks.open(_Session(), "wf:wf1:0", "p", is_new=False)
        store.fired.clear()
        await hooks.stop(False, "cut off")
        assert store.fired == []
        await hooks.stop(True, "DONE")

    asyncio.run(_run())
    assert store.fired == [(HOOK_EVENT_STOP, "wf:wf1:0", True)]


def test_a_warm_worker_fires_agent_spawn_on_its_first_step_only(store, monkeypatch):
    import kiro_crew.workflows.agent_pool as agent_pool

    monkeypatch.setattr(agent_pool, "wait_for_declared_mcp", AsyncMock())
    worker = agent_pool._WorkflowSessionWorker(
        MagicMock(), key="wf-pool:wf1:0", agent="a1", model=None, cwd=None
    )
    worker._provider = _Session()

    async def _two_steps() -> None:
        assert await worker.send_message("one") == "DONE"
        assert await worker.send_message("two") == "DONE"

    asyncio.run(_two_steps())
    spawned = [row for row in store.fired if row[0] == HOOK_EVENT_AGENT_SPAWN]
    assert spawned == [(HOOK_EVENT_AGENT_SPAWN, "wf-pool:wf1:0", True)]
    assert [row[0] for row in store.fired].count(HOOK_EVENT_STOP) == 2


class _CappedSession(_Session):
    """A step session whose agent keeps calling tools past the step's call cap."""

    async def stream(self, message, **_kw):
        self.prompts.append(str(message))
        for n in range(3):
            yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=f"c{n}", tool_name="shell")
            yield AcpEvent(
                kind=EVENT_TOOL_RESULT,
                tool_call_id=f"c{n}",
                tool_output="hi",
                tool_status="completed",
                tool_final=True,
            )
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="DONE")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def test_a_pooled_step_past_the_call_cap_fires_no_stop(store, monkeypatch):
    import kiro_crew.workflows.agent_exec as agent_exec
    import kiro_crew.workflows.agent_pool as agent_pool

    monkeypatch.setattr(agent_exec, "_MAX_TURNS_PER_STEP", 1)
    monkeypatch.setattr(agent_pool, "_MAX_TURNS_PER_STEP", 1)
    stop = agent_exec.StepStopWatch()
    asyncio.run(_run_step(_CappedSession(), "do work", key="wf-pool:wf1:0", stop=stop))
    assert HOOK_EVENT_STOP not in [row[0] for row in store.fired]
    with pytest.raises(RuntimeError, match="max_turn_requests"):
        stop.raise_if_interrupted()


class _Scope:
    """A memory scope that builds context in front of each step's prompt."""

    def worker_key(self, key: str) -> str:
        return key

    async def prepare(self, context_builder, key) -> None:
        return None

    async def prompt(self, context_builder, key, prompt, **_kw) -> str:
        return f"[MEMORY] {prompt}"

    async def validate(self) -> None:
        return None


def test_a_warm_step_submits_its_own_prompt_not_the_built_one(store, monkeypatch):
    import kiro_crew.workflows.agent_pool as agent_pool

    monkeypatch.setattr(agent_pool, "wait_for_declared_mcp", AsyncMock())
    worker = agent_pool._WorkflowSessionWorker(
        MagicMock(), key="wf-pool:wf1:0", agent="a1", model=None, cwd=None, memory_scope=_Scope()
    )
    session = _Session()
    worker._provider = session
    assert asyncio.run(worker.send_message("do work")) == "DONE"
    assert store.prompts == ["do work"]
    assert "CTX-1" in session.prompts[0] and session.prompts[0].endswith("[MEMORY] do work")


def test_an_own_session_step_submits_its_own_prompt_not_the_built_one(store):
    session = _Session()
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(session, False, False))
    sessions.destroy = AsyncMock()
    fn = build_agent_fn(sessions, run_id="wf1", default_agent="a1", memory_scope=_Scope())
    assert asyncio.run(fn("do work", {})) == "DONE"
    assert store.prompts == ["do work"]
    assert "CTX-1" in session.prompts[0] and session.prompts[0].endswith("[MEMORY] do work")


@pytest.fixture
def app_denies_script_hooks(monkeypatch) -> list[dict]:
    """Governance whose ``appx`` profile turns ``capabilities.script_hooks`` off."""
    import kiro_crew.platform.governance_profiles as governance_profiles

    asked: list[dict] = []

    def fake_permits(scope, item, **kw):
        asked.append({"scope": scope, **kw})
        return SimpleNamespace(permitted=kw.get("app") != "appx", reason="appx: no hooks")

    monkeypatch.setattr(governance_profiles, "governance_permits", fake_permits)
    return asked


def test_the_script_hook_check_judges_the_named_app(app_denies_script_hooks):
    assert _script_hooks_capability_denied("wf:wf1:0", app="appx") is not None
    assert _script_hooks_capability_denied("wf:wf1:0") is None
    assert app_denies_script_hooks[0] == {
        "scope": "capabilities.script_hooks",
        "session_key": "wf:wf1:0",
        "app": "appx",
        "agent": "",
    }


@pytest.mark.parametrize(("app", "fires"), [("appx", False), ("appy", True)])
def test_a_step_of_an_app_whose_profile_denies_script_hooks_fires_none(
    store, app_denies_script_hooks, app, fires
):
    session = _Session()
    assert asyncio.run(_run_step(session, "do work", key="wf-pool:wf1:0", app=app)) == "DONE"
    observed = [row for row in store.fired if row[0] != HOOK_EVENT_PRE_TOOL_USE]
    assert bool(observed) is fires
    assert ("CTX-1" in session.prompts[0]) is fires


def test_a_warm_worker_writes_its_usage_row_before_the_stop_hook(store, monkeypatch):
    import kiro_crew.workflows.agent_pool as agent_pool

    order: list[str] = []

    @contextlib.asynccontextmanager
    async def fake_usage_row(**_kw):
        yield
        order.append("usage")

    async def stop_hook(reply: str) -> None:
        order.append("stop")
        raise asyncio.CancelledError  # the run is cancelled while the hook runs

    monkeypatch.setattr(agent_pool, "step_usage_row", fake_usage_row)
    monkeypatch.setattr(agent_pool, "wait_for_declared_mcp", AsyncMock())
    monkeypatch.setattr(
        tool_hooks_mod.ChannelTurnHooks, "stop", lambda self, reply: stop_hook(reply)
    )
    worker = agent_pool._WorkflowSessionWorker(
        MagicMock(), key="wf-pool:wf1:0", agent="a1", model=None, cwd=None
    )
    worker._provider = _Session()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker.send_message("do work"))
    assert order == ["usage", "stop"]
