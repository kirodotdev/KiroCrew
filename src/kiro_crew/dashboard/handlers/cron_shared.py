"""The refusals, limits and caller checks several cron routes share.

The answers a route gives when the cron store is busy or unreadable, when a path
id is malformed and when a secret decision's audit record cannot be written; the
redacted secret-grant map a job is shown with; which app a call comes from, and the
refusal of another app's job; and the late-bound SEL accessor.

Served through :mod:`kiro_crew.dashboard.handlers.cron`, which callers and tests import and patch; this module
never imports it.
"""

from __future__ import annotations

import logging

from aiohttp import web

from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable
from kiro_crew.dashboard.handlers._shared import (
    _owner_denial_response,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.validation import MAX_SHORT_STRING

logger = logging.getLogger("kiro_crew.dashboard.handlers.cron")


# 409 Conflict body returned when a cron-store mutator times out waiting for the
# store lock (CronStoreBusy). Contention is transient (a large atomic save on
# network storage, the CLI process, or the off-loop batch worker), so the client
# should retry rather than treat it as a hard failure. See CronService mutators.
_CRON_BUSY_STATUS = 409
_CRON_BUSY_BODY = {"error": "cron store busy, please retry", "retryable": True}


# Returned when the store cannot be WRITTEN because the last read of it failed
# (CronStoreUnreadable). 409 for the same reason as busy above -- the request
# conflicts with the current state of the resource -- but explicitly
# `retryable: False`: an unreadable file does not heal on its own, so a client
# that retries on busy must NOT retry on this. The exception already carries the
# one action that resolves it (move the file aside), so its message is surfaced
# verbatim rather than restated.
#
# The status and the code are written as LITERALS at the json_response call
# rather than hoisted into module constants, because `test_error_code_contract`
# buckets a computed `status=` as `dynamic_status` and caps that bucket
# deliberately -- a named constant is indistinguishable, to a static scan, from
# computing the status to evade the gate. Literals make this response decidable:
# it scores `compliant` instead of consuming cap.


def _audit_unavailable_response(decision: str) -> web.Response:
    """503 for a grant decision refused because its audit record could not be
    written. Every secret decision — approve, deny, revoke — is audit-or-deny:
    the SEL intent record is written synchronously (``critical=True``) BEFORE
    the store mutates, and an unwritable store refuses the decision with
    nothing changed. Privilege-reducing decisions take the same gate on
    purpose: a revocation nobody can later account for is exactly the kind of
    event the audit log exists to record, and the operator keeps unaudited
    kill switches (pausing the job, deleting the vault entry) for an outage.
    """
    return web.json_response(
        {
            "error": f"audit log unavailable — the {decision} was NOT applied; "
            "fix the audit store and decide again",
            "code": "audit_unavailable",
        },
        status=503,
    )


def _redacted_grant_map(m: dict[str, str]) -> dict[str, str] | None:
    """Owner-view copy of a grant mapping with every key AND value scanned.

    The cron store is agent-writable and ``_job_from_record`` loads these
    dicts verbatim (the write-path grant grammar only covers
    product-mediated writes), so — like every sibling serialized field —
    nothing agent-authored reaches the dashboard without the
    credential/exfiltration redaction. The same verbatim load means the
    value may not even BE a dict (an agent can write a list or a string
    into the store field): anything non-dict serializes as None instead of
    crashing the owner's Schedule poll with a 500.
    """
    if not isinstance(m, dict) or not m:
        return None
    return {
        redact_credentials(redact_exfiltration_urls(str(k))[0])[0]: redact_credentials(
            redact_exfiltration_urls(str(v))[0]
        )[0]
        for k, v in m.items()
    }


def _cron_unreadable_response(exc: CronStoreUnreadable) -> web.Response:
    """Translate a refused write into a structured 409: retryable only for a held store."""
    if isinstance(exc, CronStoreBusy):  # CronStoreHeld is both, and it ends by itself
        return web.json_response(
            {"error": str(exc), "code": "cron_store_busy", "retryable": True},
            status=409,
        )
    return web.json_response(
        {"error": str(exc), "code": "cron_store_unreadable", "retryable": False},
        status=409,
    )


def _invalid_path_id_response(value: str, name: str) -> web.Response | None:
    """Guard a URL path id (job_id/run_id/folder_id) for non-empty, bounded length.

    Returns a 400 ``invalid_<name>`` response when ``value`` is empty or longer
    than ``MAX_SHORT_STRING``, else ``None``. This is the single validator the
    cron routes apply to every path-param id — the job/run routes and both
    cron-folder routes — so a malformed id is rejected before any lock
    acquisition, thread dispatch, or state lookup. These ids are server-minted,
    so an over-long value only arrives from a malformed/hostile client.
    """
    if not value or len(value) > MAX_SHORT_STRING:
        return web.json_response(
            {"error": f"invalid {name} format", "code": f"invalid_{name}"}, status=400
        )
    return None


def _sel():
    """Late-binding _sel() for test monkeypatch compatibility."""
    import kiro_crew.dashboard.handlers as _pkg  # noqa: F811

    return _pkg.sel()


def _app_caller(request: web.Request) -> str:
    """The calling app's name, or ``""`` when the caller is not an app.

    The token middleware publishes the claim as a ``str``; ``None`` (absent)
    is the internal-secret transport. Anything else is not an app caller,
    matching the ``== ""`` test the owner gate applies.
    """
    app = request.get("app")
    return app if isinstance(app, str) else ""


def _audit_app_cron(app: str, operation: str, outcome: str, resources: str) -> None:
    """Write the app-attributed SEL row for one app cron decision.

    A bare enqueue: SEL is warmed at gateway startup
    (sel.warm_sel_singleton); guarded because a FAILED warm leaves
    construction to retry here.
    """
    try:
        _sel().log_api_access(
            caller=f"app:{app}",
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources,
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("SEL audit for app cron %s failed", operation, exc_info=True)


# The gate operations whose requests the cron MCP server sends with the calling
# session named (trigger and the per-job history read). Only these admit a job by
# its session_key; every other operation needs the app's created_by stamp.
_OWN_SESSION_OPERATIONS = frozenset({"crons.run", "crons.history"})


async def _refuse_foreign_app_job(
    request: web.Request, state: DashboardState, job_ids: list[str], operation: str
) -> web.Response | None:
    """Refuse an APP caller acting on any cron job it does not own.

    ``app == ""`` callers are ruled on by ``require_owner_dashboard_request``
    already, and an internal-secret caller whose session no app owns carries no
    app claim; both skip this. An app token may reach these routes
    (``docs/app-kit/api-reference.md`` lists them), but only for its OWN jobs:
    the ones whose host-written ``created_by`` is its ``app:<name>`` stamp. A job
    without that stamp -- the person's, another app's, or one that does not
    exist -- is refused with the owner gate's own 403 (``_owner_denial_response``),
    so a missing id reads the same as a foreign one.

    An internal-secret caller from an app-owned session is the one other shape,
    and it also owns the jobs its own session created: the cron MCP server's
    ``cron_add`` stores the calling session as the job's ``session_key`` and
    stamps no ``created_by``, and it names that same session on the trigger and
    history requests. On those two operations only (``_OWN_SESSION_OPERATIONS``)
    such a job is admitted when its ``session_key`` is the key the request names.
    Declaring that key is what derived the app claim in the first place, so this
    admits nothing the key did not already reach. The key is the raw header: on
    TCP loopback it is refused as unattested only when
    ``dashboard.unattested_session_keys`` is ``enforce`` (default ``log``).

    When the store cannot confirm the current owner, the call gets a 409 and an
    ``error`` SEL row, not an admit: the retryable busy answer for
    ``CronStoreBusy``, the non-retryable unreadable answer for
    ``CronStoreUnreadable``.

    Both outcomes are SEL-audited under ``app:<name>``, the caller that actually
    decided the outcome. ``require_owner_dashboard_request`` is not reused for
    the denial: it records ``request["user"]``, which for an app token is the
    person the token was minted for, not the app acting.

    Every id is checked before the caller acts on any, so a batch that names one
    foreign job changes nothing. The stamp lookup is cache-only: ``created_by``
    never changes after creation, and a stale miss can only refuse, never allow.
    The own-session check always reads the current store, because another
    process can create or transfer a job before the cache sees it.
    A job released from an app's job keeps that app only in
    ``released_app_origin``, which the stamp check does not read.
    """
    app = _app_caller(request)
    if not app:
        return None
    # Function-local for the reason ``api_crons`` gives: importing
    # ``kiro_crew.apps.cron_sdk`` runs ``kiro_crew.apps.__init__`` and its cycle.
    from kiro_crew.apps.cron_sdk import app_owner_name

    own_session = (
        request.headers.get("X-Session-Key", "").strip()
        if request.get("internal_auth") is True and operation in _OWN_SESSION_OPERATIONS
        else ""
    )

    async def _owned(job_id: str) -> bool:
        job = state.crons.get_job(job_id)
        if app_owner_name(getattr(job, "created_by", None)) == app:
            return True
        if not own_session:
            return False
        # CronStoreBusy and CronStoreUnreadable propagate: the store could not
        # confirm the current owner, and a cache another process's adopt may have
        # made stale is not trusted.
        job = await state.crons.get_job_async(job_id, strict=True)
        return getattr(job, "session_key", None) == own_session

    refused = None
    for job_id in job_ids:
        try:
            owned = await _owned(job_id)
        except CronStoreBusy:
            _audit_app_cron(app, operation, "error", job_id)
            return web.json_response(
                {
                    "error": _CRON_BUSY_BODY["error"],
                    "retryable": True,
                    "code": "cron_store_busy",
                },
                status=409,
            )
        except CronStoreUnreadable as exc:
            _audit_app_cron(app, operation, "error", job_id)
            return _cron_unreadable_response(exc)
        if not owned:
            refused = job_id
            break
    # One SEL row per decision, allow and deny alike.
    _audit_app_cron(
        app,
        operation,
        "allowed" if refused is None else "denied",
        ",".join(job_ids) if refused is None else refused,
    )
    if refused is not None:
        return _owner_denial_response(request)
    return None


#: What a teammate, or an agent on a teammate's words, is told. Also the tools' answer.
ROUTINE_OWNER_ONLY = "only the owner can start this routine, resume it or set it on Trust"


async def _refuse_teammate_routine(request: web.Request, job_id: str) -> web.Response | None:
    """The refusal of a start of *job_id*, now or at its times, or of Trust on it, when the job
    works in the owner's apps and a Shared Crew teammate asks: in their own request, or with
    words the calling agent's turn runs. ``None`` to go on; any other job is open to them."""
    from kiro_crew.dashboard import deny_override
    from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate
    from kiro_crew.shared_crew.teammate_rules import ROUTINES_START

    state: DashboardState = request.app["state"]
    teammate = is_shared_crew_teammate(request)
    if not teammate and not deny_override.asking_senders(request, state):
        return None
    try:
        job = await state.crons.get_job_async(job_id, strict=True)
    except CronStoreBusy:
        return web.json_response(
            {"error": _CRON_BUSY_BODY["error"], "retryable": True, "code": "cron_store_busy"},
            status=409,
        )
    except CronStoreUnreadable as exc:
        return _cron_unreadable_response(exc)
    if getattr(job, "works_in_apps", False) is not True:
        return None
    if teammate:
        denied = await require_owner_dashboard_request(request, ROUTINES_START, host_only=True)
        if denied is not None:
            return denied
    _sel().log_api_access(
        caller=str(request.get("user") or "agent"),
        operation=ROUTINES_START,
        outcome="denied",
        source="dashboard",
        resources=f"job_id={job_id}",
        error="owner_only",
    )
    return web.json_response({"error": ROUTINE_OWNER_ONLY, "code": "owner_only"}, status=403)
