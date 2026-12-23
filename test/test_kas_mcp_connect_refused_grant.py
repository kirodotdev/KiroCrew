"""A stored MCP sign-in the server refuses at connect, on the KAS backend.

The status entries below are the ones a KAS 0.66.179 engine reported for a
remote OAuth server whose stored grant it presented at connect: a ``401`` with
``error="invalid_token"`` (the refreshed token refused too) reads as the SSE
fallback's error, the shape the engine also reports with no grant at all; a
``403`` with ``error="insufficient_scope"`` naming a scope already asked for
reads as ``failedAuthorization``; a ``503`` reads as a failed POST.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.testing.wait import finished

_URL = "https://docs.example.edu/mcp"

_REFUSED_401 = {
    "name": "docs",
    "status": "failed",
    "failedAuthorization": False,
    "errorMessage": "SSE error: Non-200 status code (405)",
}
_REFUSED_403 = {
    "name": "docs",
    "status": "failed",
    "failedAuthorization": True,
    "errorCode": "insufficient_scope",
    "errorMessage": (
        'MCP server "docs" needs scope "docs.read docs.write", which Kiro cannot get by'
        " asking again. Re-authenticate the server to ask again."
    ),
}
_UNAVAILABLE_503 = {
    "name": "docs",
    "status": "failed",
    "failedAuthorization": False,
    "errorMessage": 'Error POSTing to endpoint: {"error": "unavailable"}',
}
# Built from the fallback's shape, not recorded: its stream request answered a status
# that passes (a server error, a request to try later).
_SSE_UNAVAILABLE = {
    "name": "docs",
    "status": "failed",
    "failedAuthorization": False,
    "errorMessage": "SSE error: Non-200 status code (503)",
}
_SSE_THROTTLED = {**_SSE_UNAVAILABLE, "errorMessage": "SSE error: Non-200 status code (429)"}


def _status(server: dict) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": "s1", "servers": [dict(server)]}
    )


def _handle(
    monkeypatch, begun: list, probe_answer: str, probes: list, *, held: bool = True
) -> AcpSessionHandle:
    """A KAS handle mid-turn for a session that declared ``docs`` at :data:`_URL`.

    The KAS grant vault holds a grant for the url when *held*; the server's
    tokenless probe answers *probe_answer*, each probe appended to *probes*.
    """
    from kiro_crew import mcp_discovery, mcp_grant_kas
    from kiro_crew.connections import crew_oauth_proxy

    async def probe_server(server):
        probes.append(server.name)
        server.status = probe_answer
        return server

    async def kas_grant_observed(url):
        return held and url == _URL

    rows = [mcp_discovery.McpServerInfo(name="docs", url=_URL)]
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: rows)
    monkeypatch.setattr(mcp_discovery, "probe_server", probe_server)
    monkeypatch.setattr(mcp_grant_kas, "kas_grant_observed", kas_grant_observed)
    monkeypatch.setattr(crew_oauth_proxy, "is_connection_server", lambda *_: False)

    def begin(session_id, name):
        begun.append((session_id, name))
        return True

    handle = bare_session_handle()
    handle._session_id = "s1"
    handle._session_key = "key-1"
    handle._runtime = SimpleNamespace(
        begin_mcp_sign_in=begin,
        begin_mcp_reattempt=lambda *_: False,
        reattempts_mcp_servers=True,
        is_alive=lambda: True,
    )
    handle._mcp_sign_in_needed = set()
    handle._mcp_sign_in_wanted = set()
    handle._mcp_sign_in_ask = ""
    handle._mcp_sign_in_asked = set()
    handle._mcp_sign_in_completed = set()
    handle._mcp_sign_in_dropped = 0
    handle._mcp_reattempt_waiting = set()
    handle._mcp_reattempt_counts = {}
    handle._mcp_reattempt_dropped = set()
    handle._mcp_reattempt_phase = {}
    handle._mcp_sign_in_kept_apart = set()
    handle._mcp_saved_only = set()
    handle._mcp_pre_registered = frozenset()
    handle._mcp_seen_starting = set()
    handle._mcp_sign_in_probes = {}
    handle._mcp_sign_in_probed = set()
    handle._mcp_sign_in_spent = set()
    handle._mcp_launches = {}
    handle._mcp_network_urls = {"docs": _URL}
    handle._oauth_emitted_servers = set()
    handle._turn_done = asyncio.Event()
    handle._cancelled = False
    handle._mcp_report = McpSessionReport()
    handle._mcp_report.begin_session([])
    return handle


async def _read(handle: AcpSessionHandle, server: dict) -> None:
    """Read one status snapshot as the dispatch loop does, and let any probe land."""
    handle._mcp_report.record_frame(_status(server), owned=True)
    handle._note_mcp_sign_in_status(_status(server), offer=True)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probes")


@pytest.mark.parametrize(
    "server", [_REFUSED_401, _REFUSED_403], ids=["unauthorized", "insufficient-scope"]
)
@pytest.mark.asyncio
async def test_a_stored_grant_refused_at_connect_is_tracked_and_naming_the_server_starts_one_sign_in(
    monkeypatch, server
):
    begun: list = []
    handle = _handle(monkeypatch, begun, "needs_auth", [])
    await _read(handle, server)
    assert handle._mcp_sign_in_needed == {"docs"}
    # Being tracked starts nothing: the user asks by naming the server.
    assert begun == []
    handle.want_mcp_sign_in_named("Sign in to docs")
    handle._offer_mcp_sign_in()
    handle._offer_mcp_sign_in()
    assert begun == [("s1", "docs")]


@pytest.mark.parametrize(
    "server", [_REFUSED_401, _REFUSED_403], ids=["unauthorized", "insufficient-scope"]
)
@pytest.mark.asyncio
async def test_the_session_report_lists_a_refused_stored_grant_as_waiting_for_sign_in(
    monkeypatch, server
):
    handle = _handle(monkeypatch, [], "needs_auth", [])
    await _read(handle, server)
    payload = handle._mcp_report.payload()
    assert (payload["awaiting_auth"], payload["failed"]) == (["docs"], [])


@pytest.mark.parametrize(
    ("server", "probe_answer", "probed"),
    [
        pytest.param(_UNAVAILABLE_503, "error", [], id="unavailable"),
        # A sign-in gateway in front of a backend that is down or busy answers the
        # tokenless probe with a 401; the grant it holds was not refused.
        pytest.param(_SSE_UNAVAILABLE, "needs_auth", ["docs"], id="fallback-server-error"),
        pytest.param(_SSE_THROTTLED, "needs_auth", ["docs"], id="fallback-throttled"),
        # The tokenless probe reaches the same failing server and answers it.
        pytest.param(_REFUSED_401, "error", ["docs"], id="fallback-probe-errors"),
        pytest.param(_REFUSED_401, "ok", ["docs"], id="fallback-probe-needs-no-sign-in"),
    ],
)
@pytest.mark.asyncio
async def test_a_failure_no_sign_in_cures_is_not_offered_one_while_a_grant_is_stored(
    monkeypatch, server, probe_answer, probed
):
    begun: list = []
    probes: list = []
    handle = _handle(monkeypatch, begun, probe_answer, probes)
    await _read(handle, server)
    handle.want_mcp_sign_in_named("Sign in to docs")
    handle._offer_mcp_sign_in()
    assert probes == probed
    assert handle._mcp_sign_in_needed == set()
    assert begun == []
    payload = handle._mcp_report.payload()
    assert (payload["awaiting_auth"], payload["failed"]) == ([], ["docs"])


@pytest.mark.parametrize(
    "server",
    [_SSE_UNAVAILABLE, _SSE_THROTTLED],
    ids=["fallback-server-error", "fallback-throttled"],
)
@pytest.mark.asyncio
async def test_a_fallback_status_that_passes_is_offered_a_sign_in_while_no_grant_is_stored(
    monkeypatch, server
):
    handle = _handle(monkeypatch, [], "needs_auth", [], held=False)
    await _read(handle, server)
    assert handle._mcp_sign_in_needed == {"docs"}
