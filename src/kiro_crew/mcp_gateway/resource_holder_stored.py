"""A live session's remote (``url``) MCP entry, read from the spec it runs with.

Split out of :mod:`kiro_crew.mcp_gateway.resource_holder_http`, which re-exports
every name here; import them from there.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Optional

from kiro_crew.mcp_gateway.resource_holder_entry import RemoteEntry, classify_entry


def _session_binding(provider: Any) -> tuple[str, str, str]:
    """(agent, work directory, backend) a live session runs with.

    A dashboard session's provider wraps the process that serves it: an
    ``AcpClient`` before start, an ``AcpSessionProvider`` once the runtime is up,
    whose agent and ``cwd`` are this session's own even on a shared runtime.
    """
    inner = getattr(provider, "client", provider)
    runtime = getattr(inner, "_runtime", None)
    agent = next(
        (
            name
            for name in (
                getattr(inner, "_session_agent", ""),
                getattr(inner, "_agent", ""),
                getattr(runtime, "_agent", ""),
            )
            if isinstance(name, str) and name
        ),
        "",
    )
    cwd = getattr(inner, "cwd", "")
    work_dir = cwd if isinstance(cwd, str) and cwd else str(getattr(inner, "_work_dir", "") or "")
    backend = getattr(inner, "backend", "")
    return agent, work_dir, backend if isinstance(backend, str) else ""


def stored_entry(
    agent: str, server: str, work_dir: str, session_key: str = "", backend: str = ""
) -> Optional[RemoteEntry]:
    """*server*'s url entry for a session running as *agent* in *work_dir*. Blocking.

    The effective element, as the session's engine (*backend*) is given it:
    project trust, the ``tools`` allowlist and switch-offs applied. ``None`` when
    there is none.
    """
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.agent_sdk.agent_specs import session_mcp_server_is_disabled
    from kiro_crew.agent_sdk.remote_mcp_grant import TOOLS_SWITCHED_OFF, session_remote_element

    try:
        element = session_remote_element(
            agent, server, work_dir=work_dir or None, session_key=session_key, backend=backend
        )
        entry = classify_entry(element)
        if entry is None:
            return None
        if session_mcp_server_is_disabled(
            server, agent, work_dir=work_dir or None, session_key=session_key
        ):
            return None
        # Decided from the very spec the element was read from (RFC mcp-events s7).
        tools_denied = bool(isinstance(element, dict) and element.get(TOOLS_SWITCHED_OFF))
    except DerivedSpecStale:
        # A spec that fails verification grants no authority to connect remotely:
        # a first subscribe goes on to the daemon's attachment check, a live
        # remote holder answers server_not_attached.
        return None
    # The classified entry with the session's own facts added: nothing it holds is dropped.
    return replace(
        entry, agent=agent, work_dir=work_dir, tools_denied=tools_denied, backend=backend
    )


def remote_names_for_provider(provider: Any, session_key: str = "") -> frozenset[str]:
    """The names of a live session's remote (``url``) servers, as its engine is given
    them. Blocking. Each is a candidate only: :func:`entry_for_provider` decides."""
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.agent_sdk.remote_mcp_grant import session_remote_names

    agent, work_dir, backend = _session_binding(provider)
    if not agent:
        return frozenset()
    try:
        return session_remote_names(
            agent, work_dir=work_dir or None, session_key=session_key, backend=backend
        )
    except DerivedSpecStale:
        return frozenset()  # as stored_entry: a spec that fails verification names none


def entry_for_provider(provider: Any, server: str, session_key: str = "") -> Optional[RemoteEntry]:
    """*server*'s url entry for a live session, as its engine is given it. Blocking.

    ``None`` when the session runs no such entry: no agent, a stdio server, or a
    server switched off for the session. The caller then treats *server* as a
    gateway-fronted one. The holder presents an edition provider's bearer, never
    the engine's; the engine only picks the spec its array is built from.
    """
    agent, work_dir, backend = _session_binding(provider)
    if not agent:
        return None
    return stored_entry(agent, server, work_dir, session_key, backend)
