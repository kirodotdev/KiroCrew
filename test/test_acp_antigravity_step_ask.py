"""Antigravity 1.4.4 asks about a file write under one id and completes it under another.

The ask names a 32-hex prompt id; the step that ran reports ``completed`` as
``<session>:<step>``. The unasked-call tripwire (``AcpClient._tripwire_pi_gate``)
matches it to one approved, still-open ask that named the same built-in and every
file the step names.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness.antigravity import ANTIGRAVITY_VERIFIED_VERSION
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY

_SID = "ba568017-2c21-4ebd-93fb-f28f33f0a461"
_PROMPT = "d3b65e08235449e6ac212c3e46cb8b31"
_STEP = f"{_SID}:25"
_FILE = "/workspace/project/notes.txt"


def _frame(update: dict) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": _SID, "update": update})


def _step(call_id: str, title: str, kind: str = "edit", **extra: object) -> JsonRpcMessage:
    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "kind": kind,
        "rawInput": {"file_path": _FILE},
        **extra,
    }
    update.update({"title": title, "status": "in_progress"} if title else {"status": "pending"})
    return _frame(update)


def _end(call_id: str, status: str = "completed") -> JsonRpcMessage:
    return _frame({"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": status})


def _ask(
    call_id: str, title: str, kind: str = "edit", request_id: int = 7, raw: dict | None = None
) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=request_id,
        method="session/request_permission",
        params={
            "sessionId": _SID,
            "toolCall": {
                "toolCallId": call_id,
                "title": title,
                "kind": kind,
                "status": "pending",
                "rawInput": raw or {"TargetFile": _FILE, "CodeContent": "hello"},
            },
            "options": [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
            ],
        },
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> AcpClient:
    """An Antigravity client armed as its spawn arms it; kill and SEL are recorded."""
    from kiro_crew import sel as sel_module

    recorder = SimpleNamespace(log_tool_invocation=lambda **kw: None)
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)
    built = AcpClient(acp_backend=ACP_BACKEND_ANTIGRAVITY)
    built._agent_version = ANTIGRAVITY_VERIFIED_VERSION
    built._agent_version_read = True
    built._session_id = _SID
    built._session_key = "dashboard:test"
    built._kill_process = AsyncMock()
    built._send_response = AsyncMock()
    built._unasked_shell_tripwire = True
    return built


async def _feed(client: AcpClient, *frames: JsonRpcMessage) -> None:
    for msg in frames:
        if msg.method == "session/request_permission":
            client._build_permission_event(msg)
            continue
        if (msg.params or {}).get("update", {}).get("sessionUpdate") == "tool_call":
            client._extract_tool_event(msg)
        await client._tripwire_pi_gate(msg)
        await client._tripwire_permission_state(msg)


def _approve(client: AcpClient, request_id: int = 7) -> None:
    """What ``approve_tool`` does to the tripwire's state before it answers."""
    client._pi_gate_request_tool.pop(str(request_id), None)


@pytest.mark.asyncio
async def test_an_approved_write_that_completes_under_its_step_id_is_left_alone(client) -> None:
    await _feed(client, _ask(_PROMPT, "Run write_to_file?"))
    _approve(client)
    await _feed(client, _step(_STEP, "Running write_to_file"), _end(_STEP), _end(_PROMPT, "failed"))
    client._kill_process.assert_not_awaited()
    assert client._antigravity_asked_tool == {}


