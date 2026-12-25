"""The Runtime Fabric's half of :func:`kas_legacy_negotiation._pin_legacy_negotiation`.

With the switch on, gatewayd serves a session's broker-stub servers on Crew's loopback
HTTP front, and the session array carries an ``http`` element in each stub's place
(``mcp_gateway.http_session.stands_for_stub``). Main's pass leaves such an element as
it is: it has no argv. Here it gets the ``timeout`` the stub it replaced would get (a
server that declares ``waitForReady`` stays a stub), and :data:`FRONT_CALL_LIMIT_MS`.
:func:`front_rank` gives it the stub's place in the start order.
Read only with the switch on.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp.kas_legacy_negotiation import _MANAGED_MCP_SERVER_NAMES
from kiro_crew.acp.kas_settings_mcp import KIRO_CLI_MCP_TIMEOUT_MS, _with_timeout
from kiro_crew.mcp_gateway.http_session import stands_for_stub

#: ``requestTimeout`` of a front element: 24 h, the longest KAS lets any call run. KAS ends
#: a call that is silent for 5 minutes on an ``http`` server and for 30 on a stdio one, and
#: a ``requestTimeout`` replaces both that limit and the whole call's. So the engine cuts
#: no call sooner than it cut the stub's, and each tool bounds its own. The connect has its
#: own budget, ``timeout``, which this does not touch.
FRONT_CALL_LIMIT_MS = 24 * 60 * 60 * 1000


def _front_pin(element: dict[str, Any], stub_timeout_ms: int) -> dict[str, Any]:
    # Its declared ``timeout``/``timeoutMs`` rides the element (``http_element``);
    # read as for the stub, never with the url default a remote server gets.
    crew = element.get("name") in _MANAGED_MCP_SERVER_NAMES
    declared = {k: element[k] for k in ("timeout", "timeoutMs") if k in element}
    return {
        "timeout": (
            KIRO_CLI_MCP_TIMEOUT_MS if crew else _with_timeout(declared, stub_timeout_ms)["timeout"]
        )
    }


def pin_front_elements(servers: list[dict[str, Any]], stub_timeout_ms: int) -> list[dict[str, Any]]:
    """*servers* (main's pinned pass) with each front ``http`` element given its stub's pin.

    Copies a pinned element, never mutates: the caller's entries are shared.
    """
    out: list[dict[str, Any]] = []
    for element in servers:
        if isinstance(element, dict) and stands_for_stub(element):
            pin = _front_pin(element, stub_timeout_ms)
            meta = element.get("_meta")
            meta = meta if isinstance(meta, dict) else {}
            kiro = meta.get("kiro")
            kiro = kiro if isinstance(kiro, dict) else {}
            kiro = {"requestTimeout": FRONT_CALL_LIMIT_MS, **kiro, **pin}
            element = {**element, "_meta": {**meta, "kiro": kiro}}
        out.append(element)
    return out


def front_rank(element: Any, last: tuple[str, ...]) -> tuple[int, int] | None:
    """Where ``kas_agents_session_hoist._managed_first`` puts a front ``http`` element, or
    ``None`` for any other, which main's rule places.

    It has no ``command``, so main's rule reads it as a user's remote server. Kiro Crew's
    own goes first, *last* being the ones started last among them: session start waits for
    it, and behind a chat's other servers it held the start for as long as they took. Every
    other one goes last, as its stub does. Known by the token this gateway minted, never by
    its name: a remote server a user named like one of Kiro Crew's stays where it was.
    """
    if not isinstance(element, dict) or not stands_for_stub(element):
        return None
    name = element.get("name")
    if name in _MANAGED_MCP_SERVER_NAMES:
        return 0, last.index(name) + 1 if name in last else 0
    return 3, 0
