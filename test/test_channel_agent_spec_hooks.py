"""An agent spec's own PreToolUse hooks on an agent-channel member's permission requests.

On a backend that never receives the spec's ``hooks`` (KAS here), Crew fires them
itself, and the projection turns every call such a hook covers into a permission
request so the hook can run first. A channel member answers that request in
``channel._stream_task``: the spec's guard must refuse it before channel trust,
YOLO, a command grant or the approval card can let it through.

These drive the real ``_stream_task`` with the spec on disk and the real hook
store, on a provider double that streams one shell call. The hook process
(``run_script_hook``), the hooks' governance check and the user's own hook files
are stubbed out.
"""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.config.paths as paths_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.channel import _stream_task
from kiro_crew.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_STOP,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHookResult,
    ScriptHookStore,
)
from kiro_crew.providers.base import (
    EVENT_AGENT_SWITCHED,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)
from kiro_crew.tool_permission import SPEC_HOOKS_UNREADABLE

_AGENT = "kas-channel-member"


@pytest.fixture(autouse=True)
def _fresh_cache():
    spec_hooks._cache.clear()
    yield
    spec_hooks._cache.clear()


@pytest.fixture
def runs(monkeypatch) -> list[tuple[str, bool]]:
    """``(command, from the spec)`` of every hook run; ``guard`` exits 2, the rest print."""
    seen: list[tuple[str, bool]] = []
    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", lambda sk="": None)

    async def run(hook, context="", hook_event=None, **_kwargs):
        seen.append((hook.command, hook.id.startswith("spec:")))
        code = 2 if hook.command == "guard" else 0
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            exit_code=code,
            stdout=f"out-{hook.command}" if code == 0 else "",
            stderr="denied by the guard" if code == 2 else "",
        )

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    monkeypatch.setattr(spec_hooks, "_user_hooks_dir", lambda: None)
    return seen


@pytest.fixture
def sel_rows(monkeypatch) -> MagicMock:
    sel_mock = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel_mock)
    return sel_mock


def _write_spec(command: str, *, raw: str | None = None, matcher: str = "execute_bash") -> None:
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    hook = {"matcher": matcher, "command": command} if matcher else {"command": command}
    spec = {"name": _AGENT, "prompt": "p", "tools": ["*"], "hooks": {"preToolUse": [hook]}}
    (agents / f"{_AGENT}.json").write_text(raw or json.dumps(spec), encoding="utf-8")


class _Client:
    def __init__(self, tmp_path, backend: str, started: str = _AGENT) -> None:
        self.capabilities = capabilities_for(backend)
        self.cwd = str(tmp_path)
        # Only a KAS session records the agent it runs; ``_agent`` is the one the
        # session was started with.
        self.kas_projected_agent = _AGENT if backend == ACP_BACKEND_KAS else ""
        self._agent = started
        self.approve_tool = AsyncMock()
        self.reject_tool = AsyncMock()

    async def stream(self, message):
        yield LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="Say hi",
            tool_kind="execute",
            tool_input=json.dumps({"command": "echo hi"}),
            request_id="r1",
            tool_call_id="t1",
            is_shell=True,
            harness_tool_id="run_command",
        )
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


async def _run(
    tmp_path, backend: str = ACP_BACKEND_KAS, agent_name: str = _AGENT, started: str = _AGENT
) -> _Client:
    """One member turn on a trusted channel, which auto-approves what reaches its tier."""
    client = _Client(tmp_path, backend, started)
    agent = SimpleNamespace(
        id="a1",
        role="dev",
        agent_name=agent_name,
        session_key="channel:c1:a1",
        _approval_future=None,
        _trusted_commands=set(),
        _trusted_bases=set(),
        _pending_approval_command="",
    )
    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock())
    channel.post = AsyncMock()
    await _stream_task(agent, channel, client, "run echo hi")
    return client


@pytest.mark.asyncio
async def test_a_spec_pre_tool_use_deny_refuses_before_channel_trust(tmp_path, runs, sel_rows):
    """The repro: a trusted channel must not auto-approve past the spec's exit-2 guard."""
    _write_spec("guard")
    client = await _run(tmp_path)
    assert runs == [("guard", True)]
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()
    outcomes = [kw.get("outcome") for _, kw in sel_rows.log_tool_invocation.call_args_list]
    assert "rejected_spec_hook" in outcomes


@pytest.mark.asyncio
async def test_a_call_the_spec_allows_still_reaches_channel_trust(tmp_path, runs, sel_rows):
    _write_spec("allow")
    client = await _run(tmp_path)
    assert runs == [("allow", True)]
    client.approve_tool.assert_awaited_once_with("r1")
    client.reject_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_kiro_cli_runs_the_spec_itself_so_crew_fires_none(tmp_path, runs, sel_rows):
    _write_spec("guard")
    client = await _run(tmp_path, ACP_BACKEND_KIRO)
    assert runs == []
    client.approve_tool.assert_awaited_once_with("r1")


