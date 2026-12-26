"""``POST /api/chat/yolo-off``: end YOLO for every session and leave each chat's mode.

Settings > Security's YOLO card calls this for its Turn off. Picking Normal in a
chat's approval-mode picker also ends YOLO, but it resets that chat (or every
chat) to Normal as well; this route takes away only the process-global grant, the
way the channels' ``/yolo off`` does.

The callers are the ones ``POST /api/chat/mode`` admits for its YOLO pick: the
machine owner and a Shared Crew teammate pass :func:`deny_session_approval_caller`,
an app token is refused as its ``yolo`` is, and every internal-auth caller (an
attested cron included) is refused there.

``SafetyOverride.deactivate`` runs unconditionally: it ends every live form of the
grant (timed, until-shutdown, a grant declared in config or by
``gateway --approval yolo``, until the next start), closes a lapsed grant's renew
window and drops the kept-YOLO record before it returns. One caller-attributed SEL
row records the turn-off, then the mode route's own closing steps run
(:func:`finish_approval_change`). No chat flag, stored chat mode, channel trust,
approve-for-me state or scoped grant changes, and no pending approval is answered.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

_OPERATION = "chat_yolo_off"


async def api_chat_yolo_off(request: web.Request) -> web.Response:
    # Imported here: chat_handlers wires the approval module's names at import.
    from kiro_crew.dashboard.chat_handlers import (
        _deny_app_yolo,
        deny_session_approval_caller,
        finish_approval_change,
        logger,
        safety_override,
        sel,
    )

    denied = await deny_session_approval_caller(request, _OPERATION)
    if denied is not None:
        return denied
    request_app = str(request.get("app") or "")
    if request_app:
        return _deny_app_yolo(request_app, _OPERATION)

    state = request.app["state"]
    await asyncio.to_thread(safety_override().deactivate, "dashboard")
    from kiro_crew.dashboard.mode_scope import cancel_old_yolo_move

    # An old picker YOLO's pending move to Trust is turned off with it.
    await cancel_old_yolo_move(state)
    try:
        sel().log_api_access(
            caller="dashboard:mode",
            operation="mode_change:yolo",
            outcome="disabled",
            resources=",".join(s.key for s in state._slots.values()),
        )
    except Exception:
        logger.warning("SEL audit failed for YOLO turn-off", exc_info=True)
    await finish_approval_change(state, yolo_off=True)
    return web.json_response({"ok": True})
