"""A hard Stop's abort names the stopped session and its shared sub-agents.

The abort target carries the session's stub token so gatewayd spares the other
chats on a shared runtime. The ``spawn_run`` sub-agents that share a
process die with the stopped session, and their stubs carry tokens of their own,
so the abort names those too. When a run cannot be named (no token, or the run
list cannot be read), the abort covers the whole process, as before.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.mcp_gateway.abort import RuntimeAbortTarget
from kiro_crew.session_lifecycle_parts import turn_stop

PID, SOCK = 4242, "/run/kc/gw.sock"


def _child(token: str) -> SimpleNamespace:
    handle = SimpleNamespace(stub_session_token=token)
    return SimpleNamespace(
        parent_session_key="dashboard:a",
        conversation_key=f"subagent:{token or 'x'}",
        id="r",
        _shared_provider=SimpleNamespace(_handle=handle),
    )


class _Runs:
    def __init__(self, children, *, broken: bool = False) -> None:
        self._children = children
        self._broken = broken

    @property
    def running(self):
        if self._broken:
            raise RuntimeError("half-built run record")
        return self._children

    def has_live_shared_session(self, _key: str) -> bool:
        return True


async def _sent(runs) -> list:
    sent: list = []
    deps = SimpleNamespace(
        logger=MagicMock(),
        get_audit_logger=MagicMock,
        schedule_runtime_abort=lambda target, **_kw: sent.append(target),
    )
    service = SimpleNamespace(_deps=deps, _child_teardown=runs)
    target = RuntimeAbortTarget.build(PID, SOCK, "tok-a")
    session = SimpleNamespace(provider=SimpleNamespace(runtime_abort_target=lambda: target))
    await turn_stop._send_abort_for_session(service, "dashboard:a", session)
    return sent


@pytest.mark.asyncio
async def test_no_sub_agents_keeps_the_sessions_own_token():
    assert await _sent(_Runs([])) == [RuntimeAbortTarget.build(PID, SOCK, "tok-a")]


@pytest.mark.asyncio
async def test_shared_sub_agents_are_named_beside_the_session():
    (target,) = await _sent(_Runs([_child("tok-c")]))
    expected = RuntimeAbortTarget.build(PID, SOCK, "tok-a").with_sessions(("tok-c",))
    assert target == expected
    assert target._session_tokens == ("tok-a", "tok-c")


@pytest.mark.asyncio
@pytest.mark.parametrize("runs", [_Runs([_child("")]), _Runs([], broken=True)])
async def test_a_sub_agent_that_cannot_be_named_aborts_the_whole_process(runs):
    assert await _sent(runs) == [RuntimeAbortTarget.build(PID, SOCK)]
