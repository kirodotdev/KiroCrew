"""The Runtime Fabric's half of :meth:`providers.base.LLMProvider.runtime_abort_target`.

With the switch on, several sessions can share one KAS process, and the abort frame
names the session's stub token as well as the process, so gatewayd cancels only this
session's calls. Read only with the switch on.
"""

from __future__ import annotations

from typing import Any


def abort_token(provider: Any, client: Any) -> str | None:
    """The stub token the abort frame names for *provider*'s *client*, or ``None``.

    The token is read where the provider keeps it: on a shared runtime the client's
    handle (``_client._handle.stub_session_token``), on a per-session client the
    client itself (``_client._stub_session_token``), else a handle the provider
    holds directly. ``None`` means send no frame at all.
    """
    token = (
        getattr(getattr(client, "_handle", None), "stub_session_token", "")
        or getattr(client, "_stub_session_token", "")
        or getattr(getattr(provider, "_handle", None), "stub_session_token", "")
    )
    if not token and getattr(client, "_shared_runtime", False) is True:
        # A frame with no token cancels every call of the pid. On a process
        # several chats share that is the other chats' calls, and a session
        # with no token has none of its own there, so it sends nothing.
        return None
    return token if isinstance(token, str) else ""
