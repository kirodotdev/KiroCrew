"""Google Antigravity: an allowed new-file ask vouches for the one step that writes it.

Replays ``test/fixtures/acp_frames/antigravity/new-file-live.jsonl`` (live agy
1.4.4): the ``Run create_file?`` ask and its permission request under ``call-1``, the
write as a NEW ``Running edit_file`` step under ``antigravity-session-1:1``, its
``completed``, then ``call-1`` swept ``failed``. Every twin that must still stop the
harness is a variation of those frames. The production names are read through
their modules inside each test, so a revert fails by assertion, not at import.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp import AcpClient
from kiro_crew.acp.harness.antigravity import ANTIGRAVITY_VERIFIED_VERSION
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY, ACP_BACKEND_MIMOCODE

_FIXTURE = Path(__file__).parent / "fixtures/acp_frames/antigravity/new-file-live.jsonl"
_PROMPT = "call-1"
_STEP = "antigravity-session-1:1"
_PLACEHOLDER = "<workspace>"
_MCP_META = {"mcp": {"server": "probe", "tool": "edit_file"}, "is_mcp_tool_call": True}


def _wire(workspace: str) -> list[dict]:
    """The capture's frames, its redacted workspace put back as an absolute path: the
    security floor refuses a write to a target it cannot resolve."""
    lines = _FIXTURE.read_text(encoding="utf-8").splitlines()[1:]
    return [json.loads(line.replace(_PLACEHOLDER, workspace)) for line in lines]


def _pick(frames: list[dict], *, update: str = "", call_id: str = "", status: str = "") -> dict:
    for raw in frames:
        if not update and raw.get("method") == "session/request_permission":
            return copy.deepcopy(raw)
        upd = (raw.get("params") or {}).get("update") or {}
        if (
            update
            and upd.get("sessionUpdate") == update
            and upd.get("toolCallId") == call_id
            and (not status or upd.get("status") == status)
        ):
            return copy.deepcopy(raw)
    raise AssertionError(f"no {update or 'permission'} frame for {call_id} {status}")


class _Frames:
    """The captured turn's five tool frames, copied so a twin can edit its own."""

    def __init__(self, workspace: str) -> None:
        self.path = f"{workspace}/newfile.txt"
        wire = _wire(workspace)
        self.announce = _pick(wire, update="tool_call", call_id=_PROMPT)
        self.ask = _pick(wire)
        self.step = _pick(wire, update="tool_call", call_id=_STEP)
        self.done = _pick(wire, update="tool_call_update", call_id=_STEP, status="completed")
        self.sweep = _pick(wire, update="tool_call_update", call_id=_PROMPT, status="failed")


def _renamed(frames: _Frames, n: int, path: str) -> _Frames:
    """A second prompt/step pair of the same shape: ids suffixed, path replaced."""
    out = copy.deepcopy(frames)
    for raw in (out.announce, out.ask, out.step, out.done, out.sweep):
        text = json.dumps(raw).replace(frames.path, path)
        text = text.replace(f'"{_STEP}"', f'"{_STEP}{n}"').replace(f'"{_PROMPT}"', f'"call-{n}"')
        raw.clear()
        raw.update(json.loads(text))
    out.ask["id"] = n
    out.path = path
    return out


@pytest.fixture
def armed(monkeypatch: pytest.MonkeyPatch):
    """A client armed as its spawn arms it, kill and SEL writes recorded."""
    from kiro_crew import sel as sel_module

    audited: list[dict] = []
    recorder = SimpleNamespace(log_tool_invocation=lambda **kw: audited.append(kw))
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)

    def build(backend: str = ACP_BACKEND_ANTIGRAVITY) -> AcpClient:
        client = AcpClient(acp_backend=backend)
        client._agent_version = ANTIGRAVITY_VERIFIED_VERSION
        client._agent_version_read = True
        client._session_id = "antigravity-session-1"
        client._session_key = "dashboard:test"
        client._kill_process = AsyncMock()
        client._send_response = AsyncMock()
        client._unasked_shell_tripwire = True
        return client

    return build, audited


@pytest.fixture
def ws(tmp_path: Path) -> str:
    return tmp_path.as_posix()


async def _feed(client: AcpClient, *frames: dict) -> None:
    """Each frame as the turn loop reads it: the per-call caches, then the tripwire."""
    for raw in frames:
        msg = JsonRpcMessage.from_dict(raw)
        if msg.method == "session/request_permission":
            client._build_permission_event(msg)
            continue
        if ((msg.params or {}).get("update") or {}).get("sessionUpdate") == "tool_call":
            client._extract_tool_event(msg)
        await client._tripwire_pi_gate(msg)


def _steps(client: AcpClient) -> object:
    """The step -> prompt bindings, read so a client without them fails by assertion."""
    return getattr(client, "_antigravity_new_file_steps", None)


def _prompts(client: AcpClient) -> object:
    return getattr(client, "_antigravity_new_file_prompts", None)


def _state_empty(client: AcpClient) -> None:
    assert _prompts(client) == {}
    assert _steps(client) == {}
    assert client._pi_gate_asked_ids == set()


