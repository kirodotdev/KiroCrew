"""An agent spec's ``hooks`` on KAS, run through Crew's real turn loop.

kiro-cli runs a spec's ``hooks`` itself; KAS's agent schema has no slot for them,
so Crew's turn loop fires them (``agent_sdk.spec_hooks``). These tests drive one
real ``chat_runner._run_chat`` turn on a KAS session, with the real hook store and
the spec on disk, and check that each event kiro-cli runs a hook for runs the
spec's hook here too, with the tool matcher read the way kiro-cli reads it: in
kiro-cli's tool names, not in KAS's call titles.

Only the hook process itself is stubbed (``run_script_hook``): what is under test
is which hooks the turn loop chose to fire.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from chat_runner_coverage_helpers import (
    _answer_card,
    _complete,
    _drive,
    _runner_state,
    _set_stream,
    _slot,
)
from dashboard_approval_helpers import _context_builder

import kiro_crew.config.paths as paths_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
)
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.hooks import ScriptHookResult, ScriptHookStore
from kiro_crew.providers.base import LLMEvent

_AGENT = "kas-hooked"

#: The ``tool_response.output`` each spec hook was handed, in run order.
_OUTPUTS: list = []


@pytest.fixture(autouse=True)
def _fresh_cache():
    spec_hooks._cache.clear()
    yield
    spec_hooks._cache.clear()


@pytest.fixture
def fired(tmp_path, monkeypatch) -> list[tuple[str, str]]:
    """``(event, hook name)`` for every spec hook the turn loop runs."""
    monkeypatch.setattr(
        hooks_mod, "_script_hooks_capability_denied", lambda sk="", agent="", spec_origin="": None
    )
    seen: list[tuple[str, str]] = []
    _OUTPUTS.clear()

    async def run(hook, context="", hook_event=None, **_kwargs):
        if hook.id.startswith("spec:"):
            seen.append((hook.event, hook.command))
            _OUTPUTS.append(((hook_event or {}).get("tool_response") or {}).get("output"))
        return ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event)

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    return seen


def _write_spec(tmp_path, hooks) -> None:
    """The spec where both the turn's agent admission and the hook reader find it."""
    from kiro_crew.agent_discovery import clear_list_agents_cache
    from kiro_crew.config.loader import refresh_materialized_agents

    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    spec = {"name": _AGENT, "prompt": "p", "tools": ["*"], "hooks": hooks}
    (agents / f"{_AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")
    clear_list_agents_cache()
    refresh_materialized_agents()


def _kas_turn(tmp_path, *, is_new: bool, context_builder=None, backend: str = ACP_BACKEND_KAS):
    state, client = _runner_state(
        tmp_path,
        hook_store=ScriptHookStore(tmp_path / "hooks"),
        context_builder=context_builder,
    )
    client.capabilities = capabilities_for(backend)
    client.cwd = str(tmp_path)
    client.session_id = "sess_kas_1"
    client.kas_projected_agent = _AGENT
    # The projection withheld every auto-approval the hooks cover, so the
    # session is fresh: nothing it auto-approves meets a PreToolUse hook.
    client.kas_auto_approved_capabilities = frozenset()
    client.approve_tool = MagicMock(side_effect=lambda *a, **k: _noop())
    state.sessions.get_or_create.return_value = (client, is_new, False)
    slot = _slot()
    slot.agent = _AGENT
    return state, client, slot


async def _noop():
    return None


def _shell_call(*, with_request: bool) -> list[LLMEvent]:
    """KAS's frames for one shell call: no tool id on the call, ``run_command``
    on the permission request (when there is one), a prose title throughout."""
    events = [
        LLMEvent(
            kind=EVENT_TOOL_CALL,
            title="List the files",
            tool_call_id="tc-1",
            tool_kind="execute",
            is_shell=True,
        )
    ]
    if with_request:
        events.append(
            LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="List the files",
                tool_kind="execute",
                tool_input=json.dumps({"command": "ls"}),
                request_id="req-cov-1",
                tool_call_id="tc-1",
                is_shell=True,
                harness_tool_id="run_command",
            )
        )
    events += [
        LLMEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="tc-1",
            tool_output="a.txt",
            tool_final=True,
            tool_kind="execute",
        ),
        LLMEvent(kind=EVENT_TEXT_CHUNK, text="done"),
        _complete(),
    ]
    return events


_EVERY_EVENT = {
    "agentSpawn": [{"command": "spawn"}],
    "userPromptSubmit": [{"command": "prompt"}],
    "preToolUse": [{"matcher": "execute_bash", "command": "pre"}],
    "postToolUse": [{"matcher": "execute_bash", "command": "post"}],
    "stop": [{"command": "stop"}],
}


