"""Start now for an app's own chat slot: ``ChatSlotSDK.start_now`` (App SDK level 116).

The route ``POST /api/chat/slots/{slot}/start-now`` refuses an app token, so this is an
app's only way in. It runs the route's service path (``admission_start_now.start_now``)
with the caller ``app``, which takes the apps' share of the host-wide cap, records the
attempt as the route does, and answers the route's JSON body. A slot the app may not act
on answers the route's uniform not-found body. Spec: ``docs/system-specs/modules/shared-crew.md``
(Start now).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

logger = logging.getLogger(__name__)

#: The body a slot that is not the app's own live slot answers: ``slot_not_found``'s.
NOT_FOUND_BODY: dict[str, str] = {"error": "not found", "code": "slot_not_found"}


def _app_actor(app: str) -> Any:
    from kiro_crew.shared_crew.contracts import ActorContext, AuthSnapshot, Transport
    from kiro_crew.shared_crew.identity import app_principal

    return ActorContext(
        principal=app_principal(app),
        request_id=uuid.uuid4().hex,
        transport=Transport.INTERNAL,
        auth=AuthSnapshot(app=app),
    )


async def start_now_for_app(app: str, slot: Any | None) -> dict[str, Any]:
    """Start the queued turn on *slot*, app *app*'s own live slot; ``None`` is not found."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.shared_crew import admission_gate
    from kiro_crew.shared_crew import admission_start_now as sn
    from kiro_crew.shared_crew.admission import ReasonCode
    from kiro_crew.shared_crew.admission_entry import slot_work_id

    actor = _app_actor(app)
    if slot is None:
        outcome = sn.StartNowOutcome(
            False, reason=ReasonCode.NOT_QUEUED, detail=dict(sn.SLOT_NOT_FOUND)
        )
        sn.record_attempt(actor=actor, caller=sn.CALLER_APP, outcome=outcome)
        return dict(NOT_FOUND_BODY)
    work_id = slot_work_id(slot)

    def record(outcome: sn.StartNowOutcome) -> None:
        session_key = outcome.work.session_key if outcome.work else effective_session_key(slot)
        sn.record_attempt(
            actor=actor,
            caller=sn.CALLER_APP,
            session_key=session_key,
            target=work_id,
            outcome=outcome,
        )

    try:
        service = await admission_gate.current_service()
    except Exception:  # noqa: BLE001 -- a service that cannot load is a failed attempt
        logger.warning("shared crew: app start now could not load admission", exc_info=True)
        outcome = sn.StartNowOutcome(False, reason=ReasonCode.RUNTIME_ERROR)
    else:
        outcome = await sn.start_now(service, work_id, caller=sn.CALLER_APP, record=record)
    if not outcome.recorded:
        record(outcome)
    return sn.outcome_body(outcome)[0]


__all__ = ["NOT_FOUND_BODY", "start_now_for_app"]
