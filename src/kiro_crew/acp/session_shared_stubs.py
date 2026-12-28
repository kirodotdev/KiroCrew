"""Which elements of a session's ``mcpServers`` array are shared broker stubs.

A caller that composes an array of its own beside the one ``AcpClient`` builds
(an edition's override of a ``_<harness>_session_mcp_servers`` seam) has to tell
the elements that attach the session to a shared backend from the rest: a stub
with a backend of its own, a refusing stub, a stub in a session marked per chat,
a translated spec entry, a member mount.

The answer comes from what the client did, never from how an element looks. An
element's shape is written by several parts of the gateway, and a reader that
judges a shape accepts or refuses one spelling more than the writers produce.
So ``AcpClient._resolve_session_mcp_servers`` keeps the broker stubs it builds
the array with (:func:`record_placed_stubs`), and :func:`session_shared_stubs`
lists the elements of that array that still launch one of them and are shared.
An element from anywhere else is never asked about.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.mcp_gateway.session_confinement import is_per_chat_env

if TYPE_CHECKING:
    from kiro_crew.acp.client_class import AcpClient


def record_placed_stubs(client: AcpClient, stubs: list[dict[str, Any]]) -> None:
    """Keep *stubs*, the broker stubs *client* builds its array with, for the read below.

    None is kept in a session marked per chat, the fact the stubs were bound
    with (``AcpClient._pooled_broker_stubs``): each of its stubs runs its server
    itself, unless the stub finds at its start that it launches Kiro Crew's own
    control plane. Only the started stub can tell, so that case is not counted
    as shared either.

    Nothing is read or sorted here, so a session that never asks pays nothing.
    """
    per_chat = is_per_chat_env(getattr(client, "_extra_env", None))
    client._placed_stubs = [] if per_chat else stubs


def session_shared_stubs(client: AcpClient) -> list[dict[str, Any]]:
    """The elements of *client*'s session ``mcpServers`` array that are shared broker stubs.

    An element of the array is listed when both hold:

    * it launches a stub :func:`record_placed_stubs` kept: the same ``name``,
      ``command`` and ``args``. One that a later step of the composition gave
      another launch is not listed;
    * that stub's own parser (``stub.read_stub_flags``) reads ``--poolable`` and
      no ``--refuse`` from the launch. Without the first the gateway gives the
      stub a backend of its own, and with the second it starts nothing.

    It says what the session is handed, not what a started stub ends up doing:
    no stub is started and no gateway asked, and a shared stub still falls back
    to a server of its own when the gateway cannot take it.

    It never resolves the array: empty until *client* has built it, and for an
    array *client* did not build. It is also empty on a backend with no mirror
    (kiro-cli, pi): that backend's broker stubs are appended beside the cached
    array (``AcpClient._pooled_mcp_servers``), so none is an element of it. The
    elements returned are the cached array's own.
    """
    placed = [_launch(stub) for stub in getattr(client, "_placed_stubs", None) or ()]
    ours = [
        element
        for element in getattr(client, "_session_mcp_cache", None) or ()
        if isinstance(element, dict) and _launch(element) in placed
    ]
    if not ours:
        return []
    # At call time: the stub module is its own process's entry point, and only
    # a caller that asks this about an array carrying stubs needs it loaded.
    from kiro_crew.mcp_gateway.stub import read_stub_flags

    shared: list[dict[str, Any]] = []
    for element in ours:
        flags = read_stub_flags(element.get("args"))
        if flags is not None and flags.poolable and not flags.refuse:
            shared.append(element)
    return shared


def _launch(element: dict[str, Any]) -> tuple[Any, Any, Any]:
    """What a session element starts, and the name it starts it under."""
    return element.get("name"), element.get("command"), element.get("args")