@pytest.mark.asyncio
async def test_a_new_kas_session_runs_every_spec_hook_event(tmp_path, fired):
    _write_spec(tmp_path, _EVERY_EVENT)
    state, client, slot = _kas_turn(tmp_path, is_new=True)
    _set_stream(client, _shell_call(with_request=True))
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved")
    await _drive(state, slot)
    assert sorted(cmd for _, cmd in fired) == ["post", "pre", "prompt", "spawn", "stop"]
    # Each once: the tool-call frame does not fire PreToolUse a second time.
    assert len(fired) == 5


@pytest.mark.asyncio
async def test_pre_tool_use_runs_once_when_the_gate_ran_before_the_card(tmp_path, fired):
    """The gateway's own gate fires PreToolUse before it draws the approval card,
    so approving the card does not fire it again: kiro-cli runs it once per call."""
    _write_spec(tmp_path, {"preToolUse": [{"matcher": "execute_bash", "command": "pre"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False, context_builder=_context_builder())
    _set_stream(client, _shell_call(with_request=True))
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved")
    await _drive(state, slot)
    assert [cmd for _, cmd in fired] == ["pre"]
    state.context_builder.hooks.on_tool_call.assert_called_once()
    client.approve_tool.assert_called_once()


@pytest.mark.asyncio
async def test_agent_spawn_runs_only_on_the_sessions_first_turn(tmp_path, fired):
    _write_spec(tmp_path, {"agentSpawn": [{"command": "spawn"}], "stop": [{"command": "stop"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    await _drive(state, slot)
    assert [cmd for _, cmd in fired] == ["stop"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("matcher", "runs"),
    [
        ("execute_bash", True),
        ("shell", True),
        ("execute_*", True),
        ("*", True),
        ("fs_write", False),
        ("@git/status", False),
    ],
)
async def test_a_post_tool_use_matcher_reads_kiro_cli_tool_names(tmp_path, fired, matcher, runs):
    """kiro-cli matches a postToolUse hook against its own tool name. KAS's call
    frame names no tool and titles the call in prose, so the turn loop has to
    match on what it knows of the call: the id the permission request stated."""
    _write_spec(tmp_path, {"postToolUse": [{"matcher": matcher, "command": "post"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False)
    _set_stream(client, _shell_call(with_request=True))
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved")
    await _drive(state, slot)
    assert ([cmd for _, cmd in fired] == ["post"]) is runs


@pytest.mark.asyncio
@pytest.mark.parametrize(("matcher", "runs"), [("fs_write", True), ("execute_bash", False)])
async def test_a_post_tool_use_matcher_meets_an_edit_its_request_named(
    tmp_path, fired, matcher, runs
):
    """Not a shell call, so only the permission request's id names the edit."""
    _write_spec(tmp_path, {"postToolUse": [{"matcher": matcher, "command": "post"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False)
    _set_stream(
        client,
        [
            LLMEvent(
                kind=EVENT_TOOL_CALL,
                title="Edit notes",
                tool_call_id="tc-1",
                tool_kind="edit",
            ),
            LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="Edit notes",
                tool_kind="edit",
                tool_input=json.dumps({"path": "notes.md"}),
                request_id="req-cov-1",
                tool_call_id="tc-1",
                harness_tool_id="str_replace",
            ),
            LLMEvent(
                kind=EVENT_TOOL_RESULT,
                tool_call_id="tc-1",
                tool_output="ok",
                tool_final=True,
                tool_kind="edit",
            ),
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="done"),
            _complete(),
        ],
    )
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved")
    await _drive(state, slot)
    assert ([cmd for _, cmd in fired] == ["post"]) is runs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("matcher", "runs"),
    [("@probefs/read_file", True), ("mcp__probefs__read_file", True), ("@other/*", False)],
)
async def test_a_post_tool_use_matcher_meets_an_mcp_call_by_its_server_form(
    tmp_path, fired, matcher, runs
):
    """The request's harness id alone names no MCP form, so the call's trusted
    server and tool are kept beside it, as PreToolUse matches them."""
    _write_spec(tmp_path, {"postToolUse": [{"matcher": matcher, "command": "post"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False)
    identity = {"tool_name": "read_file", "mcp_server_name": "probefs"}
    _set_stream(
        client,
        [
            LLMEvent(
                kind=EVENT_TOOL_CALL, title="@probefs/read_file", tool_call_id="tc-1", **identity
            ),
            LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="@probefs/read_file",
                tool_input=json.dumps({"path": "notes.md"}),
                request_id="req-cov-1",
                tool_call_id="tc-1",
                harness_tool_id="mcp_probefs_read_file",
                **identity,
            ),
            LLMEvent(
                kind=EVENT_TOOL_RESULT, tool_call_id="tc-1", tool_output="ok", tool_final=True
            ),
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="done"),
            _complete(),
        ],
    )
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved")
    await _drive(state, slot)
    assert ([cmd for _, cmd in fired] == ["post"]) is runs


@pytest.mark.asyncio
async def test_post_tool_use_runs_once_on_the_terminal_result(tmp_path, fired):
    """A progress frame carrying partial output is not the finished call: the hook
    runs once, on the terminal result, still meeting the call by its id."""
    _write_spec(tmp_path, {"postToolUse": [{"matcher": "execute_bash", "command": "post"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False)
    events = _shell_call(with_request=True)
    progress = LLMEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="tc-1",
        tool_output="a.t",
        tool_status="in_progress",
        tool_kind="execute",
    )
    events.insert(2, progress)
    _set_stream(client, events)
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved")
    await _drive(state, slot)
    assert [cmd for _, cmd in fired] == ["post"]
    assert _OUTPUTS == ["a.txt"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("matcher", "runs"), [("execute_bash", True), ("fs_read", False)])
async def test_a_later_consent_round_does_not_rename_the_finished_call(
    tmp_path, fired, matcher, runs
):
    """KAS asks once per consent round, each under the call's id. A shell call that
    also reads its directory asks as ``run_command`` and then as ``list_directory``:
    the finished command is the shell call its first request named."""
    _write_spec(tmp_path, {"postToolUse": [{"matcher": matcher, "command": "post"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False)
    events = _shell_call(with_request=True)
    events.insert(
        2,
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="List Directory",
            request_id="req-cov-2",
            tool_call_id="tc-1",
            is_shell=True,
            harness_tool_id="list_directory",
            tool_name="list_directory",
        ),
    )
    _set_stream(client, events)

    def _approve_each_card() -> None:
        for future in slot._approval_futures.values():
            if not future.done():
                future.set_result("approved")

    state.push_slots_update.side_effect = _approve_each_card
    await _drive(state, slot)
    assert client.approve_tool.call_count == 2
    assert ([cmd for _, cmd in fired] == ["post"]) is runs


@pytest.mark.asyncio
async def test_a_post_tool_use_matcher_meets_an_auto_approved_shell_call(tmp_path, fired):
    """No permission request at all: the call's shell classification is what
    names it, as ``execute_bash`` is the only tool kiro-cli runs a command with."""
    _write_spec(tmp_path, {"postToolUse": [{"matcher": "execute_bash", "command": "post"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False)
    _set_stream(client, _shell_call(with_request=False))
    await _drive(state, slot)
    assert [cmd for _, cmd in fired] == ["post"]


@pytest.mark.asyncio
async def test_a_new_kas_session_keeps_its_agent_spawn_output(tmp_path, fired):
    """The first turn's agentSpawn output is kept for the turn after a compaction."""
    _write_spec(tmp_path, {"agentSpawn": [{"command": "spawn"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=True)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    await _drive(state, slot)
    assert [cmd for _, cmd in fired] == ["spawn"]
    state.sessions.remember_agent_spawn_context.assert_called_once()


#: Every harness where Crew, not the harness, fires the spec's ``agentSpawn``.
_CREW_FIRED = sorted(ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _CREW_FIRED)
async def test_the_turn_after_a_compaction_resends_agent_spawn_output_unrun(
    tmp_path, fired, backend
):
    """kiro-cli sends agentSpawn output with every request; where Crew fires the
    hook a compaction drops it, so the first turn after one sends the kept output
    again, and the hook does not run a second time."""
    _write_spec(tmp_path, {"agentSpawn": [{"command": "spawn"}]})
    state, client, slot = _kas_turn(
        tmp_path, is_new=False, context_builder=_context_builder(), backend=backend
    )
    state.sessions.consume_needs_reinjection = MagicMock(return_value=True)
    state.sessions.agent_spawn_context = MagicMock(return_value=("SPAWN-CONTEXT",))
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    await _drive(state, slot)
    assert fired == []
    sent = str(client.stream.call_args_list[0])
    assert "[Hook context]\\nSPAWN-CONTEXT\\n[End hook context]" in sent


@pytest.mark.asyncio
async def test_kiro_cli_gets_no_resent_agent_spawn_output_after_a_compaction(tmp_path, fired):
    """kiro-cli runs the spec's hooks itself, so Crew adds nothing after a compaction."""
    _write_spec(tmp_path, {"agentSpawn": [{"command": "spawn"}]})
    state, client, slot = _kas_turn(
        tmp_path, is_new=False, context_builder=_context_builder(), backend=ACP_BACKEND_KIRO
    )
    state.sessions.consume_needs_reinjection = MagicMock(return_value=True)
    state.sessions.agent_spawn_context = MagicMock(return_value=("SPAWN-CONTEXT",))
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    await _drive(state, slot)
    assert "SPAWN-CONTEXT" not in str(client.stream.call_args_list[0])


@pytest.mark.asyncio
async def test_a_warm_turn_without_a_compaction_does_not_resend_it(tmp_path, fired):
    _write_spec(tmp_path, {"agentSpawn": [{"command": "spawn"}]})
    state, client, slot = _kas_turn(tmp_path, is_new=False, context_builder=_context_builder())
    state.sessions.agent_spawn_context = MagicMock(return_value=("SPAWN-CONTEXT",))
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    await _drive(state, slot)
    assert "SPAWN-CONTEXT" not in str(client.stream.call_args_list[0])
