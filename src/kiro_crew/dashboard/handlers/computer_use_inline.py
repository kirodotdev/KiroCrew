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
* **The harness and its image support.** The live runtime the session manager holds
  for that key (``kiro_readiness.provider_runtime``, the read the Kiro readiness
  checks make): its ``acp_backend`` and ``supports_image_prompt``. Never the
  configured ``agent.acp_backend``, the shim or the agent spec, so a per-member or
  per-spawn harness is judged as the harness it runs on.
* **The agent and app.** The session manager's agent for that key and the app
  ``effective_request_app`` derives for the caller.

Each read fails closed: an attestation that raises reads as unattested, an
unreadable runtime as none, and an unreadable agent or app as ``None``, which the
governance check refuses.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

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
    return InlineFacts(
        session_key=session_key,
        acp_backend=backend if isinstance(backend, str) else None,
        supports_image_prompt=supports is True,
        agent=_session_agent(sessions, session_key),
        app=_caller_app(state, request),
    )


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


def _session_agent(sessions: Any, session_key: str) -> "str | None":
    """The agent the session manager records for *session_key*, or ``None``."""
    if sessions is None:
        return None
    try:
        agent = sessions.get_agent(session_key)
    except Exception:
        logger.debug("computer-use inline facts: session agent unreadable", exc_info=True)
        return None
    return agent if isinstance(agent, str) else None


def _caller_app(state: object, request: web.Request) -> "str | None":
    """The app the calling session is confined to, ``""`` for none, ``None`` if unreadable."""
    try:
        from kiro_crew.dashboard.token_auth_callers import effective_request_app

        app = effective_request_app(state, request)
    except Exception:
        logger.debug("computer-use inline facts: caller app unreadable", exc_info=True)
        return None
    return app if isinstance(app, str) else None


__all__ = ["inline_facts"]
