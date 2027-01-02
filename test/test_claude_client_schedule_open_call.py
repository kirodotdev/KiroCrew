"""A claude chat with its own process finds its turn's ``schedule`` call open.

Such a chat has no session handle, so ``open_calls.take_open_call`` reads the record the
per-chat client keeps (``acp.chat_open_calls``). The frames are claude's live shape: an
empty ``rawInput`` first, the arguments in the refinement that follows.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp._dispatch_parts.tool_call_provenance import (
    MAX_ACTIVE_TOOL_CALLS,
    TOOL_CALL_CACHE_MAX_KEY_CHARS,
)
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE, ACP_BACKEND_PI
from kiro_crew.agent_sdk.open_calls import take_only_open_call, take_open_call
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

_ARGS = {"in_seconds": 60, "text": "probe", "to": "self"}
_CALL = "toolu_0_0"
#: The id Claude Code names the call under, which its request carries.
_OWN_ID = _CALL
_SCHEDULE = "mcp__kirocrew-core__schedule"


def _frame(update: dict, sid: str | None = "sA") -> JsonRpcMessage:
    params: dict = {"update": update}
    if sid is not None:
        params["sessionId"] = sid
    return JsonRpcMessage(method="session/update", params=params)


def _start(tool: str = _SCHEDULE, call: str = _CALL, raw: dict | None = None) -> dict:
    return {
        "_meta": {"claudeCode": {"toolName": tool}},
        "content": [],
        "kind": "other",
        "rawInput": raw or {},
        "sessionUpdate": "tool_call",
        "status": "pending",
        "title": tool,
        "toolCallId": call,
    }


def _refine(call: str = _CALL, parent: str | None = None, raw: dict | None = None) -> dict:
    claude: dict = {"toolName": _SCHEDULE}
    if parent is not None:
        claude["parentToolUseId"] = parent
    return {
        "_meta": {"claudeCode": claude},
        "rawInput": _ARGS if raw is None else raw,
        "sessionUpdate": "tool_call_update",
        "toolCallId": call,
    }


def _client(servers: tuple[str, ...] = ("kirocrew-core", "kirocrew-cron")) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = "sA"
    client._harness_mcp_server_names = lambda: servers
    return client


def _dispatched(
    client: AcpClient, sid: str = "sA", tool: str = _SCHEDULE, call: str = _CALL
) -> SimpleNamespace:
    client._extract_tool_event(_frame(_start(tool, call), sid))
    client._extract_tool_call_refinement(_frame(_refine(call), sid))
    return SimpleNamespace(_client=client)


def test_its_own_schedule_call_is_taken_once():
    provider = _dispatched(_client())
    assert take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_a_finished_call_is_no_longer_open():
    client = _client()
    provider = _dispatched(client)
    client._extract_tool_call_update(
        _frame({"sessionUpdate": "tool_call_update", "toolCallId": _CALL, "status": "completed"})
    )
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


@pytest.mark.parametrize(
    ("servers", "sid", "tool", "args"),
    [
        (("kirocrew-cron",), "sA", _SCHEDULE, _ARGS),
        (("kirocrew-core",), "sB", _SCHEDULE, _ARGS),
        (("kirocrew-core",), "sA", "mcp__kirocrew-cron__schedule", _ARGS),
        (("kirocrew-core",), "sA", _SCHEDULE, {**_ARGS, "to": "x"}),
    ],
)
def test_no_other_call_vouches(servers, sid, tool, args):
    provider = _dispatched(_client(servers), sid=sid, tool=tool)
    assert not take_open_call(provider, "schedule", args, exact=True, request_id=_OWN_ID)


def test_an_eager_frame_vouches_for_nothing_until_its_own_update():
    """claude-agent-acp sends a sub-agent's call here first, unstamped and with its
    arguments, when it asks permission for it: only the call's own update is proof."""
    client = _client()
    provider = SimpleNamespace(_client=client)
    client._extract_tool_event(_frame(_start(raw=_ARGS)))
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)
    client._extract_tool_call_refinement(_frame(_refine()))
    assert take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


