"""Progress notifications on a pooled backend reach the one stub whose call they report.

A client chooses its own ``progressToken``, and one that numbers them by request
(the token is the request's own id) gives every chat the same tokens. The gateway
forwards each request with a token of its own and restores the chat's token on
the way back, so a progress frame always names one owner. A frame that names no
pending request is still dropped and recorded as before.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp_gateway_backend_coverage_helpers import _no_real_metrics_file  # noqa: F401 -- autouse
from test_mcp_gateway_wedge_ping_gate import _make_backend

from kiro_crew.mcp_caller import CALLER_META_KEY, CallerContext
from kiro_crew.mcp_gateway import hazards


def _backend(stubs: int) -> Any:
    backend = _make_backend()
    backend._record_hazard = MagicMock()
    backend._stub_inboxes.clear()
    backend.inboxes = {}
    for i in range(stubs):
        inbox: asyncio.Queue[bytes] = asyncio.Queue()
        backend._stub_inboxes[f"stub-{i}"] = inbox
        backend.inboxes[f"stub-{i}"] = inbox
    backend.refcount = stubs
    return backend


def _call(rid: Any, token: Any = None, name: str = "wait") -> dict[str, Any]:
    params: dict[str, Any] = {"name": name, "arguments": {}}
    if token is not None:
        params["_meta"] = {"progressToken": token}
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": params}


def _upstream(backend: Any) -> list[dict[str, Any]]:
    """Every frame the gateway wrote to the backend, in order."""
    return [json.loads(c.args[0]) for c in backend.stdin.write.call_args_list]


def _progress(token: Any, n: int = 1) -> bytes:
    frame = {
        "jsonrpc": "2.0",
        "method": "notifications/progress",
        "params": {"progressToken": token, "progress": n, "message": "waiting"},
    }
    return (json.dumps(frame) + "\n").encode()


def _drain(inbox: asyncio.Queue[bytes]) -> list[dict[str, Any]]:
    out = []
    while not inbox.empty():
        out.append(json.loads(inbox.get_nowait()))
    return out


def _token_of(frame: dict[str, Any]) -> Any:
    return frame["params"]["_meta"]["progressToken"]


class TestSharedTokens:
    @pytest.mark.parametrize("stubs", [2, 4])
    @pytest.mark.parametrize("token", [2, "2", "tool-use-1"])
    @pytest.mark.asyncio
    async def test_each_stub_gets_only_its_own_progress(self, stubs: int, token: Any) -> None:
        backend = _backend(stubs)
        for i in range(stubs):
            await backend.forward_from_stub(f"stub-{i}", _call(token, token))
        sent = _upstream(backend)
        assert (
            len({_token_of(f) for f in sent}) == stubs
        ), "two requests went upstream with one token"
        # The server echoes the token each request reached it with.
        for f in sent:
            await backend._route_backend_line(_progress(_token_of(f)))
        for i in range(stubs):
            got = _drain(backend.inboxes[f"stub-{i}"])
            assert [g["params"]["progressToken"] for g in got] == [token]
        backend._record_hazard.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_token_as_sent_upstream_is_not_a_route(self) -> None:
        """A frame naming a chat's own token, which no request carried upstream, has no owner."""
        backend = _backend(2)
        for i in range(2):
            await backend.forward_from_stub(f"stub-{i}", _call(5, 5))
        await backend._route_backend_line(_progress(5))
        assert all(not _drain(q) for q in backend.inboxes.values())
        backend._record_hazard.assert_called_once_with(hazards.HAZARD_UNATTRIBUTABLE_NOTIFICATION)


class TestNearbyInputs:
    @pytest.mark.asyncio
    async def test_a_call_with_no_token_goes_upstream_unchanged(self) -> None:
        backend = _backend(2)
        await backend.forward_from_stub("stub-0", _call(3))
        (sent,) = _upstream(backend)
        assert "_meta" not in sent["params"]

    @pytest.mark.parametrize("token", [True, 1.5, None, {"x": 1}])
    @pytest.mark.asyncio
    async def test_a_token_mcp_does_not_allow_is_not_rewritten(self, token: Any) -> None:
        backend = _backend(1)
        frame = _call(3)
        frame["params"]["_meta"] = {"progressToken": token}
        await backend.forward_from_stub("stub-0", frame)
        (sent,) = _upstream(backend)
        assert sent["params"]["_meta"]["progressToken"] == token

    @pytest.mark.asyncio
    async def test_progress_for_a_finished_request_is_dropped_and_recorded(self) -> None:
        backend = _backend(2)
        await backend.forward_from_stub("stub-0", _call(7, 7))
        (sent,) = _upstream(backend)
        await backend._route_backend_line(
            (json.dumps({"jsonrpc": "2.0", "id": sent["id"], "result": {}}) + "\n").encode()
        )
        assert [g.get("id") for g in _drain(backend.inboxes["stub-0"])] == [7]
        await backend._route_backend_line(_progress(_token_of(sent)))
        assert all(not _drain(q) for q in backend.inboxes.values())
        backend._record_hazard.assert_called_once_with(hazards.HAZARD_UNATTRIBUTABLE_NOTIFICATION)

    @pytest.mark.asyncio
    async def test_a_token_reused_after_its_request_finished_routes_to_the_new_request(
        self,
    ) -> None:
        backend = _backend(2)
        await backend.forward_from_stub("stub-0", _call(7, 7))
        first = _upstream(backend)[-1]
        await backend._route_backend_line(
            (json.dumps({"jsonrpc": "2.0", "id": first["id"], "result": {}}) + "\n").encode()
        )
        await backend.forward_from_stub("stub-1", _call(7, 7))
        second = _upstream(backend)[-1]
        assert _token_of(second) != _token_of(first)
        _drain(backend.inboxes["stub-0"])
        await backend._route_backend_line(_progress(_token_of(second)))
        assert not _drain(backend.inboxes["stub-0"])
        assert [g["params"]["progressToken"] for g in _drain(backend.inboxes["stub-1"])] == [7]
        backend._record_hazard.assert_not_called()

    @pytest.mark.asyncio
    async def test_progress_after_its_stub_disconnected_reaches_nobody(self) -> None:
        backend = _backend(2)
        await backend.forward_from_stub("stub-0", _call(4, 4))
        await backend.forward_from_stub("stub-1", _call(4, 4))
        gone = _token_of(_upstream(backend)[0])
        await backend.cancel_in_flight_for_stub("stub-0")
        await backend.detach_stub("stub-0")
        await backend._route_backend_line(_progress(gone))
        assert not _drain(backend.inboxes["stub-1"])

    @pytest.mark.asyncio
    async def test_a_private_backend_keeps_the_token_as_sent(self) -> None:
        backend = _backend(1)
        backend.exclusive_token = "conn-1"
        await backend.forward_from_stub("stub-0", _call(2, 2))
        (sent,) = _upstream(backend)
        assert _token_of(sent) == 2
        await backend._route_backend_line(_progress(2))
        assert [g["params"]["progressToken"] for g in _drain(backend.inboxes["stub-0"])] == [2]

    @pytest.mark.asyncio
    async def test_the_caller_block_keeps_the_chats_own_call_id(self) -> None:
        backend = _backend(1)
        backend.supports_caller_identity = True
        caller = CallerContext(session_key="dashboard:s0", from_gateway=True)
        await backend.forward_from_stub("stub-0", _call(2, "tooluse_abc"), caller=caller)
        (sent,) = _upstream(backend)
        assert _token_of(sent) != "tooluse_abc"
        assert sent["params"]["_meta"][CALLER_META_KEY]["toolCallId"] == "tooluse_abc"
