"""A codex sub-agent's parsed read, search or list-files approval, judged by its command.

codex-acp 2.13.0 sends the ``tool_call`` frame of such a command with a kind and a
title but no ``rawInput``. To a client that is not an AIR client (Crew) it renders
the approval request with ``kind: "execute"``, ``status: "pending"``, the started
item's title and ``rawInput: {command, cwd}``. A child's request that passes the
guards of ``acp.codex_child_reads`` is rebuilt as the same child's ``unknown``
command with the same text and cwd, so it is judged exactly as that command is. A
main-thread request is never changed.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import (
    _await_routed,
    _drain_audits,
    _feed,
    _make_runtime,
    _register,
    _start_reader,
    _stop_reader,
)
from turn_harness import REJECTED, SlotSpec, TurnScript, run_turn

from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
from kiro_crew.acp.codex_child_reads import (
    codex_read_command_candidate,
    rebuild_as_unknown_command,
)
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    METHOD_REQUEST_PERMISSION,
    METHOD_SESSION_UPDATE,
    STOP_REASON_END_TURN,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until

_TITLE = "Read file 'README.md'"
_READ_FRAME = {
    "sessionUpdate": "tool_call",
    "toolCallId": "call_r1",
    "kind": "read",
    "title": _TITLE,
    "status": "pending",
    "locations": [{"path": "README.md"}],
}
_RAW = {"command": "nl -ba README.md", "cwd": "/repo"}
_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

#: Every command shape reviews r1-r3 raised, plus plain reads.
_SHAPES = [
    "nl -ba README.md",
    "cat README.md",
    "ls src",
    "rg foo src",
    "rg -n -i --no-heading -g '*.py' -e foo -- src",
    "grep -rn foo src",
    "sed -n 1,40p README.md",
    "cat ~/.ssh/id_rsa",
    "cd ~ && cat .ssh/id_rsa",
    "grep -r KEY ~",
    "rg -uu secret",
    "cat ~/.ss?/id_rsa",
    "grep -f~/.ssh/id_rsa -r .",
    "cat<~/.ssh/id_rsa",
    "rg --pre=sh x",
    "find . -exec rm {} +",
    "ls | xargs rm -rf",
    "cat payload | tee -a ~/.bashrc",
    "cat README.md | sort -o ~/.bashrc",
    "cat README.md | uniq - ~/.bashrc",
    "cat README.md | awk 'BEGIN{system(\"sh evil.sh\")}'",
    "cat README.md\nsort -o ~/.bashrc /dev/null",
    "git grep -O sh foo",
    "fd -x rm",
    "cat ~/.{ssh,x}/id_rsa",
    "grep -Rn KEY docs",
    "cat /proc/self/environ",
    "sed -n 1p -i README.md",
    "rg x# | xargs rm -rf .",
    "grep -r KEY#x ~",
    "cat $(whoami)",
    "rm -rf /",
]


def _caches() -> dict:
    return {
        "tool_input_cache": {},
        "tool_input_redacted_cache": {},
        "shell_cache": {},
        "raw_params_cache": {},
        "diff_path_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "harness_tool_name_cache": {},
    }


def _wire_tool_call(call_id: str, title: str, raw_input: object) -> dict:
    """The approval's ``toolCall`` as codex-acp renders it for Crew (``applyStandardFields``)."""
    return {
        "toolCallId": call_id,
        "kind": "execute",
        "status": "pending",
        "title": title,
        "rawInput": raw_input,
    }


def _request(tool_call: dict, sid: str = "child-a") -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "id": 7,
            "method": METHOD_REQUEST_PERMISSION,
            "params": {
                "sessionId": sid,
                "toolCall": tool_call,
                "options": [{"optionId": "approved", "kind": "allow_once", "name": "Yes"}],
            },
        }
    )


