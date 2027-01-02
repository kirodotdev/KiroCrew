"""The daemon tells a shared server when a session's connection has ended.

A shared Crew server keeps each session's tool rules under that session's connection
number (``mcp_shared_policy_fabric``). Nothing else tells it the session is gone: its one
pipe stays open for every other session, so without this notice the rules of every session
it ever served would stay until the table's bound pushed them out.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_gateway_backend_coverage_helpers import _no_real_metrics_file  # noqa: F401 -- autouse
from mcp_gateway_backend_coverage_helpers import _frames, _make_backend
from mcp_gatewayd_coverage_helpers import _clean_gateway_globals  # noqa: F401 -- autouse

from kiro_crew.mcp_caller import (
    SESSION_ENDED_NOTIFICATION,
    CallerContext,
    build_tenant_meta,
    tenant_nonce_from_meta,
)
from kiro_crew.mcp_gateway import connection_fabric
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.daemon import connection, identity
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.testing.ids import UNALLOCATABLE_PID

NOTICE = {
    "jsonrpc": "2.0",
    "method": SESSION_ENDED_NOTIFICATION,
    "params": {"_meta": build_tenant_meta("n1")},
}


def _shared_server() -> Backend:
    backend = _make_backend()
    backend.supports_caller_identity = True
    return backend


async def _end(backend: Backend, number: str = "n1") -> None:
    """One connection's whole teardown, as its handler's ``finally`` runs it."""
    caller = CallerContext(session_key="dashboard:chat-1-1", from_gateway=True)
    conn = identity._StubConn("s1", [UNALLOCATABLE_PID], "example", caller, tenant_nonce=number)
    await connection._teardown_connection(
        conn, None, backend, None, BackendPool(max_backends=1), "s1"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_an_ended_connection_is_the_last_thing_its_shared_server_hears_of_it():
    backend = _shared_server()
    await backend.attach_stub("s1")
    await backend.attach_stub("s2")
    await backend.forward_from_stub("s1", {"method": "tools/call", "id": 5}, tenant_nonce="n1")
    await _end(backend)
    call, cancel, notice = _frames(backend)
    # The number on the notice is the one the session's own calls came with.
    assert tenant_nonce_from_meta(call["params"]["_meta"]) == "n1"
    assert cancel["method"] == "notifications/cancelled"
    assert notice == NOTICE


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_off")
async def test_with_the_fabric_off_a_connection_ends_as_on_main():
    backend = _shared_server()
    await backend.attach_stub("s1")
    await _end(backend)
    assert _frames(backend) == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "change",
    [
        {"exclusive_token": "s1"},
        {"supports_caller_identity": False},
        {"_dead_reason": "exited"},
    ],
    ids=["private", "never-given-the-number", "dead"],
)
async def test_a_server_that_keeps_nothing_for_the_session_is_told_nothing(
    change: dict[str, Any],
):
    backend = _shared_server()
    for name, value in change.items():
        setattr(backend, name, value)
    await connection_fabric.tell_session_ended(backend, "n1")
    assert _frames(backend) == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_connection_that_was_given_no_number_ends_without_a_notice():
    backend = _shared_server()
    await _end(backend, number="")
    assert _frames(backend) == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("error", [ConnectionResetError("gone"), RuntimeError("closing")])
async def test_a_notice_the_server_cannot_take_does_not_fail_the_teardown(error: Exception):
    backend = _shared_server()
    backend.stdin.drain.side_effect = error  # type: ignore[attr-defined]
    await _end(backend)
    assert _frames(backend) == [NOTICE]
