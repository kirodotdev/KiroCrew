"""A claude chat turn's own ``schedule`` call is found as its open call.

claude-agent-acp names a Crew tool only in ``_meta.claudeCode.toolName``. The chat
turn's dispatch reads that stamp with the session's backend and handed servers, so
the tracker keeps the call as ``kirocrew-core``'s and ``open_calls.take_open_call``
matches it; without that match the wake-up the turn schedules arrives untrusted.
The frame is claude's live shape (``test_pi_claude_wait_identity``), with the tool
swapped for ``schedule``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.acp._dispatch_parts.tool_call_provenance import MAX_ACTIVE_TOOL_CALLS
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.open_calls import take_open_call

_ARGS = {"in_seconds": 60, "text": "probe", "to": "self"}
#: The id Claude Code names the call under, which its request carries.
_OWN_ID = "toolu_0_0"
_SCHEDULE = {
    "_meta": {"claudeCode": {"toolName": "mcp__kirocrew-core__schedule"}},
    "content": [],
    "kind": "other",
    "rawInput": _ARGS,
    "sessionUpdate": "tool_call",
    "status": "pending",
    "title": "mcp__kirocrew-core__schedule",
    "toolCallId": "toolu_0_0",
}


class _Harness:
    per_session_state = True

    def __init__(self, servers: tuple[str, ...]) -> None:
        self._servers = servers

    def placed_mcp_servers(self, state: object) -> tuple[str, ...]:
        return self._servers if state is not None else ()


class _Runtime:
    def __init__(self, backend: str, servers: tuple[str, ...]) -> None:
        self.acp_backend = backend
        self._harness = _Harness(servers)
        self._session_harness_states = {"sA": object()}
        self.pid = None
        self.is_alive = lambda: True

    def mark_turn_active(self, session_id: str, active: bool) -> None:
        pass


def _dispatched(backend: str, servers: tuple[str, ...]) -> AcpSessionHandle:
    handle = AcpSessionHandle("sA", asyncio.Queue(), _Runtime(backend, servers))
    handle._handle_update_frame(
        JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": _SCHEDULE})
    )
    return handle


def _provider(handle: AcpSessionHandle) -> SimpleNamespace:
    return SimpleNamespace(_client=SimpleNamespace(_handle=handle))


def _update(
    handle: AcpSessionHandle,
    *,
    call: str = "toolu_0_0",
    sid: str = "sA",
    parent: str = "",
    args: dict | None = None,
) -> None:
    claude: dict = {"toolName": "mcp__kirocrew-core__schedule"}
    if parent:
        claude["parentToolUseId"] = parent
    update = {
        "_meta": {"claudeCode": claude},
        "rawInput": _ARGS if args is None else args,
        "sessionUpdate": "tool_call_update",
        "toolCallId": call,
    }
    params: dict = {"update": update}
    if sid:
        params["sessionId"] = sid
    handle._handle_update_frame(JsonRpcMessage(method="session/update", params=params))


def test_a_claude_turns_schedule_call_is_its_open_call():
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core", "kirocrew-cron"))
    ((_, state),) = handle._tool_tracker.states()
    assert (state.mcp_server_name, state.tool_name) == ("kirocrew-core", "schedule")
    # The first frame may be a sub-agent's sent here unstamped: only the call's own
    # update says it is this turn's.
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)
    _update(handle)
    assert take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


@pytest.mark.parametrize(
    "later",
    [{"parent": "toolu_agent_0"}, {"sid": ""}],
    ids=["stamped", "sessionless"],
)
def test_an_update_not_its_own_bars_the_call(later):
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    _update(handle, **later)
    _update(handle)
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_a_barred_call_stays_barred_when_its_first_frame_comes_again():
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    _update(handle, parent="toolu_agent_0")
    handle._handle_update_frame(
        JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": _SCHEDULE})
    )
    _update(handle)
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_it_vouches_for_the_arguments_its_own_update_gave_not_the_preview():
    """The first frame's arguments may be a preview: a request matching it while the
    update says otherwise is not this call's."""
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    full = {**_ARGS, "text": "the real text"}
    _update(handle, args=full)
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)
    assert take_open_call(_provider(handle), "schedule", full, exact=True, request_id=_OWN_ID)


def test_arguments_its_own_updates_change_bar_the_call():
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    other = {**_ARGS, "text": "other"}
    _update(handle)
    _update(handle, args=other)
    assert not take_open_call(_provider(handle), "schedule", other, exact=True, request_id=_OWN_ID)
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_a_streamed_input_vouches_only_for_its_latest_set():
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    first = {"in_seconds": 60}
    _update(handle, args=first)
    _update(handle)
    assert not take_open_call(_provider(handle), "schedule", first, exact=True, request_id=_OWN_ID)
    assert take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_an_update_with_no_arguments_confirms_nothing():
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    _update(handle, args={})
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_many_sub_agent_calls_leave_its_own_call_trusted():
    handle = AcpSessionHandle(
        "sA", asyncio.Queue(), _Runtime(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    )
    for n in range(MAX_ACTIVE_TOOL_CALLS + 5):
        child = {
            **_SCHEDULE,
            "toolCallId": f"toolu_child_{n}",
            "_meta": {"claudeCode": {**_SCHEDULE["_meta"]["claudeCode"]}},
        }
        child["_meta"]["claudeCode"]["parentToolUseId"] = "toolu_agent_0"
        handle._handle_update_frame(
            JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": child})
        )
        _update(handle, call=f"toolu_child_{n}", parent="toolu_agent_0")
    handle._handle_update_frame(
        JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": _SCHEDULE})
    )
    _update(handle)
    assert take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_no_call_vouches_once_its_turn_ended():
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    _update(handle)
    handle._tool_tracker.spend_all()
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


@pytest.mark.parametrize(
    ("backend", "servers"),
    [
        (ACP_BACKEND_CLAUDE, ("kirocrew-cron",)),
        (ACP_BACKEND_CLAUDE, ()),
        (ACP_BACKEND_KAS, ("kirocrew-core",)),
    ],
)
def test_the_stamp_counts_only_on_claude_for_a_server_it_was_handed(backend, servers):
    handle = _dispatched(backend, servers)
    _update(handle)
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


def test_a_native_childs_schedule_call_vouches_for_no_request():
    """A sub-agent's call on the parent session, stamped with its Agent call, is no
    request of this turn, so its wake-up borrows none of the turn's rights."""
    child = {**_SCHEDULE, "_meta": {"claudeCode": {**_SCHEDULE["_meta"]["claudeCode"]}}}
    child["_meta"]["claudeCode"]["parentToolUseId"] = "toolu_agent_0"
    handle = AcpSessionHandle(
        "sA", asyncio.Queue(), _Runtime(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    )
    handle._handle_update_frame(
        JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": child})
    )
    assert not take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)


@pytest.mark.parametrize("request_id", ["", "toolu_turn_before"])
def test_only_a_request_under_its_own_id_takes_a_claude_call(request_id):
    """claude marks no frame of its input as the last, so a late request of the turn before
    with the same arguments must not take the call: only its own id does."""
    handle = _dispatched(ACP_BACKEND_CLAUDE, ("kirocrew-core",))
    _update(handle)
    assert not take_open_call(
        _provider(handle), "schedule", _ARGS, exact=True, request_id=request_id
    )
    assert take_open_call(_provider(handle), "schedule", _ARGS, exact=True, request_id=_OWN_ID)