@pytest.mark.asyncio
async def test_an_unreadable_spec_refuses_every_request(tmp_path, runs, sel_rows):
    _write_spec("guard", raw="{not json")
    client = await _run(tmp_path)
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()
    refusals = [
        kw.get("metadata")
        for _, kw in sel_rows.log_tool_invocation.call_args_list
        if kw.get("outcome") == "rejected_spec_hook"
    ]
    assert refusals == [{"reason": SPEC_HOOKS_UNREADABLE}]


@pytest.mark.asyncio
@pytest.mark.parametrize("command,approved", [("allow", True), ("guard", False)])
async def test_an_unnamed_member_on_goose_is_gated_by_its_sessions_agent(
    tmp_path, runs, sel_rows, command, approved
):
    """A preset member names no agent, and a goose session records none: the gate
    reads the agent the session started with, rather than refusing every call."""
    _write_spec(command, matcher="")
    client = await _run(tmp_path, ACP_BACKEND_GOOSE, agent_name="")
    assert runs == [(command, True)]
    assert client.approve_tool.await_count == int(approved)
    assert client.reject_tool.await_count == int(not approved)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend,started",
    [
        (ACP_BACKEND_GOOSE, _AGENT),
        (ACP_BACKEND_OPENCODE, _AGENT),
        (ACP_BACKEND_STRANDS, _AGENT),
        # A KAS mode switch the session recorded still wins over the started agent.
        (ACP_BACKEND_KAS, "started-before-switch"),
    ],
)
async def test_a_crew_bot_member_is_gated_by_the_template_its_session_runs(
    tmp_path, runs, sel_rows, backend, started
):
    """A Crew Bot member names the Bot, which has no spec; its session runs the template."""
    _write_spec("guard", matcher="")
    client = await _run(tmp_path, backend, agent_name="crew-bot", started=started)
    assert runs == [("guard", True)]
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_hooks_page_pre_tool_use_hook_does_not_gate_an_agent_channel(
    tmp_path, runs, sel_rows, monkeypatch
):
    """Only the spec's own hooks join this gate; the Hooks page's are unchanged here."""
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    store = ScriptHookStore(hooks_dir)
    store.create({"name": "page-guard", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "guard"})
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", store)
    _write_spec("allow")
    client = await _run(tmp_path)
    assert runs == [("allow", True)]
    client.approve_tool.assert_awaited_once_with("r1")


class _ObservedClient(_Client):
    """A KAS member's session that runs one shell call to its end and replies."""

    session_id = "acp-1"

    def __init__(self, tmp_path) -> None:
        super().__init__(tmp_path, ACP_BACKEND_KAS)
        self.prompts: list[str] = []

    async def stream(self, message):
        self.prompts.append(str(message))
        yield LLMEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="t1",
            title="Running: echo hi",
            tool_kind="execute",
            is_shell=True,
            harness_tool_id="run_command",
        )
        yield LLMEvent(
            kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_status="completed", tool_output="hi"
        )
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Ran it.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _write_observer_spec() -> None:
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    hooks = {
        "agentSpawn": [{"command": "spawn"}],
        "userPromptSubmit": [{"command": "prompt"}],
        "postToolUse": [{"matcher": "execute_bash", "command": "post"}],
        "stop": [{"command": "stop"}],
    }
    spec = {"name": _AGENT, "prompt": "p", "tools": ["*"], "hooks": hooks}
    (agents / f"{_AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_member_turn_fires_the_specs_other_four_events(tmp_path, runs, sel_rows):
    """The repro: a member's postToolUse (and agentSpawn, userPromptSubmit, stop) ran
    nowhere, while the same agent in a Discord conversation ran them."""
    _write_observer_spec()
    client = _ObservedClient(tmp_path)
    agent = SimpleNamespace(
        id="a1", role="dev", agent_name=_AGENT, session_key="channel:c1:a1", _approval_future=None
    )
    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock())
    channel.post = AsyncMock()

    await _stream_task(agent, channel, client, "run echo hi")
    assert [command for command, _ in runs] == ["spawn", "prompt", "post", "stop"]
    # The prompt hooks' output goes in front of the prompt the session receives.
    head, _, tail = client.prompts[0].partition("[End hook context]")
    assert "out-spawn" in head and "out-prompt" in head
    assert "run echo hi" in tail

    # The member's next turn on the same session starts no session: no agentSpawn.
    runs.clear()
    await _stream_task(agent, channel, client, "again")
    assert [command for command, _ in runs] == ["prompt", "post", "stop"]

    # A session a reset replaced is a new one.
    runs.clear()
    await _stream_task(agent, channel, _ObservedClient(tmp_path), "once more")
    assert [command for command, _ in runs] == ["spawn", "prompt", "post", "stop"]