def _read_event(
    frame: dict | None = _READ_FRAME,
    raw_input: object = _RAW,
    *,
    title: str | None = None,
    backend: str = ACP_BACKEND_CODEX,
) -> tuple[AcpEvent, JsonRpcMessage, dict]:
    """The parsed read's request as the handle's first build sees it, its message and kwargs."""
    kwargs = {**_caches(), "cache_scope": "child-a", "harness_backend": backend}
    if frame is not None:
        parse_session_update(frame, **kwargs)
    if title is None:
        title = frame["title"] if frame is not None else _TITLE
    msg = _request(_wire_tool_call("call_r1", title, raw_input))
    event, _ = build_permission_event(msg, **kwargs)
    return event, msg, kwargs


def _rebuilt(command: str) -> AcpEvent:
    event, msg, kwargs = _read_event(raw_input={"command": command, "cwd": "/repo"})
    assert event.codex_read_command == {"command": command, "cwd": "/repo"}
    rebuilt = rebuild_as_unknown_command(msg, event, kwargs)
    assert rebuilt is not None
    return rebuilt[0]


def _unknown(command: str) -> AcpEvent:
    """The same child's ``unknown`` command with this text, as codex-acp sends it."""
    raw = {"command": command, "cwd": "/repo"}
    kwargs = {**_caches(), "cache_scope": "child-a", "harness_backend": ACP_BACKEND_CODEX}
    parse_session_update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call_r1",
            # codex-acp's rendered start of an unknown action (commandActionFacts):
            # a running status and a terminal content block, which the rebuild's
            # synthetic frame does not carry.
            "kind": "execute",
            "title": command,
            "status": "in_progress",
            "content": [{"type": "terminal", "terminalId": "call_r1"}],
            "rawInput": dict(raw),
        },
        **kwargs,
    )
    event, _ = build_permission_event(_request(_wire_tool_call("call_r1", command, raw)), **kwargs)
    return event


@pytest.mark.parametrize("command", _SHAPES)
def test_rebuilt_read_is_the_same_event_as_the_unknown_command(command):
    rebuilt, unknown = _rebuilt(command), _unknown(command)
    assert rebuilt == unknown
    assert rebuilt.is_shell is True and rebuilt.shell_command == command
    assert rebuilt.raw_params_trusted is True and rebuilt.codex_read_command is None
    rebuilt.sub_session_id = unknown.sub_session_id = "child-a"
    assert rebuilt.child_low_fidelity is unknown.child_low_fidelity is False


def _child(event: AcpEvent, request_id: str) -> AcpEvent:
    import dataclasses

    return dataclasses.replace(event, request_id=request_id, sub_session_id="child-a")


_MODES = {
    "trust": SlotSpec(key="chat-1-1785", trust=True),
    "reads": SlotSpec(key="chat-1-1785", trust_reads=True),
    "normal": SlotSpec(key="chat-1-1785"),
}


async def _outcome(event: AcpEvent, slot: SlotSpec) -> tuple:
    record = await run_turn(
        TurnScript(events=[event, _DONE], answers={event.request_id: REJECTED}, user_row=False),
        slot=slot,
    )
    cards = record.approval_cards
    return (
        len(record.calls("approve_tool")),
        len(record.calls("reject_tool")),
        len(cards),
        any("UNVERIFIED" in json.dumps(card) for card in cards),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", sorted(_MODES))
@pytest.mark.parametrize(
    "command",
    ["cat README.md", "rg foo src", "ls | xargs rm -rf", "cat README.md | sort -o ~/.bashrc"],
)
async def test_each_mode_treats_the_read_as_the_unknown_command(mode, command):
    slot = _MODES[mode]
    read = await _outcome(_child(_rebuilt(command), "r1"), slot)
    unknown = await _outcome(_child(_unknown(command), "r1"), slot)
    assert read == unknown
    assert read[3] is False  # never the UNVERIFIED card


@pytest.mark.asyncio
async def test_trust_approves_a_plain_child_read():
    approved, rejected, cards, _ = await _outcome(
        _child(_rebuilt("nl -ba README.md"), "r1"), _MODES["trust"]
    )
    assert (approved, cards) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["cat README.md", "ls"])
