"""The session a model-list probe leaves behind when its answer comes too late.

Split out of ``kiro_crew.acp.runtime_session_create``, which imports the name back. It is
not an ``AcpRuntime`` member.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime


async def _close_late_probe(runtime: AcpRuntime, answer: asyncio.Future[Any]) -> None:
    """Tear down the session an abandoned entitlement probe's ``session/new`` created.

    No handle, collector or record holds the probe's id, so nothing else closes it.
    The id is checked here, with no await before the teardown, so a session
    registered after the answer landed is never closed.
    """
    if answer.cancelled() or answer.exception() is not None:
        return  # no answer, or the host refused: no session was created
    resp = answer.result()
    session_id = str(resp.get("sessionId") or "") if isinstance(resp, dict) else ""
    if session_id and session_id not in runtime._session_queues:
        await runtime._teardown_late_session(session_id)