def _stopped(client: AcpClient, audited: list[dict], call_id: str = _STEP) -> None:
    client._kill_process.assert_awaited_once_with(force=True)
    assert [(row["tool_name"], row["outcome"]) for row in audited] == [
        (call_id, "ran_without_gate")
    ]


@pytest.mark.asyncio
async def test_the_captured_allowed_new_file_keeps_the_session(armed, ws) -> None:
    """The real turn, answered allow as Crew answers it: nothing stops, and the later
    ``failed`` sweep of the asked id leaves no state behind."""
    build, audited = armed
    client = build()
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask)
    assert await client.approve_tool(f.ask["id"])
    await _feed(client, f.step)
    assert _steps(client) == {_STEP: _PROMPT}
    await _feed(client, f.done)
    assert _steps(client) == {}
    await _feed(client, f.sweep)
    client._kill_process.assert_not_awaited()
    assert audited == []
    _state_empty(client)


def _no_prompt(f: _Frames) -> list:
    return [f.step, f.done]


def _other_path(f: _Frames) -> list:
    for raw in (f.step, f.done):
        raw["params"]["update"].get("locations", [{}])[0]["path"] = f"{f.path}.other"
    return ["allow", f.step, f.done]


def _mcp_prompt(f: _Frames) -> list:
    f.ask["params"]["toolCall"]["_meta"] = dict(_MCP_META)
    return ["allow", f.step, f.done]


def _mcp_step(f: _Frames) -> list:
    f.step["params"]["update"]["_meta"] = dict(_MCP_META)
    return ["allow", f.step, f.done]


def _two_prompt_paths(f: _Frames) -> list:
    f.ask["params"]["toolCall"]["locations"].append({"path": f"{f.path}.second"})
    return ["allow", f.step, f.done]


def _step_still_pending(f: _Frames) -> list:
    f.step["params"]["update"]["status"] = "pending"
    return ["allow", f.step, f.done]


def _prompt_swept_first(f: _Frames) -> list:
    return ["allow", f.step, f.sweep, f.done]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(_no_prompt, id="no-prompt"),
        pytest.param(_other_path, id="different-path"),
        pytest.param(_mcp_prompt, id="mcp-marked-prompt"),
        pytest.param(_mcp_step, id="mcp-marked-step-titled-edit_file"),
        pytest.param(_two_prompt_paths, id="prompt-with-two-paths"),
        pytest.param(_step_still_pending, id="step-not-in-progress"),
        pytest.param(_prompt_swept_first, id="prompt-swept-failed-before-completion"),
    ],
)
async def test_an_unpaired_step_still_stops_the_session(armed, ws, shape) -> None:
    build, audited = armed
    client = build()
    f = _Frames(ws)
    frames = shape(f)
    if frames[0] == "allow":
        await _feed(client, f.announce, f.ask)
        assert await client.approve_tool(f.ask["id"])
        frames = frames[1:]
    with pytest.raises(AcpToolGateUnroutable, match="without asking Kiro Crew's gate"):
        await _feed(client, *frames)
    _stopped(client, audited)


@pytest.mark.asyncio
async def test_a_denied_prompt_vouches_for_nothing(armed, ws) -> None:
    build, audited = armed
    client = build()
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask)
    await client.reject_tool(f.ask["id"])
    await _feed(client, f.step)
    assert _steps(client) == {}
    with pytest.raises(AcpToolGateUnroutable, match="without asking"):
        await _feed(client, f.done)
    _stopped(client, audited)


@pytest.mark.asyncio
async def test_a_step_that_opened_before_crew_answered_is_not_vouched_for(armed, ws) -> None:
    """Allowed after the step opened but before it completed: still a stop."""
    build, audited = armed
    client = build()
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask, f.step)
    assert _steps(client) == {}
    assert await client.approve_tool(f.ask["id"])
    with pytest.raises(AcpToolGateUnroutable, match="without asking"):
        await _feed(client, f.done)
    _stopped(client, audited)


@pytest.mark.asyncio
async def test_a_withdrawn_approval_vouches_for_nothing(armed, ws) -> None:
    from kiro_crew import permission_floor

    build, audited = armed
    client = build()
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask)
    with pytest.raises(permission_floor.ApprovalWithdrawn):
        await client.approve_tool(f.ask["id"], withdraw_if=lambda: True)
    await _feed(client, f.step)
    assert _steps(client) == {}
    with pytest.raises(AcpToolGateUnroutable, match="without asking"):
        await _feed(client, f.done)
    _stopped(client, audited)


@pytest.mark.asyncio
async def test_a_grant_that_ended_unsent_is_caught_at_completion(armed, ws) -> None:
    """The step opens while the answer is being written and binds; the write then
    fails unsent, the request is outstanding again, and the completion stops."""
    from kiro_crew.trust_patterns import GrantEnded

    build, audited = armed
    client = build()
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask)

    async def step_then_end(*_args, **_kwargs):
        await _feed(client, f.step)
        raise GrantEnded("ended")

    client._send_response = AsyncMock(side_effect=step_then_end)
    with pytest.raises(GrantEnded):
        await client.approve_tool(f.ask["id"])
    assert _steps(client) == {_STEP: _PROMPT}
    with pytest.raises(AcpToolGateUnroutable, match="without asking"):
        await _feed(client, f.done)
    _stopped(client, audited)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_end", ["completed", "failed"])
