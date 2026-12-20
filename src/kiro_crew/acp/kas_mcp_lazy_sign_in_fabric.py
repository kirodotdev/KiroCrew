"""A mid-session MCP sign-in on an engine one person's chats share (runtime fabric on).

Loaded only with the ``runtime_fabric`` preview on:
``kas_mcp_lazy_sign_in.deliver_mid_session_consent`` reads the switch first and asks
:func:`turn_holder` only when main's rule (``lone_holder``) found no session. Off,
main's rule alone decides.

The engine's link names no session, and main refuses it unless exactly one session
on the runtime holds the server and nothing unseen might, because two sessions there
may be two people and a link handed to the wrong one would bind one person's
sign-in to another's connection. With the fabric on, chats share one engine by
default, so two chats holding one OAuth-gated remote server is the ordinary case:
after the authorization server forgets its tokens, every re-sign-in is refused, the
chat that needs it is shown no card, and its tool call fails with "more than one
session may hold that MCP server".

On an engine the fabric placed, the two people case is ruled out by the placement,
not by the link: every lease on it was taken under a ``ChatRuntimeKey`` whose
``trust_scope`` names its person (``chat_runtime_sharing_fabric.share_principal_of``),
and a child, a workflow step or a person's background session joins its own chat's
process. So when every live lease on the runtime carries one trust scope that is one
person, every session there, seen or not, is that person's. The engine connects a
remote server once for every session of the process that declares it alike
(``kas_mcp_session_scope`` scopes only stdio servers), so a sign-in finished from any
of them signs that connection in for all of them, all that person's.

Which chat is shown the link: the one holder whose turn is running. The 401 came
from a call, and a turn's call runs while the engine owes that session the prompt's
answer (``session_prompt_unanswered``). When no holder's turn runs (a view's call
between turns) or two do, or a running session might hold the server unseen, the
link is refused with main's reason, as before.

What is not shown to be one person keeps main's refusal: an engine no sharing lease
names (a registration lease names the runtime itself), leases under two scopes, and
the one pool every caller shares while people are not isolated (``POOL_PRINCIPAL``)
when Shared Crew is on, which happens only with
``agent.chat_runtime_sharing_isolate_people`` set false, or cannot be read. With
Shared Crew off only the owner reaches the gateway, so the pool is the owner.

Each function here whose first parameter is ``self`` takes an ``AcpRuntime``.

Instance fields read: ``_mcp_reports``, ``_session_queues``,
``session_prompt_unanswered``.
"""

from __future__ import annotations

import logging
from collections.abc import Hashable
from typing import TYPE_CHECKING

from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

#: Separates a person from the app whose sessions pool apart (``share_principal_of``).
_APP_SPLIT = "#app:"


def turn_holder(self: AcpRuntime, server_name: str, refusal: str) -> tuple[str, str]:
    """The session whose running turn met *server_name*'s 401, or ``""`` and *refusal*.

    *refusal* is main's reason (``lone_holder``); it is returned unchanged whenever
    this cannot name the session, so the engine's error reads as main's.
    """
    clean = sanitize_sink_text(server_name, NAME_CAP)
    if not clean or clean != server_name or len(clean) >= NAME_CAP:
        return "", refusal
    if not one_person(self):
        return "", refusal
    reports = self._mcp_reports()
    running: list[tuple[str, str]] = []
    for session_id in list(self._session_queues):
        if not self.session_prompt_unanswered(session_id):
            continue
        report = reports.get(session_id)
        claim = report.server_claim(clean) if report is not None else "maybe"
        if claim != "no":
            running.append((session_id, claim))
    if len(running) != 1 or running[0][1] != "held":
        return "", refusal
    logger.info(
        "Mid-session MCP sign-in link for %s goes to session %s, the one whose turn "
        "runs on this one-person engine; main's rule refused it: %s",
        clean,
        running[0][0],
        refusal,
    )
    return running[0][0], ""


def one_person(self: AcpRuntime) -> bool:
    """Whether every live lease on this runtime is one person's (see the module docstring)."""
    from kiro_crew import runtime_ownership
    from kiro_crew.acp.chat_runtime_sharing_fabric import POOL_PRINCIPAL, ChatRuntimeKey

    table = runtime_ownership.table()
    read = getattr(table, "lease_keys_on_runtime", None)
    keys: list[Hashable] = read(self) if callable(read) else []
    scopes = {key.trust_scope for key in keys if isinstance(key, ChatRuntimeKey)}
    if not keys or len(scopes) != 1 or not all(isinstance(k, ChatRuntimeKey) for k in keys):
        return False
    person = next(iter(scopes))[0]
    if not person:
        return False
    if person.split(_APP_SPLIT, 1)[0] != POOL_PRINCIPAL:
        return True
    return not _others_may_reach()


def _others_may_reach() -> bool:
    """Whether people other than the owner may reach this gateway (Shared Crew on).

    An unreadable switch answers True: other people may be in.
    """
    try:
        from kiro_crew.shared_crew.preview import preview_enabled

        return bool(preview_enabled())
    except Exception:  # noqa: BLE001 - unknown Shared Crew state may let people in
        logger.debug("Shared Crew switch unreadable for a mid-session sign-in", exc_info=True)
        return True


__all__ = ["one_person", "turn_holder"]
