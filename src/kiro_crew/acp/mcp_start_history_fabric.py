"""Which MCP servers have connected lately: Runtime Fabric only.

A server that ends before its handshake (``backend gone: exit rc=1``) reads the same when
the host had no process left for it and when it is not signed in or not installed. The
first passes and is worth another try; the second fails every time, and each try is a
process and one more connect on an engine whose other chats wait behind it. So such a
failure counts as passing only for a server that connected before in this gateway and
began to fail less than :data:`RECENT_SECS` ago (:func:`may_recover`).
"""

from __future__ import annotations

import time
import weakref
from typing import Any, Final

from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

#: How long a server that connected before may fail and still be taken for one short of
#: resources. The tries a shortage gets spread over about as long
#: (``mcp_reattempt.SHORTAGE_TRIES``); past it the server itself changed, as an expired
#: sign-in does.
RECENT_SECS: Final = 900.0

#: Server names kept, the ones longest without a connect forgotten first.
MAX_SERVERS: Final = 1024

#: Each server that connected in this gateway: when it began to fail since, or None.
_FAILING_SINCE: "dict[str, float | None]" = {}

#: Per session, the servers its last status frame showed connected. A frame repeats every
#: server, and one that stays up says nothing about whether it would start now.
_UP: "weakref.WeakKeyDictionary[Any, set[str]]" = weakref.WeakKeyDictionary()


def note_status(handle: Any, server: str, status: object) -> None:
    """Record what a status frame of *handle*'s session says about *server*."""
    up = _UP.setdefault(handle, set())
    if status != "connected":
        up.discard(server)
        return
    if server in up:
        return
    up.add(server)
    _FAILING_SINCE.pop(server, None)
    _FAILING_SINCE[server] = None
    while len(_FAILING_SINCE) > MAX_SERVERS:
        del _FAILING_SINCE[next(iter(_FAILING_SINCE))]


def may_recover(server: str) -> bool:
    """Whether *server*, which just failed to start, may have met a shortage that passes.

    Crew's own servers ship with it and need no sign-in, so they always may.
    """
    if server in KIROCREW_BIN_MCP_SERVERS:
        return True
    if server not in _FAILING_SINCE:
        return False
    now = time.monotonic()
    since = _FAILING_SINCE[server]
    if since is None:
        _FAILING_SINCE[server] = since = now
    return now - since < RECENT_SECS
