"""A pooled backend's ``events/stream``: its frames reach only their subscriber, and the
open request is a stream, not stuck work.

SEP-3415 tags every push notification with the ``events/stream`` request's id under
``_meta["io.modelcontextprotocol/subscriptionId"]``. The server saw the gateway's
forward id, so the frame goes to the stub that owns that pending request, tagged with
that stub's own id; anything else is dropped, as for a ``subscriptions/listen``.
"""

from __future__ import annotations

import pytest
from mcp_gateway_backend_coverage_helpers import _no_real_metrics_file  # noqa: F401 -- autouse
from mcp_gateway_backend_coverage_helpers import _drain, _line, _make_backend

from kiro_crew.mcp_gateway.backend import _PendingRequest
from kiro_crew.mcp_gateway.backend_liveness import (
    _STREAM_METHODS,
    has_recyclable_in_flight,
)

KEY = "io.modelcontextprotocol/subscriptionId"


def _frame(method: str, tag: str, **params: object) -> bytes:
    return _line({"jsonrpc": "2.0", "method": method, "params": {**params, "_meta": {KEY: tag}}})


@pytest.mark.asyncio
async def test_a_push_frame_reaches_only_its_subscriber_under_its_own_id() -> None:
    backend = _make_backend()
    inbox1 = await backend.attach_stub("s1")
    inbox2 = await backend.attach_stub("s2")
    backend._pending_requests["gw-1"] = _PendingRequest("s1", "kc-holder-3", "events/stream")
    backend._pending_requests["gw-2"] = _PendingRequest("s2", 7, "tools/call")
    for method, params in (
        ("notifications/events/active", {"cursor": "c0", "truncated": False, "heartbeatMs": 1000}),
        ("notifications/events/event", {"eventId": "e1", "name": "x", "data": {}, "cursor": "c1"}),
        ("notifications/events/heartbeat", {"cursor": "c2"}),
        ("notifications/events/terminated", {"error": {"code": -32024, "message": "Forbidden"}}),
    ):
        await backend._route_backend_line(_frame(method, "gw-1", **params))
        delivered = await _drain(inbox1)
        assert delivered["method"] == method
        assert delivered["params"]["_meta"] == {KEY: "kc-holder-3"}
    assert inbox1.empty() and inbox2.empty()


@pytest.mark.parametrize(
    ("method", "tag"),
    [
        # Tagged with a request that is no stream.
        ("notifications/events/event", "gw-2"),
        # Tagged with nothing pending.
        ("notifications/events/event", "gw-gone"),
        # A listen stream's own frame, tagged with a push subscription.
        ("notifications/events/list_changed", "gw-1"),
        ("notifications/subscriptions/acknowledged", "gw-1"),
    ],
)
@pytest.mark.asyncio
async def test_a_frame_that_is_not_the_subscription_s_own_is_dropped(method: str, tag: str) -> None:
    backend = _make_backend()
    inbox1 = await backend.attach_stub("s1")
    inbox2 = await backend.attach_stub("s2")
    backend._pending_requests["gw-1"] = _PendingRequest("s1", "kc-holder-3", "events/stream")
    backend._pending_requests["gw-2"] = _PendingRequest("s2", 7, "tools/call")
    await backend._route_backend_line(_frame(method, tag, cursor="c1"))
    assert inbox1.empty() and inbox2.empty()


def test_an_open_push_stream_is_a_stream_not_work() -> None:
    assert "events/stream" in _STREAM_METHODS
    pending = {"gw-1": _PendingRequest("s1", "kc-holder-3", "events/stream")}
    # A holder that leaves with a stream open leaves no tool work behind.
    assert not has_recyclable_in_flight(pending, "s1")


@pytest.mark.asyncio
async def test_a_push_frame_with_a_related_request_still_goes_by_its_tag() -> None:
    backend = _make_backend()
    inbox1 = await backend.attach_stub("s1")
    backend._pending_requests["gw-1"] = _PendingRequest("s1", "kc-holder-3", "events/stream")
    frame = {
        "jsonrpc": "2.0",
        "method": "notifications/events/event",
        "params": {
            "eventId": "e1",
            "name": "x",
            "data": {},
            "_meta": {KEY: "gw-1", "relatedRequestId": "gw-1"},
        },
    }
    await backend._route_backend_line(_line(frame))
    delivered = await _drain(inbox1)
    assert delivered["params"]["_meta"][KEY] == "kc-holder-3"


@pytest.mark.asyncio
async def test_a_cancelled_push_stream_leaves_the_pending_table_and_its_late_frames_drop() -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    await backend.forward_from_stub(
        "s1",
        {"jsonrpc": "2.0", "id": "kc-holder-stream-1", "method": "events/stream", "params": {}},
    )
    (forward,) = [f for f, p in backend._pending_requests.items() if p.method == "events/stream"]
    await backend.forward_from_stub(
        "s1",
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": "kc-holder-stream-1"},
        },
    )
    # A holder reopens streams for as long as it subscribes: none of them stays behind.
    assert forward not in backend._pending_requests
    await backend._route_backend_line(
        _frame("notifications/events/heartbeat", forward, cursor="c9")
    )
    assert inbox.empty()


@pytest.mark.asyncio
async def test_a_push_frame_tagged_with_a_listen_reaches_no_one() -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    backend._pending_requests["gw-3"] = _PendingRequest("s1", "listen-1", "subscriptions/listen")
    await backend._route_backend_line(
        _frame("notifications/events/event", "gw-3", eventId="e1", name="x", data={})
    )
    assert inbox.empty()