@pytest.mark.asyncio
async def test_one_approval_vouches_for_one_step(client) -> None:
    await _feed(client, _ask(_PROMPT, "Run write_to_file?"))
    _approve(client)
    await _feed(client, _step(_STEP, "Running write_to_file"), _end(_STEP))
    with pytest.raises(AcpToolGateUnroutable, match="without asking Kiro Crew's gate"):
        await _feed(client, _step(f"{_SID}:26", "Running write_to_file"), _end(f"{_SID}:26"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ask_title", "step", "answer"),
    [
        pytest.param("Run write_to_file?", _step(_STEP, ""), "approve", id="step-unnamed"),
        pytest.param(
            "Run write_to_file?", _step(_STEP, "Run run_workflow?"), "approve", id="other"
        ),
        pytest.param(
            "Write a file", _step(_STEP, "Running write_to_file"), "approve", id="ask-unnamed"
        ),
        pytest.param(
            "Run write_to_file?",
            _step(_STEP, "Running write_to_file", rawInput={"file_path": "/workspace/other.txt"}),
            "approve",
            id="another-file",
        ),
        pytest.param(
            "Run write_to_file?",
            _step(_STEP, "Running write_to_file", rawInput={"Content": "x"}),
            "approve",
            id="step-names-no-file",
        ),
        pytest.param(
            f"Run {'w' * 300}?", _step(_STEP, f"Running {'w' * 300}"), "approve", id="long-name"
        ),
        pytest.param(
            "Run write_to_file?", _step(_STEP, "Running write_to_file"), "", id="unanswered"
        ),
        pytest.param(
            "Run write_to_file?", _step(_STEP, "Running write_to_file"), "deny", id="denied"
        ),
        pytest.param(
            "Run write_to_file?", _step(_STEP, "Running write_to_file"), "ended", id="ended"
        ),
        pytest.param(
            "Run write_to_file?",
            _step(
                _STEP,
                "write_to_file",
                kind="other",
                _meta={
                    "mcp": {"server": "probe", "tool": "write_to_file"},
                    "is_mcp_tool_call": True,
                },
            ),
            "approve",
            id="mcp",
        ),
        pytest.param(
            "Run run_command?",
            _step(_STEP, "Running run_command", kind="execute", rawInput={"CommandLine": "ls"}),
            "approve",
            id="shell",
        ),
    ],
)
async def test_a_step_no_open_approval_names_still_ends_the_session(
    client, ask_title: str, step: JsonRpcMessage, answer: str
) -> None:
    await _feed(client, _ask(_PROMPT, ask_title))
    if answer in ("approve", "ended"):
        _approve(client)
    if answer == "ended":
        await _feed(client, _end(_PROMPT, "failed"))
    if answer == "deny":
        await client.reject_tool(7)
    with pytest.raises(AcpToolGateUnroutable):
        await _feed(client, step, _end(_STEP))
    client._kill_process.assert_awaited_once_with(force=True)


_OTHER = "/workspace/project/other.txt"
_BOTH = {"file_path": _FILE, "source_path": _OTHER}


@pytest.mark.asyncio
async def test_an_approval_naming_every_file_of_a_multi_file_step_covers_it(client) -> None:
    await _feed(
        client, _ask(_PROMPT, "Run write_to_file?", raw={"TargetFile": _FILE, "SourceFile": _OTHER})
    )
    _approve(client)
    await _feed(client, _step(_STEP, "Running write_to_file", rawInput=_BOTH), _end(_STEP))
    client._kill_process.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        pytest.param({"TargetFile": _FILE}, id="one-of-two-files"),
        pytest.param({"TargetFile": _FILE, "SourceFile": "/w/" + "x" * 5000}, id="path-too-long"),
        pytest.param({f"File{i}": f"/w/{i}" for i in range(40)} | _BOTH, id="too-many-paths"),
    ],
)
async def test_an_approval_that_does_not_fully_cover_the_step_ends_the_session(
    client, raw: dict
) -> None:
    await _feed(client, _ask(_PROMPT, "Run write_to_file?", raw=raw))
    _approve(client)
    with pytest.raises(AcpToolGateUnroutable, match="without asking Kiro Crew's gate"):
        await _feed(client, _step(_STEP, "Running write_to_file", rawInput=_BOTH), _end(_STEP))


@pytest.mark.asyncio
async def test_the_open_asks_kept_are_bounded_and_the_oldest_drops_first(client) -> None:
    from kiro_crew.acp.antigravity_step_ask import MAX_ASKS_KEPT

    for n in range(MAX_ASKS_KEPT + 1):
        await _feed(client, _ask(f"prompt-{n}", "Run write_to_file?", request_id=n))
        _approve(client, n)
    assert len(client._antigravity_asked_tool) == MAX_ASKS_KEPT
    assert "prompt-0" not in client._antigravity_asked_tool
    assert f"prompt-{MAX_ASKS_KEPT}" in client._antigravity_asked_tool


@pytest.mark.asyncio
async def test_asks_that_end_under_their_own_id_leave_no_record(client) -> None:
    for request_id, status in ((7, "completed"), (8, "completed"), (9, "failed")):
        await _feed(client, _ask("call-1", "Run write_to_file?", request_id=request_id))
        if status == "completed":
            _approve(client, request_id)
        else:
            await client.reject_tool(request_id)
        await _feed(client, _end("call-1", status))
    client._kill_process.assert_not_awaited()
    assert client._antigravity_asked_tool == {}


def test_another_backend_records_no_asked_tool() -> None:
    other = AcpClient(acp_backend="mimocode")
    other._unasked_shell_tripwire = True
    other._session_id = _SID
    other._build_permission_event(_ask(_PROMPT, "Run write_to_file?"))
    assert other._antigravity_asked_tool == {}
    assert _PROMPT in other._pi_gate_asked_ids
