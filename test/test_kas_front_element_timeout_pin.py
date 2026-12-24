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
from kiro_crew.acp.session_handle import AcpSessionHandle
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


#: The engine's own limits for one call of a server that names no ``requestTimeout``
#: (KAS 0.66.179 and 0.66.182, ``limitsFor``), in ms.
_ENGINE_HTTP_IDLE, _ENGINE_STDIO_IDLE, _ENGINE_TOTAL = 300_000, 1_800_000, 86_400_000


def _call_limits(element: dict) -> tuple[float, float]:
    """``(idle, total)`` ms the engine gives a call of *element*, as ``limitsFor`` does."""
    asked = element.get("_meta", {}).get("kiro", {}).get("requestTimeout")
    if asked == 0:
        return float("inf"), float("inf")
    default = _ENGINE_STDIO_IDLE if element.get("command") else _ENGINE_HTTP_IDLE
    total = min(_ENGINE_TOTAL if asked is None else asked, _ENGINE_TOTAL)
    return min(max(default, asked or 0), total), total


@pytest.mark.parametrize("name", ["kirocrew-cron", "github"])
@pytest.mark.parametrize("declared", [{}, {"timeout": 5_000}, {"timeoutMs": 600_000}])
def test_a_quiet_call_over_the_front_is_cut_no_sooner_than_over_the_stub(front, name, declared):
    """The engine lets a call of an ``http`` server be silent for 5 minutes, a stdio one's
    for 30; what the server declares is its connect budget and bounds no call."""
    stub = {**_stub(name), **declared}
    [from_stub] = _pin_legacy_negotiation([stub], STUB_MS)
    [pinned] = _pin_legacy_negotiation(
        [http_session.http_element(stub, 40000, FRONT_TOKEN)], STUB_MS
    )
    (idle, total), (stub_idle, stub_total) = _call_limits(pinned), _call_limits(from_stub)
    assert idle >= stub_idle and total == stub_total
    assert _timeout(pinned) == _timeout(from_stub), "the connect budget is the stub's"


def test_a_call_limit_the_stub_itself_named_stays(front):
    stub = {**_stub("github"), "_meta": {"kiro": {"requestTimeout": 90_000}}}
    [pinned] = _pin_legacy_negotiation(
        [http_session.http_element(stub, 40000, FRONT_TOKEN)], STUB_MS
    )
    assert pinned["_meta"]["kiro"]["requestTimeout"] == 90_000


@pytest.mark.parametrize("fabric", ["1", "0"])
def test_crews_own_silence_timer_reads_a_front_server_as_its_stub(front, monkeypatch, fabric):
    """A server no spec declares is known from the session's array alone, where the front
    names it by url: a network server gets 5 minutes of silence, a stdio one 30."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    wire = [
        http_session.http_element(_stub("github"), 40000, FRONT_TOKEN),
        {"type": "http", "name": "remote", "url": "https://r.example/mcp", "headers": []},
    ]
    handle = AcpSessionHandle.__new__(AcpSessionHandle)
    handle._session_id = "s"
    handle.record_mcp_launches(None, wire)
    assert handle._mcp_network_servers == ({"remote"} if fabric == "1" else {"github", "remote"})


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
