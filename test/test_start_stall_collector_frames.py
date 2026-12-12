"""A session-start stall must not credit another start's MCP reports as its own.

When start A times out, a ``StartCollector`` keeps owning its ``session/new``,
and the MCP frames A's session goes on sending are staged into the runtime's
init deque too while any other start (B) is in flight. Those frames carry A's
host id, which nobody knows yet, so B's stall text reads them un-keyed by
server NAME. The text must say the reports are runtime-wide and must not clear
the servers ("not in those servers") while another start is in flight, whether
that start's init is still open or its collector still owns it.
"""

import asyncio

import pytest
from test_session_start_timeout_diagnostics import _roster, _runtime, _stage, _timeout

from kiro_crew.acp.runtime import AcpRequestTimeout
from kiro_crew.acp.types import (
    MCP_ROSTER_COMPLETE_NOTE,
    METHOD_MCP_SERVER_INITIALIZED,
    JsonRpcMessage,
)
from kiro_crew.testing.wait import await_until


async def _time_out_with_a_collector(rt, late_answer: asyncio.Future, names) -> str:
    """Start A: it times out with an adoptable request, so a collector keeps it."""

    async def a_times_out(method, params, timeout=0, **_kw):
        exc = AcpRequestTimeout(f"Request {method} timed out after 90s")
        exc.req_id = 7
        exc.adopted_future = late_answer
        raise exc

    rt._send_and_await = a_times_out  # type: ignore[method-assign]
    with pytest.raises(AcpRequestTimeout) as caught:
        await rt.create_session(mcp_servers=_roster(*names))
    assert 7 in rt._start_collectors
    assert rt._session_inits_in_flight == 0
    return str(caught.value)


async def _settle_collectors(rt, late_answer: asyncio.Future) -> None:
    late_answer.cancel()
    tasks = [c._task for c in rt._start_collectors.values() if c._task is not None]
    for task in tasks:
        task.cancel()
    await await_until(asyncio.gather(*tasks, return_exceptions=True), what="the collectors settle")


@pytest.mark.asyncio
async def test_a_live_collectors_late_reports_are_called_runtime_wide():
    rt = _runtime()
    rt._start_collect_timeout = 300.0
    late_answer_a: asyncio.Future = asyncio.get_running_loop().create_future()
    try:
        await _time_out_with_a_collector(rt, late_answer_a, ("alpha", "beta"))

        async def b_times_out(method, params, timeout=0, **_kw):
            # While B waits, A's session (host id "sess-A", unknown here) reports
            # both of its servers: the reader loop stages them.
            for name in ("alpha", "beta"):
                rt._stage_init_frame(
                    JsonRpcMessage(
                        method=METHOD_MCP_SERVER_INITIALIZED,
                        params={"sessionId": "sess-A", "serverName": name},
                    )
                )
            raise AcpRequestTimeout(f"Request {method} timed out after 90s")

        rt._send_and_await = b_times_out  # type: ignore[method-assign]
        with pytest.raises(AcpRequestTimeout) as caught:
            await rt.create_session(mcp_servers=_roster("alpha", "beta"))
        text = str(caught.value)
        assert "2 session inits in flight, so these reports are runtime-wide" in text, text
        assert MCP_ROSTER_COMPLETE_NOTE not in text, text
    finally:
        await _settle_collectors(rt, late_answer_a)


@pytest.mark.asyncio
async def test_a_start_is_not_counted_against_its_own_collector():
    # A's own collector is registered after A's text is built, so a lone start
    # whose servers all reported still gets the verdict and no caveat.
    rt = _runtime()
    rt._start_collect_timeout = 300.0
    _stage(rt, METHOD_MCP_SERVER_INITIALIZED, "alpha")
    late_answer: asyncio.Future = asyncio.get_running_loop().create_future()
    try:
        text = await _time_out_with_a_collector(rt, late_answer, ("alpha",))
        assert MCP_ROSTER_COMPLETE_NOTE in text, text
        assert "runtime-wide" not in text, text
    finally:
        await _settle_collectors(rt, late_answer)


@pytest.mark.asyncio
async def test_a_lone_start_with_no_collector_reads_as_before():
    rt = _runtime()
    _stage(rt, METHOD_MCP_SERVER_INITIALIZED, "alpha")
    _stage(rt, METHOD_MCP_SERVER_INITIALIZED, "beta")
    _timeout(rt)
    with pytest.raises(AcpRequestTimeout) as caught:
        await rt.create_session(mcp_servers=_roster("alpha", "beta"))
    assert str(caught.value) == (
        "Request session/new timed out after 90s "
        f"(2/2 session-injected MCP server(s) reported; {MCP_ROSTER_COMPLETE_NOTE})"
    )


@pytest.mark.asyncio
async def test_two_open_inits_withhold_the_verdict():
    # The reports may be the other start's either way, so a complete roster
    # proves nothing about this one: the caveat shows and the verdict does not.
    rt = _runtime()
    rt._session_inits_in_flight = 1  # another init already open
    _stage(rt, METHOD_MCP_SERVER_INITIALIZED, "alpha")
    _stage(rt, METHOD_MCP_SERVER_INITIALIZED, "beta")
    _timeout(rt)
    with pytest.raises(AcpRequestTimeout) as caught:
        await rt.create_session(mcp_servers=_roster("alpha", "beta"))
    text = str(caught.value)
    assert "2 session inits in flight, so these reports are runtime-wide" in text, text
    assert MCP_ROSTER_COMPLETE_NOTE not in text, text