@pytest.mark.parametrize(
    "later",
    [
        _frame(_refine(parent="toolu_agent_0")),
        _frame(_refine(), sid=None),
        _frame(_refine(), sid="sB"),
    ],
    ids=["stamped", "sessionless", "foreign"],
)
def test_an_update_not_its_own_bars_the_call(later):
    client = _client()
    provider = SimpleNamespace(_client=client)
    client._extract_tool_event(_frame(_start(raw=_ARGS)))
    client._extract_tool_call_refinement(later)
    client._extract_tool_call_refinement(_frame(_refine()))
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_its_arguments_outlive_the_permission_cache():
    client = _client()
    provider = _dispatched(client)
    client._tool_call_params.clear()
    assert take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_many_sub_agent_calls_leave_its_own_call_trusted():
    client = _client()
    for n in range(MAX_ACTIVE_TOOL_CALLS + 5):
        child = {**_start("Read", f"toolu_child_{n}")}
        child["_meta"] = {"claudeCode": {"toolName": "Read", "parentToolUseId": "toolu_agent_0"}}
        client._extract_tool_event(_frame(child))
    assert take_open_call(_dispatched(client), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_a_long_wire_id_is_held_bounded():
    client = _client()
    long_id = "toolu_" + "x" * (TOOL_CALL_CACHE_MAX_KEY_CHARS * 4)
    provider = _dispatched(client, call=long_id)
    tracker = client._core_call_tracker
    assert all(len(key) <= TOOL_CALL_CACHE_MAX_KEY_CHARS for key in tracker.active_calls)
    assert take_open_call(provider, "schedule", _ARGS, exact=True, request_id=long_id)
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=long_id)


def test_a_status_update_with_no_arguments_settles_nothing():
    client = _client()
    provider = SimpleNamespace(_client=client)
    client._extract_tool_event(_frame(_start(raw=_ARGS)))
    client._extract_tool_call_refinement(_frame(_refine(raw={})))
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_a_streamed_input_vouches_only_for_its_latest_set():
    """claude-agent-acp sends a call's input as each top-level field completes and marks
    no frame as the last: a request matching an earlier set is not the call it runs."""
    client = _client()
    provider = SimpleNamespace(_client=client)
    first = {"in_seconds": 60}
    client._extract_tool_event(_frame(_start()))
    client._extract_tool_call_refinement(_frame(_refine(raw=first)))
    client._extract_tool_call_refinement(_frame(_refine(raw={**first, "text": "probe"})))
    client._extract_tool_call_refinement(_frame(_refine()))
    client._extract_tool_call_refinement(_frame(_refine(raw=first)))  # an older frame, late
    assert not take_open_call(provider, "schedule", first, exact=True, request_id=_OWN_ID)
    assert take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_arguments_its_own_frames_change_bar_the_call():
    """A set that changes a field is no streamed growth: which one runs is not known."""
    client = _client()
    provider = SimpleNamespace(_client=client)
    other = {**_ARGS, "text": "other"}
    client._extract_tool_event(_frame(_start()))
    client._extract_tool_call_refinement(_frame(_refine()))
    client._extract_tool_call_refinement(_frame(_refine(raw=other)))
    assert not take_open_call(provider, "schedule", other, exact=True, request_id=_OWN_ID)
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_a_frame_sent_again_keeps_the_arguments_it_vouches_for():
    client = _client()
    provider = _dispatched(client)
    client._extract_tool_event(_frame(_start()))
    assert take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_arguments_under_the_cap_in_characters_are_kept():
    """The cap counts characters: text JSON would escape six-fold still fits."""
    from kiro_crew.acp.chat_open_calls import MAX_RETAINED_ARGS_CHARS

    text = "\u6f22" * (MAX_RETAINED_ARGS_CHARS // 2)
    assert len(json.dumps({"text": text})) > MAX_RETAINED_ARGS_CHARS
    client = _client()
    args = {**_ARGS, "text": text}
    client._extract_tool_event(_frame(_start()))
    client._extract_tool_call_refinement(_frame(_refine(raw=args)))
    assert take_open_call(
        SimpleNamespace(_client=client), "schedule", args, exact=True, request_id=_OWN_ID
    )


def test_arguments_past_the_cap_bar_the_call_and_are_not_logged(caplog):
    from kiro_crew.acp.chat_open_calls import MAX_RETAINED_ARGS_CHARS

    secret = "s3cr3t-" + "x" * MAX_RETAINED_ARGS_CHARS
    args = {**_ARGS, "text": secret}
    client = _client()
    client._extract_tool_event(_frame(_start()))
    with caplog.at_level("WARNING", logger="kiro_crew.acp.chat_open_calls"):
        client._extract_tool_call_refinement(_frame(_refine(raw=args)))
    assert not take_open_call(
        SimpleNamespace(_client=client), "schedule", args, exact=True, request_id=_OWN_ID
    )
    assert "pass the" in caplog.text
    assert "s3cr3t" not in caplog.text


_END_TURN = {"jsonrpc": "2.0", "id": 4, "result": {"stopReason": "end_turn"}}


def _with_stdout(client: AcpClient, *frames: dict) -> AcpClient:
    reader = asyncio.StreamReader()
    for frame in frames:
        reader.feed_data(json.dumps(frame).encode() + b"\n")
    proc = MagicMock()
    proc.stdout = reader
    proc.returncode = None
    client._process = proc
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("opened", ["before", "during"])
async def test_no_call_outlives_its_turn(opened):
    """A call left from a turn that was cancelled, or one of a turn that ended, vouches
    for no request while another turn runs."""
    client = _with_stdout(_client(), _END_TURN)
    provider = SimpleNamespace(_client=client)
    if opened == "before":
        _dispatched(client)
    async with aclosing(client._prompt_loop(4, timeout=FALLBACK_TIMEOUT_SECS)) as loop:
        async for _action, _msg in loop:
            if opened == "before":
                assert not take_open_call(
                    provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID
                )
            else:
                _dispatched(client)
            break
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


@pytest.mark.asyncio
async def test_a_send_message_turn_finds_its_own_call():
    """The reader behind ``send_message`` emits no refinement, yet its own update still
    says the claude call is this turn's."""
    client = _with_stdout(_client())
    provider = SimpleNamespace(_client=client)
    for update in (_start(), _refine()):
        frame = {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": "sA", "update": update},
        }
        client._process.stdout.feed_data(json.dumps(frame).encode() + b"\n")
    turn = asyncio.ensure_future(client._read_prompt_response(4, FALLBACK_TIMEOUT_SECS))
    taken = await async_wait_until(
        lambda: take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID),
        describe=lambda: "the turn's own schedule call is open",
    )
    assert taken
    client._process.stdout.feed_data(json.dumps(_END_TURN).encode() + b"\n")
    await finished(turn, "the send_message turn")


