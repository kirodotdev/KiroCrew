"""``POST /api/v1/crew/schedule-deliveries``: a cloud scheduler delivers one due run.

The host that runs this gateway under ``cron.dispatch = delivery`` (a Kiro Web box)
receives each due occurrence of a schedule from its cloud scheduler, through the
service that holds the box's session. The request names the job, the occurrence's
scheduled time and the delivery's own id; the service's decision
(:func:`~kiro_crew.cron_service.service.delivery.run_delivered`) is the answer.

Only that session may deliver: a signed owner session token, never an app token,
an ``X-Internal-Secret`` caller (an agent on this host), a tailnet peer trusted by
address or a Shared Crew teammate. A delivery starts a run nobody watches, so the
caller must be the one the host's scheduler speaks through.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.sel import sel as _sel

logger = logging.getLogger(__name__)

#: The audit operation of the route.
OPERATION = "cron.schedule_delivery"

#: A request is three short strings; anything larger is not one.
_MAX_BODY_BYTES = 4096
#: The shape of a job id this gateway mints (``uuid4().hex[:8]``), with room to spare.
_JOB_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MAX_DELIVERY_ID_CHARS = 256
#: ``2026-12-22T19:00:00Z``: the longest ISO-8601 instant with a fraction and an offset.
_MAX_OCCURRENCE_CHARS = 40


def _refused(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _audit(request: web.Request, outcome: str, resources: str, error: str = "") -> None:
    try:
        _sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=OPERATION,
            outcome=outcome,
            source="dashboard",
            resources=resources,
            error=error,
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("SEL audit for a schedule delivery failed", exc_info=True)


def _is_box_session(request: web.Request) -> bool:
    """Whether the request carries the machine owner's own signed session.

    ``token_auth`` sets ``auth_token`` to the credential it verified and ``app`` to
    ``""`` only for a dashboard session; an internal-secret caller has no ``app``
    claim set to ``""`` and is marked ``internal_auth``, and a tailnet peer trusted by
    address carries no token.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    return (
        request.get("internal_auth") is not True
        and request.get("auth_tailnet_direct") is not True
        and bool(request.get("auth_token"))
        and is_host_owner_dashboard_request(request)
    )


def parse_occurrence(value: object) -> float | None:
    """The UTC epoch seconds of an ISO-8601 UTC instant, or None when it is not one.

    ``Z`` and ``+00:00`` are both UTC; a time without an offset, or with another
    offset, is refused, since the contract is a UTC scheduled time.
    """
    if not isinstance(value, str) or not value or len(value) > _MAX_OCCURRENCE_CHARS:
        return None
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.tzinfo is None or when.utcoffset() != timezone.utc.utcoffset(None):
        return None
    return when.timestamp()


def _fields(body: dict[str, Any]) -> tuple[str, float, str] | web.Response:
    job_id = body.get("job_id")
    if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
        return _refused(400, "invalid_job_id", "job_id must be a schedule id")
    occurrence = parse_occurrence(body.get("occurrence"))
    if occurrence is None:
        return _refused(
            400,
            "invalid_occurrence",
            "occurrence must be an ISO-8601 UTC time, such as 2026-01-31T09:00:00Z",
        )
    delivery_id = body.get("delivery_id")
    if (
        not isinstance(delivery_id, str)
        or not delivery_id
        or len(delivery_id) > _MAX_DELIVERY_ID_CHARS
    ):
        return _refused(400, "invalid_delivery_id", "delivery_id must be a non-empty string")
    return job_id, occurrence, delivery_id


async def api_cron_schedule_delivery(request: web.Request) -> web.Response:
    """POST /api/v1/crew/schedule-deliveries -- run one delivered occurrence.

    Request ``{"job_id", "occurrence", "delivery_id"}``. Answers ``200`` with
    ``{"result": "ran" | "already_ran" | "running" | "skipped" | "missed", "reason"?}``,
    ``202 {"result": "queued"}`` when the run waits for room, and
    ``503 {"result": "retry"}`` when nothing was recorded and the delivery must come
    again. Under ``cron.dispatch = timer`` every delivery is
    ``200 {"result": "skipped", "reason": "dispatch_timer"}``.
    """
    if not _is_box_session(request):
        _audit(request, "denied", "", "box_session_only")
        return _refused(403, "owner_only", "only the host's own session may deliver a schedule")
    body, error = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if error is not None:
        return error
    assert body is not None
    fields = _fields(body)
    if isinstance(fields, web.Response):
        return fields
    job_id, occurrence, delivery_id = fields
    crons = getattr(request.app["state"], "crons", None)
    if crons is None:
        return _retry("not_ready")
    from kiro_crew.cron_service.service.delivery import OccurrenceRefused

    try:
        decided = await crons.run_delivered(job_id, occurrence, delivery_id)
    except OccurrenceRefused as exc:
        return _refused(400, "invalid_occurrence", str(exc))
    _audit(
        request,
        "granted",
        f"job={job_id} delivery={delivery_id[:64]}",
        f"{decided.result}:{decided.reason}" if decided.reason else decided.result,
    )
    if decided.status == 503:
        return _retry(decided.reason)
    if decided.status == 202:
        return web.json_response(decided.body(), status=202)
    return web.json_response(decided.body())


def _retry(reason: str) -> web.Response:
    """``503 {"result": "retry"}``: nothing was recorded, so the delivery must come again.

    ``code`` is this repository's error-response contract (``test_error_code_contract``);
    the scheduler reads ``result``.
    """
    return web.json_response(
        {"result": "retry", "reason": reason, "code": "schedule_delivery_retry"},
        status=503,
        headers={"Retry-After": "1"},
    )
