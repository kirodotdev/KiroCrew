"""The Runtime Fabric's half of :func:`kas_legacy_negotiation._pin_legacy_negotiation`.

With the switch on, gatewayd serves a session's broker-stub servers on Crew's loopback
HTTP front, and the session array carries an ``http`` element in each stub's place
(``mcp_gateway.http_session.stands_for_stub``). Main's pass leaves such an element as
it is: it has no argv. Here it gets the ``timeout`` and ``waitForReady`` the stub it
replaced would get. Read only with the switch on.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from kiro_crew.acp.kas_legacy_negotiation import _MANAGED_MCP_SERVER_NAMES
from kiro_crew.acp.kas_settings_mcp import KIRO_CLI_MCP_TIMEOUT_MS, _with_timeout
from kiro_crew.mcp_gateway.http_session import stands_for_stub


def _front_pin(element: dict[str, Any], stub_timeout_ms: int, unwaited: Collection[str]) -> dict:
    # Its declared ``timeout``/``timeoutMs`` rides the element (``http_element``);
    # read as for the stub, never with the url default a remote server gets.
    crew = element.get("name") in _MANAGED_MCP_SERVER_NAMES
    declared = {k: element[k] for k in ("timeout", "timeoutMs") if k in element}
    pin: dict[str, Any] = {
        "timeout": (
            KIRO_CLI_MCP_TIMEOUT_MS if crew else _with_timeout(declared, stub_timeout_ms)["timeout"]
        )
    }
    if not crew and element.get("waitForReady") is True and element.get("name") not in unwaited:
        pin["waitForReady"] = True
    return pin


def pin_front_elements(
    servers: list[dict[str, Any]], stub_timeout_ms: int, unwaited: Collection[str]
) -> list[dict[str, Any]]:
    """*servers* (main's pinned pass) with each front ``http`` element given its stub's pin.

    Copies a pinned element, never mutates: the caller's entries are shared.
    """
    out: list[dict[str, Any]] = []
    for element in servers:
        if isinstance(element, dict) and stands_for_stub(element):
            pin = _front_pin(element, stub_timeout_ms, unwaited)
            meta = element.get("_meta")
            meta = meta if isinstance(meta, dict) else {}
            kiro = meta.get("kiro")
            kiro = {**(kiro if isinstance(kiro, dict) else {}), **pin}
            element = {**element, "_meta": {**meta, "kiro": kiro}}
        out.append(element)
    return out