@pytest.mark.parametrize("request_id", ["", "toolu_turn_before"])
def test_only_a_request_under_its_own_id_takes_a_claude_call(request_id):
    """A late request of the turn before, with the arguments the call has so far, must not
    take it: only the call's own id does."""
    provider = _dispatched(_client())
    assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=request_id)
    assert take_open_call(provider, "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_a_childs_stamped_wait_competes_until_it_settles():
    """A sub-agent's ``wait`` stamped from its first frame vouches for nothing, yet while it
    is open the conductor's own ``wait`` is not known to be the one that asks."""
    wait = "mcp__kirocrew-core__wait"
    seconds = {"seconds": 300}
    client = _client()
    provider = SimpleNamespace(_client=client)
    child = _start(wait, "toolu_child", seconds)
    child["_meta"]["claudeCode"]["parentToolUseId"] = "toolu_agent"
    client._extract_tool_event(_frame(child))
    client._extract_tool_event(_frame(_start(wait, _CALL)))
    own = {**_refine(_CALL, raw=seconds)}
    own["_meta"]["claudeCode"]["toolName"] = wait
    client._extract_tool_call_refinement(_frame(own))
    assert take_only_open_call(provider, "wait", request_id=_OWN_ID, seconds=300) is None
    client._extract_tool_call_update(
        _frame(
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "toolu_child",
                "status": "completed",
            }
        )
    )
    assert take_only_open_call(provider, "wait", request_id=_OWN_ID, seconds=300) == seconds


@pytest.mark.parametrize("request_id", ["", "toolu_turn_before"])
def test_a_late_ping_under_another_id_leaves_a_claude_wait(request_id):
    """A ping of the turn before with the same ``seconds`` does not take this turn's wait."""
    wait = "mcp__kirocrew-core__wait"
    seconds = {"seconds": 300}
    client = _client()
    provider = SimpleNamespace(_client=client)
    client._extract_tool_event(_frame(_start(wait, _CALL)))
    own = {**_refine(_CALL, raw=seconds)}
    own["_meta"]["claudeCode"]["toolName"] = wait
    client._extract_tool_call_refinement(_frame(own))
    assert take_only_open_call(provider, "wait", request_id=request_id, seconds=300) is None
    assert take_only_open_call(provider, "wait", request_id=_OWN_ID, seconds=300) == seconds


@pytest.mark.parametrize(
    ("backend", "tool"),
    [
        (ACP_BACKEND_OPENCODE, "kirocrew-core_schedule"),
        (ACP_BACKEND_PI, "mcp__kirocrew_core__schedule"),
    ],
)
def test_another_backends_schedule_call_vouches_for_nothing(backend, tool):
    """Only a claude client keeps the record, so these wake-ups stay untrusted."""
    client = AcpClient(acp_backend=backend)
    client._session_id = "sA"
    client._harness_mcp_server_names = lambda: ("kirocrew-core", "kirocrew-cron")
    start = {k: v for k, v in _start(tool, raw=_ARGS).items() if k != "_meta"}
    refine = {k: v for k, v in _refine().items() if k != "_meta"}
    client._extract_tool_event(_frame(start))
    client._extract_tool_call_refinement(_frame(refine))
    provider = SimpleNamespace(_client=client)
    for request_id in ("", _OWN_ID):
        assert not take_open_call(provider, "schedule", _ARGS, exact=True, request_id=request_id)
    assert getattr(client, "_core_call_tracker", None) is None
