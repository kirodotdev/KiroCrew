"""Which remote MCP servers keep no session of their own (runtime fabric on).

A streamable HTTP server that keeps state per connection names it: its ``initialize``
answer carries an ``Mcp-Session-Id``, and every later request sends that id back. Two
chats on one id see each other's state (a login, a cart), so on a shared KAS engine
each chat declares such a server its own (``acp.kas_mcp_session_scope``). A server whose
answer carries no id has nothing in a request to tell two chats apart, on one engine or
on two, so chats may share one connection to it.

The evidence is Crew's own probe of the server (``mcp_discovery_remote``), which makes
that handshake. Kept in this process only: after a restart, and for a server no probe
has reached (one that waits for a sign-in answers 401 before any handshake), the answer
is "may keep a session", which costs one connection per chat and never mixes two.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict

#: Digests of the urls whose latest handshake issued no session id, oldest first. A
#: digest, since a url may carry a credential in its query.
_SESSIONLESS: "OrderedDict[str, None]" = OrderedDict()
_SESSIONLESS_MAX = 1024
_LOCK = threading.Lock()


def _digest(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8", "replace")).hexdigest()


def note_handshake(url: str, session_id: str) -> None:
    """Record that *url* answered ``initialize`` with *session_id* (``""``: none)."""
    key = _digest(url)
    with _LOCK:
        _SESSIONLESS.pop(key, None)
        if session_id:
            return
        _SESSIONLESS[key] = None
        while len(_SESSIONLESS) > _SESSIONLESS_MAX:
            _SESSIONLESS.popitem(last=False)


def keeps_no_session(url: str) -> bool:
    """Whether *url*'s latest handshake issued no session id. False when none was seen."""
    with _LOCK:
        return _digest(url) in _SESSIONLESS


__all__ = ["keeps_no_session", "note_handshake"]
