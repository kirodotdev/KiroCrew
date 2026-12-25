"""What a chat asks about the MCP sign-ins of an engine it shares (runtime fabric on).

Loaded only with the ``runtime_fabric`` preview on. Takes the chat's provider and reads
the engine behind it (``acp.kas_mcp_lazy_sign_in_fabric``,
``acp.kas_mcp_sign_in_line_fabric``), so application code names no ACP module. A provider
with no shared engine answers empty and takes no hook.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime


def session_of(provider: Any) -> tuple[AcpRuntime, str] | None:
    """The engine and session id behind *provider*, or None when it shares no engine."""
    from kiro_crew.acp.session_provider import AcpSessionProvider

    client = getattr(provider, "_client", provider)
    if not isinstance(client, AcpSessionProvider) or not client.session_id:
        return None
    return client.runtime, client.session_id


def note_turn(
    provider: Any,
    *,
    person: bool,
    on_waiting: Callable[[str, str, str], None],
    on_ended: Callable[[str, bool, str], None],
) -> list[tuple[str, str]]:
    """At a turn's admission: whose turn it is, and who to tell when a sign-in waits or ends.

    *on_waiting* is told ``(server, the session whose sign-in runs, that sign-in's
    server)``, *on_ended* ``(server, whether it signed in, the failure's text)`` of a
    sign-in whose card this chat shows. Returns the open sign-ins this chat's servers wait for:
    ``(server, the session shown the card)``.
    """
    from kiro_crew.acp import kas_mcp_lazy_sign_in_fabric as lazy
    from kiro_crew.acp import kas_mcp_sign_in_line_fabric as line

    found = session_of(provider)
    if found is None:
        return []
    runtime, session_id = found
    lazy.note_turn(runtime, session_id, person=person)
    lazy.set_ended_hook(runtime, session_id, on_ended)
    line.set_waiting_hook(runtime, session_id, on_waiting)
    return lazy.elsewhere(runtime, session_id)


def waits_on_card(provider: Any, server_name: str, holder: Any, *, admitted: bool) -> bool:
    """Whether *provider*'s running turn shares the sign-in whose card *holder*'s chat shows.

    *admitted*: the chat runs a turn, whose prompt the engine may not have been sent yet."""
    from kiro_crew.acp import kas_mcp_lazy_sign_in_fabric as lazy

    mine, theirs = session_of(provider), session_of(holder)
    if mine is None or theirs is None or mine[0] is not theirs[0]:
        return False
    runtime, session_id = mine
    return (admitted or runtime.session_prompt_unanswered(session_id)) and (
        (server_name, theirs[1]) in lazy.elsewhere(runtime, session_id)
    )


def might_wait_on_card(provider: Any, server_name: str, holder: Any) -> bool:
    """Whether the card *holder*'s chat was shown for *server_name* may be for a call of
    *provider*'s that is still open and has no card of its own."""
    from kiro_crew.acp import kas_mcp_lazy_sign_in_fabric as lazy

    mine, theirs = session_of(provider), session_of(holder)
    if mine is None or theirs is None or mine[0] is not theirs[0]:
        return False
    return lazy.might_wait(mine[0], mine[1], theirs[1], server_name)


def is_mid_session(provider: Any, server_name: str) -> bool:
    """Whether the card *provider*'s chat shows for *server_name* came from a call's 401,
    not from a sign-in a person's message asked for."""
    from kiro_crew.acp.kas_mcp_lazy_sign_in import flow_open

    found = session_of(provider)
    return found is not None and flow_open(found[0], found[1], server_name)


def ready_on_engine(provider: Any, server_name: str) -> bool:
    """Whether any session of *provider*'s engine reports *server_name* connected."""
    found = session_of(provider)
    if found is None:
        return False
    return any(
        server_name in ((report.payload() or {}).get("ready") or ())
        for report in list(found[0]._mcp_reports().values())
    )


async def wants_sign_in(server_name: str) -> bool:
    """Whether configured remote *server_name* asks for a sign-in nobody made yet.

    The MCP Servers page's tokenless probe of its row (``session_handle_mcp``'s own use of
    it), and no grant for its url in the vault every KAS engine reads. False for a local
    server, a name with no row, a probe that failed and a grant the vault holds.
    """
    import asyncio

    from kiro_crew.acp.session_handle_mcp import _remote_wants_sign_in
    from kiro_crew.mcp_discovery import list_servers

    rows = await asyncio.to_thread(list_servers)
    url = next((row.url for row in rows if row.name == server_name and row.is_remote), "")
    return bool(url) and await _remote_wants_sign_in(server_name, url, passing=True) is True


def new_chat_error() -> str:
    """The failure text of a sign-in that closed its engine to new chats."""
    from kiro_crew.acp.kas_mcp_lazy_sign_in_fabric import SIGN_IN_IN_NEW_CHAT

    return SIGN_IN_IN_NEW_CHAT