async def test_reads_mode_approves_a_rebuilt_child_read(command):
    outcome = await _outcome(_child(_rebuilt(command), "r1"), _MODES["reads"])
    assert outcome[:3] == (1, 0, 0)


@pytest.mark.asyncio
async def test_without_the_rebuild_reads_mode_shows_the_unverified_card():
    # Since #56881 Trust approves the unrebuilt request; Reads mode still judges
    # its title alone and shows the UNVERIFIED card.
    event, _, _ = _read_event()
    approved, _, cards, unverified = await _outcome(_child(event, "r1"), _MODES["reads"])
    assert (approved, cards, unverified) == (0, 1, True)


@pytest.mark.parametrize(
    "case",
    [
        "other_backend",
        "no_frame",
        "execute_frame",
        "item_not_started",
        "network_ask",
        "socks_network_ask",
        "extra_permissions",
        "command_not_a_string",
        "empty_command",
        "no_cwd",
        "relative_cwd",
        "mcp_frame",
    ],
)
def test_no_candidate_when_a_guard_fails_on_the_wire(case):
    frame: dict | None = _READ_FRAME
    raw: object = _RAW
    title = None
    backend = ACP_BACKEND_CODEX
    if case == "other_backend":
        backend = ACP_BACKEND_CLAUDE
    elif case == "no_frame":
        frame = None
    elif case == "execute_frame":
        frame = {**_READ_FRAME, "kind": "execute", "title": "make", "rawInput": dict(_RAW)}
        title = "make"
    elif case == "item_not_started":
        # codex-acp titles the approval of an item that did not start with its command.
        title = "nl -ba README.md"
    elif case == "network_ask":
        raw = {**_RAW, "url": "https://example.com"}
    elif case == "socks_network_ask":
        # A SOCKS ask states no url; its title is what tells it apart.
        title = "socks5Tcp network access to example.com"
    elif case == "extra_permissions":
        raw = {**_RAW, "additionalPermissions": {"fileSystem": {"write": ["/"]}}}
    elif case == "command_not_a_string":
        raw = {"command": ["ls"], "cwd": "/repo"}
    elif case == "empty_command":
        raw = {"command": "  ", "cwd": "/repo"}
    elif case == "no_cwd":
        raw = {"command": "ls"}
    elif case == "relative_cwd":
        raw = {"command": "ls", "cwd": "repo"}
    elif case == "mcp_frame":
        frame = {
            **_READ_FRAME,
            "kind": "execute",
            "rawInput": {"server": "kb", "tool": "ask", "arguments": {}},
            "_meta": {"is_mcp_tool_call": True},
        }
    event, _, _ = _read_event(frame, raw, title=title, backend=backend)
    assert event.codex_read_command is None


_PASSING = {
    "harness_backend": ACP_BACKEND_CODEX,
    "tool_call": _wire_tool_call("call_r1", _TITLE, _RAW),
    "cached_shell": False,
    "cached_params": None,
    "harness_tool_name": "exec_command",
    "mcp_server_name": "",
    "envelope_present": False,
    "tool_call_id_reused": False,
}


@pytest.mark.parametrize(
    "override",
    [
        {"envelope_present": True},
        {"tool_call_id_reused": True},
        {"cached_shell": None},
        {"cached_shell": True},
        {"cached_params": {"command": "cat README.md"}},
        {"harness_tool_name": ""},
        {"mcp_server_name": "kb"},
        {"tool_call": _wire_tool_call("call_r1", _TITLE, {"command": "ls", "cwd": 3})},
        {"tool_call": {**_wire_tool_call("call_r1", _TITLE, _RAW), "content": [{"x": 1}]}},
    ],
    ids=lambda o: next(iter(o)),
)
def test_each_guard_alone_refuses_the_candidate(override):
    assert codex_read_command_candidate(**_PASSING) == _RAW
    assert codex_read_command_candidate(**{**_PASSING, **override}) is None


