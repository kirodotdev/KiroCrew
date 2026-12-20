"""The gateway broker stub for one of Crew's own servers, bound to one session.

Crew's identity-bound servers are withheld from an ``mcpServers`` array because an
element the agent spec describes cannot carry this session's identity
(:func:`~kiro_crew.providers.mirrors.identity.identity_bound_crew_servers`). A broker
stub is the one form that still works: the gateway rewriter authored it from the
managed launch, the session it serves is named by the stub token the broker checks on
every call, and gatewayd hands the server that caller per call.

ONE owner for recognising that shape, because the codex mirror and the single-binary
placement (``opencode.place_single_binary_array``) both admit it, and a second copy of
a shape check is the drift that admits a look-alike on one harness only.
"""

from __future__ import annotations

from typing import Any, Mapping

from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.mcp_gateway.hashing import expand_stub_flags
from kiro_crew.providers.mirrors.identity import identity_bound_crew_servers

#: The one transport a broker stub uses. ACP makes stdio the untagged member, so an
#: element with no ``type`` is read as this.
_STUB_TRANSPORT = "stdio"


def stub_registered_servers(args: Any) -> list[str] | None:
    """Every ``--server`` value a broker-stub argv names, or ``None`` if it is not one.

    ``None`` when the argv is not a list of strings, its flag envelope cannot be
    read, or it does not run :data:`~kiro_crew.mcp_gateway.STUB_MODULE`: an element
    that is not the gateway's stub is not vouched for by the gateway.
    """
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return None
    try:
        argv = expand_stub_flags(args)
    except ValueError:
        return None
    if not any(
        token == "-m" and i + 1 < len(argv) and argv[i + 1] == STUB_MODULE
        for i, token in enumerate(argv)
    ):
        return None
    servers: list[str] = []
    for i, token in enumerate(argv):
        if not isinstance(token, str):
            return None
        if token == "--server":
            if i + 1 >= len(argv) or not isinstance(argv[i + 1], str):
                return None
            servers.append(argv[i + 1])
        elif token.startswith("--server="):
            servers.append(token.partition("=")[2])
    return servers


def is_stub_for(stub: Mapping[str, Any], server: str, session_token: str) -> bool:
    """Whether *stub* is exactly the broker-stub shape for *server* bound to *session_token*.

    A stdio element (tagged ``stdio`` or untagged) with a command, whose argv runs the
    broker stub module and registers under exactly one ``--server``, *server*, and
    whose ``env`` is one ``STUB_SESSION_TOKEN_ENV`` pair carrying *session_token*,
    which must be nonempty, plus only ``PER_CHAT_ENV=1`` for a confined session
    (``session_servers.stub_env_binds``). Any other pair, a second token, or a token
    naming another session means the element is not this session's stub.
    """
    if not session_token:
        return False
    if stub.get("name") != server:
        return False
    if str(stub.get("type") or _STUB_TRANSPORT) != _STUB_TRANSPORT:
        return False
    command = stub.get("command")
    if not isinstance(command, str) or not command:
        return False
    if stub_registered_servers(stub.get("args")) != [server]:
        return False
    from kiro_crew.mcp_gateway.session_servers import stub_env_binds

    return stub_env_binds(stub.get("env"), session_token)


def is_session_bound_crew_stub(stub: Mapping[str, Any], session_token: str) -> bool:
    """Whether *stub* is the gateway's broker stub for one of Crew's servers, for THIS session.

    Admits exactly that shape and nothing near it:

    * the name is one of Crew's identity-bound servers that consumes the per-call
      caller gatewayd injects (``managed_server_is_session_bound`` is False for it).
      A server that reads identity from its own process could serve only one session
      from a pooled backend, so it is not admitted;
    * the element is :func:`is_stub_for` that name and *session_token*.

    Fails closed: anything unreadable answers ``False``. Grants, restrictions and any
    narrower set of names a harness admits are not decided here; the caller applies
    them.
    """
    from kiro_crew.mcp_discovery_managed import managed_server_is_session_bound

    if not session_token:
        return False
    server = stub.get("name")
    if not isinstance(server, str) or server not in identity_bound_crew_servers():
        return False
    if managed_server_is_session_bound(server):
        return False
    return is_stub_for(stub, server, session_token)
