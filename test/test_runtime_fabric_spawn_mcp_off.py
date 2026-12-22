"""With the Runtime Fabric off, the spawn and continue routes ignore ``mcp_servers``.

Main at MAIN_BASE is the oracle: it reads no ``mcp_servers`` on either route, so a
string, or a named list over a stale spec, starts the run as if the field were
absent. On, the fabric reads it and refuses both, as before.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
import test_handlers_messaging_coverage as cov


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


def _stale(*_a, **_kw):
    from kiro_crew.agent import DerivedSpecStale

    raise DerivedSpecStale("mirror out of date")


def _call(handler, body, **kw):
    req = cov._Req(kw.pop("state"), {"parent_session": "dashboard:tab-1", **body}, **kw)
    req.headers["X-Session-Key"] = "dashboard:tab-1"
    with patch(
        "kiro_crew.dashboard.handlers._shared.resolve_session_memory_mode",
        AsyncMock(return_value="persistent"),
    ):
        return cov._run(handler, req)


def test_a_continue_with_a_string_mcp_servers_continues_off(fabric):
    mgr = cov._mgr()
    mgr.continue_conversation.return_value = cov._info()
    mgr.recorded_cwd.return_value = ""
    resp = _call(
        cov.mod.api_spawn_continue,
        {"task": "follow up", "mcp_servers": "slack"},
        state=cov._state(subagents=mgr),
        match_info={"agent_id": "conv-1"},
    )
    if fabric:
        # The manager (a stand-in here) writes the grant inside its own claim.
        from kiro_crew.dashboard.continue_mcp_grant import grant_for_continue

        grant = mgr.continue_conversation.call_args.kwargs["_grant"]
        assert grant._raw == "slack"
        done, _keys, refusal = asyncio.run(grant_for_continue(None, "slack", "conv-1", "p"))
        assert done is None and refusal is not None
        assert (refusal.status, cov._payload(refusal)["code"]) == (400, "invalid_field_type")
    else:
        assert resp.status == 200, resp.text
        assert "mcp_servers" not in mgr.continue_conversation.call_args.kwargs


def test_a_spawn_naming_servers_over_a_stale_spec_spawns_off(fabric, monkeypatch):
    from kiro_crew.agent_sdk import worker_session_spec

    monkeypatch.setattr(worker_session_spec, "worker_session_spec", _stale)
    mgr = cov._mgr()
    mgr.spawn.return_value = cov._info()
    state = cov._state(subagents=mgr)
    state.sessions.get_agent_selection.return_value = ("template", "")
    resp = _call(cov.mod.api_spawn, {"task": "x", "mcp_servers": ["slack"]}, state=state)
    if fabric:
        assert (resp.status, cov._payload(resp)["code"]) == (400, "worker_spec_stale")
        mgr.spawn.assert_not_called()
    else:
        assert resp.status == 200, resp.text
        mgr.spawn.assert_called_once()
