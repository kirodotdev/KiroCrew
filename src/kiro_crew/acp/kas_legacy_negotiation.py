"""Pin Crew's own stdio MCP servers to legacy version negotiation on KAS.

They also get kiro-cli's 120 s connect timeout there, and a pooled broker stub
gets its own server's and its ``waitForReady``. Split out of
:mod:`kiro_crew.acp.kas_agents` for its line cap; that module keeps the import
path (``kas_agents._pin_legacy_negotiation``).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from kiro_crew.acp.kas_settings_mcp import KIRO_CLI_MCP_TIMEOUT_MS, _with_timeout
from kiro_crew.acp.mcp_mount_check import stub_server
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway.http_session import stands_for_stub

_MANAGED_MCP_SERVER_NAMES = frozenset(KIROCREW_BIN_MCP_SERVERS)


def _pin_legacy_negotiation(
    servers: list[dict[str, Any]], stub_timeout_ms: int, *, unwaited: Collection[str] = ()
) -> list[dict[str, Any]]:
    """*servers* with Crew's stdio servers on legacy negotiation and each stub's budget set.

    Crew's servers speak the classic ``initialize`` handshake only, and under the
    host's default negotiation each one is cold-started twice per session.
    ``legacy`` starts it once. Each also gets ``timeout``: KAS gives a
    session-level server 60 s to connect unless its ``_meta.kiro`` names one, and
    a Crew server waiting in the gateway's spawn queue after a restart can take
    longer. The engine reads it from 0.66.111 on; 0.66.102 and older ignore it.

    A pooled broker stub of any other server gets ``timeout``, the budget
    :func:`~kiro_crew.acp.kas_settings_mcp.finish_settings_mcp` gives that server
    in the agent block: the ``timeout`` (or ``timeoutMs``) the stub carries from
    its declaration, which KAS does not read on a session-level element, else
    *stub_timeout_ms*. It also gets the ``waitForReady`` its declaration sets,
    unless *unwaited* names it (a server the session's own agent does not load):
    KAS drops that key at the top level of a session-level element, so without it
    there the engine does not wait for the server. An ``http`` element Crew's front
    put in a stub's place (``http_session.stands_for_stub``) gets the ``timeout``
    and ``waitForReady`` that stub would get. Any other server keeps the host's
    defaults. Copies, never mutates: the caller's entries are shared.
    """
    out: list[dict[str, Any]] = []
    for element in servers:
        pin: dict[str, Any] = {}
        if isinstance(element, dict) and stands_for_stub(element):
            # Crew's HTTP front put this in a stub's place, with no argv: the stub's timeout.
            # Its declared ``timeout``/``timeoutMs`` rides the element (``http_element``);
            # read as for the stub, never with the url default a remote server gets.
            crew = element.get("name") in _MANAGED_MCP_SERVER_NAMES
            declared = {k: element[k] for k in ("timeout", "timeoutMs") if k in element}
            pin = {
                "timeout": (
                    KIRO_CLI_MCP_TIMEOUT_MS
                    if crew
                    else _with_timeout(declared, stub_timeout_ms)["timeout"]
                )
            }
            if (
                not crew
                and element.get("waitForReady") is True
                and element.get("name") not in unwaited
            ):
                pin["waitForReady"] = True
        elif (
            isinstance(element, dict)
            and element.get("name") in _MANAGED_MCP_SERVER_NAMES
            and element.get("command")
        ):
            pin = {"versionNegotiation": "legacy", "timeout": KIRO_CLI_MCP_TIMEOUT_MS}
        elif isinstance(element, dict) and stub_server(element):
            pin = {"timeout": _with_timeout(element, stub_timeout_ms)["timeout"]}
            if element.get("waitForReady") is True and element.get("name") not in unwaited:
                pin["waitForReady"] = True
        if pin:
            meta = element.get("_meta")
            meta = meta if isinstance(meta, dict) else {}
            kiro = meta.get("kiro")
            kiro = {**(kiro if isinstance(kiro, dict) else {}), **pin}
            element = {**element, "_meta": {**meta, "kiro": kiro}}
        out.append(element)
    return out