def test_reused_id_is_still_refused_and_never_rebuilt():
    """A request whose own args contradict the id's cached ones keeps the reused-id refusal."""
    frame = {**_READ_FRAME, "rawInput": {"command": "cat README.md", "cwd": "/repo"}}
    event, _, _ = _read_event(frame, {"command": "rm -rf build", "cwd": "/repo"})
    assert event.tool_call_id_reused is True
    assert event.codex_read_command is None


def test_rebuild_touches_neither_the_wire_message_nor_the_real_caches():
    event, msg, kwargs = _read_event()
    before_msg = json.dumps(msg.params, sort_keys=True)
    before_caches = json.dumps(
        {k: v for k, v in kwargs.items() if isinstance(v, dict)}, sort_keys=True
    )
    assert rebuild_as_unknown_command(msg, event, kwargs) is not None
    assert json.dumps(msg.params, sort_keys=True) == before_msg
    after = json.dumps({k: v for k, v in kwargs.items() if isinstance(v, dict)}, sort_keys=True)
    assert after == before_caches


def _feed_read(reader, sid: str, call_id: str, rid: int) -> None:
    _feed(
        reader,
        {
            "method": METHOD_SESSION_UPDATE,
            "params": {"sessionId": sid, "update": {**_READ_FRAME, "toolCallId": call_id}},
        },
    )
    _feed(
        reader,
        {
            "jsonrpc": "2.0",
            "id": rid,
            "method": METHOD_REQUEST_PERMISSION,
            "params": {
                "sessionId": sid,
                "toolCall": _wire_tool_call(call_id, _TITLE, _RAW),
                "options": [{"optionId": "reject_once", "name": "Reject", "kind": "reject_once"}],
            },
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("fidelity_aware", [True, False])
async def test_handle_rebuilds_a_codex_child_read_and_leaves_the_main_thread(fidelity_aware):
    """Through the handle's own dispatch loop: the codex child's request is rebuilt
    before the check that rejects a low-fidelity child for an unaware consumer, so it
    reaches either consumer as a shell event, and the main thread's same call is not
    touched."""
    rt, reader, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_CODEX
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle.child_fidelity_aware = fidelity_aware
    rejected: list = []
    handle._audit_handle_reject = (  # type: ignore[method-assign]
        lambda request_id, title, error, sub_session_id="": rejected.append(error)
    )
    task = await _start_reader(rt)
    try:
        events: list = []
        stored: dict = {}

        async def drive():
            async for ev in handle.prompt("hi", timeout=FALLBACK_TIMEOUT_SECS):
                events.append(ev)
                if ev.kind == EVENT_PERMISSION_REQUEST:
                    stored[ev.request_id] = handle._permission_gate_events.get(ev.request_id)
                    await handle.reject_tool(ev.request_id)

        driver = asyncio.ensure_future(drive())
        req_id = (await _await_routed(rt, "sA"))["sA"]
        # codex-acp names a native sub-agent's owner on the frame that starts it
        # (``test_codex_native_subagent_cards.py``); recorded here directly.
        rt._announced_children["child-a"] = "sA"
        _feed_read(reader, "child-a", "call_c", 91)
        _feed_read(reader, "sA", "call_m", 92)
        _feed(reader, {"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
        await await_until(driver, what="the driver finishing its turn")
        perm = {ev.tool_call_id: ev for ev in events if ev.kind == EVENT_PERMISSION_REQUEST}
        child, main = perm["call_c"], perm["call_m"]
        assert rejected == []
        assert child.sub_session_id == "child-a"
        assert child.is_shell is True and child.shell_command == _RAW["command"]
        assert child.child_low_fidelity is False and child.raw_params_trusted is True
        # The main thread's same call: unchanged, a non-shell read with no params.
        assert main.sub_session_id == "" and main.is_shell is False
        assert main.raw_tool_params is None and main.raw_params_trusted is False
        assert main.title == _TITLE
        # The event the approve-time floor reads is the rebuilt one.
        assert stored[91] is child
        frames = [json.loads(c.args[0].decode()) for c in proc.stdin.write.call_args_list]
        assert any(f.get("id") == 91 and "result" in f for f in frames)
    finally:
        await _drain_audits(rt)
        await _stop_reader(task)
