"""Which required servers count as served on Crew's HTTP front, by name.

``mcp_spawn_gate_read.through_gateway`` reads the daemon's spawn gate when ANY required
server waits there: a broker stub, or a server this session was granted on the front.
``http_session.served_on_front`` answers for the one server it is asked about, so a
grant that does not name a server says nothing about it, for the gate read and for the
front re-attempt rule alike.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp.mcp_reattempt import is_front_connection_failure
from kiro_crew.acp.mcp_spawn_gate_read import through_gateway
from kiro_crew.mcp_gateway import http_session

STUB_TOKEN = "stub-tok"


@pytest.fixture
def grant(monkeypatch, runtime_fabric_on):
    """Grant STUB_TOKEN's session only ``kirocrew-core`` on the front (Runtime Fabric on)."""
    frame = {"token": "t" * 64, "servers": ["kirocrew-core"]}
    granted = {STUB_TOKEN: http_session._Granted("/run/gw.sock", frame, 40000, 1)}
    monkeypatch.setattr(http_session, "_GRANTED", granted)


def _handle(**launches) -> SimpleNamespace:
    return SimpleNamespace(stub_session_token=STUB_TOKEN, _mcp_launches=launches)


def test_one_front_granted_server_among_the_required_reads_the_gate(grant):
    # The other required server is launched directly, not as a stub.
    handle = _handle(**{"my-server": (("/usr/bin/my-server", "serve"),)})
    assert through_gateway(handle, ("my-server", "kirocrew-core")) is True


def test_a_grant_that_does_not_name_the_server_says_nothing_about_it(grant):
    handle = _handle(**{"kirocrew-cron": (("/venv/bin/kirocrew", "mcp-cron"),)})
    assert through_gateway(handle, ("kirocrew-cron",)) is False
    assert is_front_connection_failure("fetch failed", STUB_TOKEN, "kirocrew-cron") is False
    assert is_front_connection_failure("fetch failed", STUB_TOKEN, "kirocrew-core") is True
