"""With the Runtime Fabric off, a parked ``ask_question`` waits on its own route.

Main at MAIN_BASE has no ask watch: each parked call holds its own ``/wait`` for a
slice, and ``POST /api/agent-ask/watch`` is a path it does not have
(``test_runtime_fabric_routes_off``). Off, the tool process builds no watch, so it
sends no watch request and every poll is a whole-slice wait, and the answer still
reaches the call.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from test_mcp_ask_watch import _Gateway, _park

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def test_a_parked_ask_does_mains_per_call_wait_off(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    gateway = _Gateway(4)
    posted: list[tuple[str, bool]] = []
    real = gateway.post

    def post(path, body=None, **kw):
        posted.append((path, bool((body or {}).get("peek"))))
        return real(path, body, **kw)

    gateway.post = post  # type: ignore[method-assign]
    harness = _park(monkeypatch, gateway, 4)
    try:
        assert harness.wait_for(
            lambda: all(len(p) >= 2 for p in gateway.polls.values()),
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        gateway.answer("ask-2")
        assert harness.wait_for(
            lambda: any(r[0] == 2 for r in harness.responses), timeout=FALLBACK_TIMEOUT_SECS
        )
    finally:
        gateway.release()
        harness.close()
    waits = [peek for path, peek in posted if path.endswith("/wait")]
    assert not any(path == "/api/agent-ask/watch" for path, _peek in posted)
    assert waits and not any(waits)


@pytest.mark.parametrize("fabric", ["1", "0"])
def test_the_wait_route_is_mains_handler_off_and_reads_a_peek_on(monkeypatch, fabric) -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_agent_ask_wait
    from kiro_crew.dashboard.server import _register_mcp_routes

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    app = web.Application()
    _register_mcp_routes(app)

    routes = {(r.method, r.resource.canonical): r.handler for r in app.router.routes()}
    handler = routes[("POST", "/api/agent-ask/{ask_id}/wait")]
    if fabric == "0":
        assert handler is api_agent_ask_wait
    else:
        assert handler.__name__ == "api_agent_ask_wait_or_peek"
