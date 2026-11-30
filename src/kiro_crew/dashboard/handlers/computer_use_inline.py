"""The calling session's facts an inline ``computer_get_state`` image is decided on.

``POST /api/computer-use/invoke`` (``computer_use.api_computer_use_invoke``) awaits
:func:`inline_facts` for a call that asks for ``inline: true`` and passes the result
to the dispatcher, which decides the image (``computer_use.inline_image``). Nothing
here is taken from the invoke body alone: the body's ``agent`` and ``app`` are an
audit identity the shim always sends empty, and its ``session_key`` is trusted only
when the transport attests the same key.

* **The session.** The declared ``X-Session-Key`` must equal the body's
  ``session_key``, and the shared helper
  ``member_memory_auth.session_key_is_attested`` must hold for it. That helper
  accepts ``request["peer_verified"]``, which ``token_auth_middleware`` sets only
  after it checked the declared key against the calling process
  (``token_auth_callers._verify_unix_peer``), or an ``X-Session-Token`` that
  ``session_token_sig.verify_session_token`` maps back to that key, which the shim
  sends with a declared key whenever it holds one (``mcp_computer._invoke``). The
  token branch reads a file, so the helper runs off the event loop, as
  ``handlers/ask_question.py`` runs it. A request with neither proof, a header unlike
  the body, and the shim's ``unresolved:`` placeholder (sent with no header) get no
  facts and so no image.
* **The platform.** Whether the gateway runs on macOS (``platform_compat.IS_MACOS``).
* **The harness and its image support.** The live runtime the session manager holds
  for that key (``kiro_readiness.provider_runtime``, the read the Kiro readiness
  checks make): its ``acp_backend`` and ``supports_image_prompt``. Never the
  configured ``agent.acp_backend``, the shim or the agent spec, so a per-member or
  per-spawn harness is judged as the harness it runs on.
* **The agent and app.** The identity the PreToolUse gate is given for this
  session's calls. A dashboard chat passes its slot's ``slot.agent`` and
  ``slot._app``, each ``or ""`` (``chat_turn/tool_approval.py``), and the slot is the
  gateway's one record of it, found by the slot's effective session key as
  ``SlotRegistry.find_slot_by_session`` finds it. Running slots on the key that name
  different identities, like no running slot at all, give no identity.
  Every other surface (a cron job, a channel, a workflow, the task runner, a
  subagent) gives its identity to the gate only as call arguments. Such a session
  either has no chat slot or is shown in a tab linked to it (``linked_session_key``,
  so ``cron-<id>`` shows ``cron:<id>``), and a linked tab's ``agent`` is not what
  that surface hands the gate (a cron job's gate gets the Bot's alias, its tab the
  persisted member id). So a key that no slot holds, or that a linked slot holds,
  has no identity here. A channel turn can also run on an unlinked chat's own key
  (a Slack thread that belongs to a chat whose tab is closed), and the tab can be
  reopened while it runs. So an unlinked slot is read only while its own chat turn
  holds the live session: ``_active_turn_session_key`` is the key, and
  ``_acp_client``, which ``_run_chat`` publishes once its claim on the session is
  granted and clears before it releases it, is the ``client`` of the provider the
  session map holds for the key now. That last check covers a reset that pops the
  session while the turn runs (a hard Stop, a bulk model switch) and wakes another
  surface's waiting turn onto a successor before the turn clears its fields. Never
  the session manager's agent, ``effective_request_app`` or the body.

Each read fails closed: an attestation that raises reads as unattested, an
unreadable runtime as none, and an unreadable or missing identity as ``None``,
which the governance check refuses.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.computer_use.inline_image import InlineFacts
from kiro_crew.dashboard.kiro_readiness import provider_runtime
from kiro_crew.member_memory_auth import session_key_is_attested

logger = logging.getLogger(__name__)


async def inline_facts(request: web.Request, session_key: str) -> "InlineFacts | None":
    """The facts about *session_key*'s session, or ``None`` when it is not attested."""
    declared = request.headers.get("X-Session-Key", "")
    if not session_key or not declared or declared != session_key:
        return None
    if not await _attested(request, session_key):
        return None
    state = request.app.get("state")
    sessions = getattr(state, "sessions", None)
    runtime = _live_runtime(sessions, session_key)
    backend = getattr(runtime, "acp_backend", None) if runtime is not None else None
    supports = getattr(runtime, "supports_image_prompt", False) if runtime is not None else False
    agent, app = _gate_identity(state, session_key, _live_client(sessions, session_key))
    return InlineFacts(
        session_key=session_key,
        macos_host=_host_is_macos(),
        acp_backend=backend if isinstance(backend, str) else None,
        supports_image_prompt=supports is True,
        agent=agent,
        app=app,
    )


