"""The browser routes' refusal of a body ``session_key`` the request's header does not name.

Kept beside ``browser_ops`` (whose audit row it writes) so that module stays under
the file-line cap; the rule itself is :func:`session_key_match.session_key_mismatch`.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from kiro_crew.dashboard.session_key_match import session_key_mismatch


async def session_key_refusal(request: web.Request, session_key: str) -> web.Response | None:
    """403 when the body's *session_key* is not the request's ``X-Session-Key``.

    The ``browser`` tool sends the same key in both, or ``anonymous:<pid>`` and no
    header from a run with no dashboard session (``mcp_tools/browser.py``).
    """
    declared = request.headers.get("X-Session-Key", "")
    mismatch = session_key_mismatch(declared, session_key, unresolved_prefix="anonymous:")
    if not mismatch:
        return None
    # Local: ``browser_ops`` imports this module.
    from kiro_crew.dashboard.handlers.browser_ops import _audit
    from kiro_crew.sel import sel_is_warm

    # A warm log only enqueues; a cold one starts on a worker, off the event loop.
    if sel_is_warm():
        _audit(request, "denied", mismatch)
    else:
        await asyncio.to_thread(_audit, request, "denied", mismatch)
    return web.json_response({"error": mismatch, "code": "session_key_mismatch"}, status=403)
