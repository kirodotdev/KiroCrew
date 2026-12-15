"""A front ``http`` element gets the KAS connect ``timeout`` of the stub it replaced.

Crew's loopback HTTP front swaps a session's broker stubs for ``http`` elements before
the KAS pin (``kas_legacy_negotiation._pin_legacy_negotiation``) runs. The pin found a
stub by its ``command`` or its stub argv, which an ``http`` element has neither of, so a
front-served server got the engine's default 60 s to connect. KAS reads
``_meta.kiro.timeout`` on an ``http`` session element as on a stdio one.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.kas_legacy_negotiation import _pin_legacy_negotiation
from kiro_crew.acp.kas_settings_mcp import KIRO_CLI_MCP_TIMEOUT_MS
from kiro_crew.mcp_gateway import STUB_MODULE, http_session

STUB_MS = 150_000
FRONT_TOKEN = "f" * 64


def _stub(name: str) -> dict:
    args = ["-m", STUB_MODULE, "--server", name, "--agent", "kirocrew"]
    return {"name": name, "command": "/usr/bin/python3", "args": args, "env": []}


@pytest.fixture
def front(monkeypatch, runtime_fabric_on):
    """Grant FRONT_TOKEN on the front, as ``serve_over_http`` does before the pin runs.

    The front exists only with the Runtime Fabric on.
    """
    frame = {"token": FRONT_TOKEN, "servers": ["kirocrew-cron", "github"]}
    granted = {"stub-tok": http_session._Granted("/run/gw.sock", frame, 40000, 1)}
    monkeypatch.setattr(http_session, "_GRANTED", granted)


def _timeout(element: dict) -> object:
    return element.get("_meta", {}).get("kiro", {}).get("timeout")


def test_a_front_element_of_a_crew_server_gets_kiro_clis_connect_timeout(front):
    element = http_session.http_element(_stub("kirocrew-cron"), 40000, FRONT_TOKEN)
    [pinned] = _pin_legacy_negotiation([element], STUB_MS)
    assert _timeout(pinned) == KIRO_CLI_MCP_TIMEOUT_MS
    assert pinned["_meta"]["kiro"]["oauth"] == element["_meta"]["kiro"]["oauth"]
    assert "timeout" not in element["_meta"]["kiro"], "the caller's element is copied"


def test_a_front_element_of_another_pooled_server_gets_what_its_stub_gets(front):
    stub = _stub("github")
    [from_stub] = _pin_legacy_negotiation([stub], STUB_MS)
    [pinned] = _pin_legacy_negotiation(
        [http_session.http_element(stub, 40000, FRONT_TOKEN)], STUB_MS
    )
    assert _timeout(pinned) == _timeout(from_stub) == STUB_MS


@pytest.mark.parametrize("declared", [{"timeout": 600_000}, {"timeoutMs": 600_000}])
def test_a_front_element_keeps_the_timeout_its_server_declares(front, declared):
    """The front's element carried no ``timeout``, so a server declaring 600 s
    got the stub default instead of what its stub would have got."""
    stub = {**_stub("github"), **declared}
    [from_stub] = _pin_legacy_negotiation([stub], STUB_MS)
    [pinned] = _pin_legacy_negotiation(
        [http_session.http_element(stub, 40000, FRONT_TOKEN)], STUB_MS
    )
    assert _timeout(pinned) == _timeout(from_stub) == 600_000


def test_an_http_element_that_is_not_ours_is_left_alone(front):
    element = http_session.http_element(_stub("github"), 40000, "o" * 64)
    [out] = _pin_legacy_negotiation([element], STUB_MS)
    assert out is element


def test_off_a_front_shaped_element_keeps_mains_pin(monkeypatch):
    """Off, main's pass runs alone: an ``http`` element is left as it is."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    frame = {"token": FRONT_TOKEN, "servers": ["github"]}
    granted = {"stub-tok": http_session._Granted("/run/gw.sock", frame, 40000, 1)}
    monkeypatch.setattr(http_session, "_GRANTED", granted)
    element = http_session.http_element(_stub("github"), 40000, FRONT_TOKEN)
    [pinned] = _pin_legacy_negotiation([element], STUB_MS)
    assert pinned is element