def _host_is_macos() -> bool:
    """Whether the gateway runs on macOS, the one platform the inline image was measured on."""
    return platform_compat.IS_MACOS is True


async def _attested(request: web.Request, session_key: str) -> bool:
    """Whether the transport attests *session_key*, off the loop; False on any error."""
    try:
        return await asyncio.to_thread(session_key_is_attested, request, session_key) is True
    except Exception:
        logger.debug("computer-use inline facts: attestation unreadable", exc_info=True)
        return False


def _live_runtime(sessions: Any, session_key: str) -> Any:
    """The ACP runtime the live session on *session_key* runs on, or ``None``.

    Any failure reading the session map reads as no runtime.
    """
    if sessions is None:
        return None
    try:
        return provider_runtime(sessions.get_provider(session_key))
    except Exception:
        logger.debug("computer-use inline facts: live runtime unreadable", exc_info=True)
        return None


def _live_client(sessions: Any, session_key: str) -> Any:
    """The client of the provider the session map holds for *session_key* now, or ``None``.

    That provider is the one the claiming turn got back, and ``_run_chat`` publishes
    its ``client`` on the slot. Any failure reading the session map reads as none.
    """
    if sessions is None:
        return None
    try:
        return getattr(sessions.get_provider(session_key), "client", None)
    except Exception:
        logger.debug("computer-use inline facts: live client unreadable", exc_info=True)
        return None


def _gate_identity(
    state: object, session_key: str, live_client: object
) -> "tuple[str | None, str | None]":
    """The ``(agent, app)`` the PreToolUse gate is given for *session_key*, or ``(None, None)``.

    Read off the dashboard chat slots whose effective session key is *session_key*,
    as the chat turn passes them to the gate. ``(None, None)`` when no slot holds
    the key, when a slot on it is linked to another surface's session (a cron tab,
    a channel thread, a workflow or task-runner tab: that surface calls the gate
    with its own identity, which no slot records), when no slot on it is running
    its own chat turn on the session whose client is *live_client*, when the running
    slots on it name different identities, or when the slots cannot be read.
    """
    try:
        from kiro_crew.dashboard.chat_utils import effective_session_key

        slots = [
            slot
            for slot in (getattr(state, "_slots", None) or {}).values()
            if effective_session_key(slot) == session_key
        ]
        if any(getattr(slot, "linked_session_key", "") for slot in slots):
            return None, None
        found = {
            _slot_identity(slot) for slot in slots if _holds_session(slot, session_key, live_client)
        }
    except Exception:
        logger.debug("computer-use inline facts: chat slots unreadable", exc_info=True)
        return None, None
    if len(found) != 1:
        return None, None
    return next(iter(found))


def _holds_session(slot: object, session_key: str, live_client: object) -> bool:
    """Whether *slot*'s own chat turn holds *session_key*'s live session right now.

    ``_run_chat`` sets ``_active_turn_session_key`` before its admission waits, and
    publishes ``_acp_client`` (the ``client`` of the provider its claim returned) only
    once that claim is granted. A reset that pops the session while the turn still
    runs hands the key to a successor provider before the turn clears its fields, so
    the published client must also be the one the session map holds now.
    """
    published = getattr(slot, "_acp_client", None)
    return (
        getattr(slot, "_active_turn_session_key", "") == session_key
        and published is not None
        and published is live_client
    )


def _slot_identity(slot: object) -> "tuple[str | None, str | None]":
    """*slot*'s agent and app as the chat turn passes them to the gate (``or ""``).

    A value that is set but not a string is not one the gate could have been given
    as such, so it reads as ``None``.
    """
    return _gate_arg(getattr(slot, "agent", None)), _gate_arg(getattr(slot, "_app", None))


def _gate_arg(value: object) -> "str | None":
    if not value:
        return ""
    return value if isinstance(value, str) else None


__all__ = ["inline_facts"]