class _UnfinishedClient(_ObservedClient):
    """A member's KAS session whose stream ends after the reply with no completion."""

    async def stream(self, message):
        self.prompts.append(str(message))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Ran it.")


@pytest.mark.asyncio
async def test_a_member_turn_with_no_completion_fires_no_stop(tmp_path, runs, sel_rows):
    """A stream that ends with no EVENT_COMPLETE is not a landed turn: ``stop`` stays
    silent. Fails with the ``stop_reason is not None`` guard in ``fire_stop`` removed."""
    _write_observer_spec()
    agent = SimpleNamespace(
        id="a1", role="dev", agent_name=_AGENT, session_key="channel:c1:a1", _approval_future=None
    )
    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock())
    channel.post = AsyncMock()

    await _stream_task(agent, channel, _UnfinishedClient(tmp_path), "run echo hi")
    channel.post.assert_awaited()
    assert [command for command, _ in runs] == ["spawn", "prompt"]


class _SwitchingClient(_ObservedClient):
    """A member's KAS session that switches agent between a call and its result."""

    async def stream(self, message):
        self.prompts.append(str(message))
        yield LLMEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="t1",
            title="Running: echo hi",
            tool_kind="execute",
            is_shell=True,
            harness_tool_id="run_command",
        )
        # The session handle records the switch before it reports it.
        self.kas_projected_agent = "switched-member"
        yield LLMEvent(kind=EVENT_AGENT_SWITCHED, text="switched-member")
        yield LLMEvent(
            kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_status="completed", tool_output="hi"
        )
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Ran it.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.mark.asyncio
async def test_a_mid_turn_agent_switch_fires_the_new_agents_hooks(tmp_path, runs, sel_rows):
    """The rest of the turn runs the switched-to agent's postToolUse and stop, and the
    call that started before the switch still fires postToolUse. Fails with the old
    agent's ``post`` and ``stop`` running instead."""
    _write_observer_spec()
    hooks = {
        "postToolUse": [{"matcher": "execute_bash", "command": "post-switched"}],
        "stop": [{"command": "stop-switched"}],
    }
    spec = {"name": "switched-member", "prompt": "p", "tools": ["*"], "hooks": hooks}
    (paths_mod.kiro_agents_dir() / "switched-member.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )
    agent = SimpleNamespace(
        id="a1", role="dev", agent_name=_AGENT, session_key="channel:c1:a1", _approval_future=None
    )
    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock())
    channel.post = AsyncMock()

    await _stream_task(agent, channel, _SwitchingClient(tmp_path), "run echo hi")
    assert [command for command, _ in runs] == ["spawn", "prompt", "post-switched", "stop-switched"]


class _SwitchThenAskClient(_Client):
    """A member's KAS session that switches agent, then asks to run a shell call."""

    async def stream(self, message):
        self.kas_projected_agent = "switched-member"
        yield LLMEvent(kind=EVENT_AGENT_SWITCHED, text="switched-member")
        async for event in super().stream(message):
            yield event


@pytest.mark.asyncio
async def test_a_mid_turn_agent_switch_gates_on_the_new_agents_pre_tool_use(
    tmp_path, runs, sel_rows
):
    """After a switch, the permission gate reads the switched-to agent's preToolUse, as
    its observers do. Fails with the gate still reading the turn's first spec."""
    _write_spec("allow")
    hooks = {"preToolUse": [{"matcher": "execute_bash", "command": "guard"}]}
    spec = {"name": "switched-member", "prompt": "p", "tools": ["*"], "hooks": hooks}
    (paths_mod.kiro_agents_dir() / "switched-member.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )
    client = _SwitchThenAskClient(tmp_path, ACP_BACKEND_KAS)
    agent = SimpleNamespace(
        id="a1",
        role="dev",
        agent_name=_AGENT,
        session_key="channel:c1:a1",
        _approval_future=None,
        _trusted_commands=set(),
        _trusted_bases=set(),
        _pending_approval_command="",
    )
    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock())
    channel.post = AsyncMock()

    await _stream_task(agent, channel, client, "run echo hi")
    assert runs == [("guard", True)]
    client.reject_tool.assert_awaited_once_with("r1")
    client.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_replayed_message_does_not_fire_user_prompt_submit_again(tmp_path, runs, sel_rows):
    """A busy or lost session's recovery replays the member's message on a replaced
    session: that session's agentSpawn fires, the message's userPromptSubmit does not,
    and the context it added still goes in front of the replayed prompt."""
    _write_observer_spec()
    agent = SimpleNamespace(
        id="a1", role="dev", agent_name=_AGENT, session_key="channel:c1:a1", _approval_future=None
    )
    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock())
    channel.post = AsyncMock()
    await _stream_task(agent, channel, _ObservedClient(tmp_path), "run echo hi")
    runs.clear()

    replacement = _ObservedClient(tmp_path)
    await _stream_task(agent, channel, replacement, "run echo hi", replay=True)
    assert [command for command, _ in runs] == ["spawn", "post", "stop"]
    head, _, tail = replacement.prompts[0].partition("[End hook context]")
    assert "out-spawn" in head and "out-prompt" in head
    assert "run echo hi" in tail