async def test_one_prompt_vouches_for_one_step_ever(armed, ws, first_end: str) -> None:
    """A second ``edit_file`` step to the same path, after the bound step ended either
    way, binds nothing and stops."""
    build, audited = armed
    client = build()
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask)
    assert await client.approve_tool(f.ask["id"])
    first_done = copy.deepcopy(f.done)
    first_done["params"]["update"]["status"] = first_end
    await _feed(client, f.step, first_done)
    client._kill_process.assert_not_awaited()
    second = _renamed(f, 2, f.path)
    with pytest.raises(AcpToolGateUnroutable, match="without asking"):
        await _feed(client, second.step, second.done)
    _stopped(client, audited, f"{_STEP}2")


@pytest.mark.asyncio
async def test_a_bound_step_flushed_by_a_step_error_then_completed_keeps_the_session(
    armed, ws
) -> None:
    """A step error reports the still-running write ``failed``; agy re-opens it under
    the same id and completes it once, which the allowed ask still vouches for."""
    build, audited = armed
    client = build()
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask)
    assert await client.approve_tool(f.ask["id"])
    flushed = copy.deepcopy(f.done)
    flushed["params"]["update"]["status"] = "failed"
    await _feed(client, f.step, flushed, copy.deepcopy(f.step), f.done)
    client._kill_process.assert_not_awaited()
    assert audited == []


@pytest.mark.asyncio
async def test_an_existing_file_edit_announcement_binds_nothing(armed, ws) -> None:
    """After an allowed create ask, an existing-file edit's own ``Run edit_file?``
    announcement for the same path, and its same-id ``Running edit_file`` update,
    take nothing from it: the create's own step still pairs."""
    build, audited = armed
    client = build()
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask)
    assert await client.approve_tool(f.ask["id"])
    edit = copy.deepcopy(f.announce)
    edit["params"]["update"].update(toolCallId="call-9", title="Run edit_file?")
    running = copy.deepcopy(f.step)
    running["params"]["update"].update(
        toolCallId="call-9", sessionUpdate="tool_call_update", title="Running edit_file"
    )
    await _feed(client, edit, running)
    assert _steps(client) == {}
    await _feed(client, f.step, f.done)
    client._kill_process.assert_not_awaited()
    assert audited == []


@pytest.mark.asyncio
async def test_crossed_paths_pair_by_exact_path_and_a_misrouted_step_stops(armed, ws) -> None:
    build, audited = armed
    client = build()
    a = _renamed(_Frames(ws), 2, f"{ws}/a.txt")
    b = _renamed(_Frames(ws), 3, f"{ws}/b.txt")
    for pair in (a, b):
        await _feed(client, pair.announce, pair.ask)
        assert await client.approve_tool(pair.ask["id"])
    await _feed(client, b.step, a.step)
    assert _steps(client) == {f"{_STEP}3": "call-3", f"{_STEP}2": "call-2"}
    await _feed(client, b.done, a.done, a.sweep, b.sweep)
    client._kill_process.assert_not_awaited()
    assert audited == []
    _state_empty(client)
    stray = _renamed(_Frames(ws), 4, f"{ws}/c.txt")
    with pytest.raises(AcpToolGateUnroutable, match="without asking"):
        await _feed(client, stray.step, stray.done)
    _stopped(client, audited, f"{_STEP}4")


@pytest.mark.asyncio
async def test_two_asks_on_one_path_bind_oldest_first(armed, ws) -> None:
    build, _ = armed
    client = build()
    base = _Frames(ws)
    a = _renamed(base, 2, base.path)
    b = _renamed(base, 3, base.path)
    for pair in (a, b):
        await _feed(client, pair.announce, pair.ask)
        assert await client.approve_tool(pair.ask["id"])
    await _feed(client, b.step)
    assert _steps(client) == {f"{_STEP}3": "call-2"}
    await _feed(client, a.step)
    assert _steps(client) == {f"{_STEP}3": "call-2", f"{_STEP}2": "call-3"}
    await _feed(client, a.done, b.done)
    client._kill_process.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_same_frames_on_another_backend_are_unchanged(armed, ws) -> None:
    """MiMo Code shares the tripwire: its unasked completion still stops, and nothing
    is recorded for it."""
    build, audited = armed
    client = build(ACP_BACKEND_MIMOCODE)
    f = _Frames(ws)
    await _feed(client, f.announce, f.ask)
    assert await client.approve_tool(f.ask["id"])
    await _feed(client, f.step)
    assert _prompts(client) == {}
    assert _steps(client) == {}
    with pytest.raises(AcpToolGateUnroutable, match="without asking"):
        await _feed(client, f.done)
    client._kill_process.assert_awaited_once_with(force=True)
    assert [row["outcome"] for row in audited] == ["ran_without_gate"]