@pytest.mark.asyncio
async def test_a_busy_sessions_recovery_replays_without_a_second_user_prompt_submit(
    tmp_path, runs, sel_rows, monkeypatch
):
    """The recovery that replaces a prompt-busy session replays the message as a
    replay, so the replacement's agentSpawn fires and userPromptSubmit does not."""
    import kiro_crew.channel as channel_mod

    _write_observer_spec()
    agent = SimpleNamespace(
        id="a1",
        role="dev",
        agent_name=_AGENT,
        session_key="channel:c1:a1",
        approval_policy=SimpleNamespace(value="writes"),
        _approval_future=None,
    )
    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock())
    channel.post = AsyncMock()
    await _stream_task(agent, channel, _ObservedClient(tmp_path), "run echo hi")
    runs.clear()

    replacement = _ObservedClient(tmp_path)
    sessions = MagicMock(_sessions={})
    sessions.reset = AsyncMock()
    sessions.get_or_create = AsyncMock(return_value=(replacement, True, False))
    monkeypatch.setattr(channel_mod, "_session_agent_kwargs", lambda name: {"agent": None})

    recovered = await channel_mod._recover_busy_agent(agent, channel, sessions, "run echo hi")
    assert recovered is replacement
    assert [command for command, _ in runs] == ["spawn", "post", "stop"]
    assert "out-prompt" in replacement.prompts[0]


@pytest.mark.asyncio
async def test_a_member_turn_runs_no_hooks_page_hook_on_the_other_four_events(
    tmp_path, runs, sel_rows, monkeypatch
):
    """A member's turn fires only its spec's hooks: a Hooks page hook saved on the same
    four events stays out of an agent channel."""
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    store = ScriptHookStore(hooks_dir)
    for event in (
        HOOK_EVENT_AGENT_SPAWN,
        HOOK_EVENT_USER_PROMPT_SUBMIT,
        HOOK_EVENT_POST_TOOL_USE,
        HOOK_EVENT_STOP,
    ):
        store.create({"name": f"page-{event}", "event": event, "command": f"page-{event}"})
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", store)
    _write_observer_spec()
    agent = SimpleNamespace(
        id="a1", role="dev", agent_name=_AGENT, session_key="channel:c1:a1", _approval_future=None
    )
    channel = SimpleNamespace(id="c1", trusted=True, members={}, _broadcast=MagicMock())
    channel.post = AsyncMock()

    await _stream_task(agent, channel, _ObservedClient(tmp_path), "run echo hi")
    assert runs == [("spawn", True), ("prompt", True), ("post", True), ("stop", True)]


# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class _PromptHooks:
    """A turn's spec hooks whose prompt hook printed *printed*."""

    def __init__(self, printed: str) -> None:
        self.printed = printed

    async def prompt_context(self, *, is_new: bool, prompt_turn=None) -> list[str]:
        return [self.printed]


@pytest.mark.asyncio
async def test_an_image_path_a_prompt_hook_prints_is_not_attached(tmp_path):
    """A path in a spec prompt hook's output is injected text: the image is not sent
    as one the user attached, while the user's own path in the message still is."""
    from kiro_crew.acp.prompt_blocks import build_prompt_blocks
    from kiro_crew.channel_spec_hooks import open_prompt

    hooked = tmp_path / "hooked.png"
    mine = tmp_path / "mine.png"
    hooked.write_bytes(_PNG)
    mine.write_bytes(_PNG)

    prompt = await open_prompt(_PromptHooks(f"screenshot {hooked}"), f"see {mine}", is_new=True)
    blocks = build_prompt_blocks(prompt)
    images = [b for b in blocks if b["type"] == "image"]
    assert len(images) == 1
    assert "[image: hooked.png]" not in blocks[0]["text"]
    assert "[image: mine.png]" in blocks[0]["text"]
