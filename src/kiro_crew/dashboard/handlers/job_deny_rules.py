"""``PUT /api/crons/{job_id}/deny-rules``: the owner allows a deny rule for one cron job.

The answer to the note a refused run raises (``dashboard.cron_deny_allow``). Body:
``{"allow": rule}`` keeps the rule allowed for the job, ``{"remove": rule}`` takes it
off, ``{"once": rule}`` lets the job's next run pass it once and starts that run now.
Owner only: a proven internal-secret caller, an app, a Shared Crew teammate and any
other dashboard user are refused. Each decision is audit-or-deny: its SEL record is written before anything
changes, and a decision whose record cannot be written is refused. A rule is a
built-in rule's id or a refusal key (``cron_deny_allow.waiver_keys``).
"""

from __future__ import annotations

import asyncio
import copy
import hmac
import logging

from aiohttp import web

from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable
from kiro_crew.dashboard import cron_deny_allow
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.cron import (  # the cron family's facade
    _audit_unavailable_response,
    _cron_unreadable_response,
    _invalid_path_id_response,
    _sel,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.shared_crew.admission_gate import actor_budget

logger = logging.getLogger("kiro_crew.dashboard.handlers.cron")

#: The longest rule key accepted: an operator rule's key is its whole pattern.
_MAX_KEY_CHARS = 2048
_ACTIONS = ("allow", "remove", "once")
#: One decision at a time, read to save: two at once would each mint a pin under
#: its own epoch, and the slower save would leave a pin the newer epoch kills.
_DECISION_LOCK = LoopBoundLock()


def _refused(error: str, code: str, status: int) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


async def api_cron_deny_rules(request: web.Request) -> web.Response:
    """PUT /api/crons/{id}/deny-rules -- allow, remove, or allow once and run now."""
    job_id = request.match_info.get("job_id", "")
    if request.get("internal_auth") is True or request.get("app"):
        try:
            _sel().log_api_access(
                caller=str(request.get("user") or "internal"),
                operation="cron.deny_rule_allow",
                outcome="denied",
                source="dashboard",
                resources=job_id,
                error="owner_only",
            )
        except Exception:  # pragma: no cover - audit must never change the outcome
            logger.debug("SEL audit for a machine deny-rule allow failed", exc_info=True)
        return _refused("only the owner can allow a deny rule for a job", "owner_only", 403)
    denied = await require_owner_dashboard_request(request, "cron.deny_rule_allow")
    if denied is not None:
        return denied
    # The machine owner only: a Shared Crew teammate passes the gate above, but an
    # allowed deny rule loosens the owner's own ceiling for the job.
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    if not is_host_owner_dashboard_request(request):
        try:
            _sel().log_api_access(
                caller=str(request.get("user") or "unknown"),
                operation="cron.deny_rule_allow",
                outcome="denied",
                source="dashboard",
                resources=job_id,
                error="host_owner_only",
            )
        except Exception:  # pragma: no cover - audit must never change the outcome
            logger.debug("SEL audit for a teammate deny-rule allow failed", exc_info=True)
        return _refused("only the machine owner can allow a deny rule for a job", "owner_only", 403)
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    try:
        body = await request.json()
    except Exception:
        return _refused("invalid JSON", "invalid_json", 400)
    actions = [a for a in _ACTIONS if a in body] if isinstance(body, dict) else []
    if len(actions) != 1:
        return _refused("send exactly one of allow, remove or once", "invalid_body", 400)
    action = actions[0]
    ref = body[action]
    if not isinstance(ref, str) or not ref.strip() or len(ref) > _MAX_KEY_CHARS:
        return _refused("the rule must be a non-empty string", "invalid_body", 400)
    # A built-in rule is kept by its id; each run waives the id and its pattern.
    key = ref
    # An allow names the version of the job the owner looked at; a Remove needs none.
    work = body.get("work")
    if action != "remove" and not isinstance(work, str):
        return _refused("send the job version you reviewed", "invalid_body", 400)
    if action != "remove" and not await asyncio.to_thread(cron_deny_allow.offerable_key, key):
        return _refused("this rule cannot be allowed for a job", "rule_not_allowable", 403)
    async with _DECISION_LOCK:
        return await _decide(request, job_id, action, key, work if isinstance(work, str) else "")


async def _decide(
    request: web.Request, job_id: str, action: str, key: str, work: str = ""
) -> web.Response:
    """Apply one owner decision on *job_id*'s allowed rules, under ``_DECISION_LOCK``."""
    state: DashboardState = request.app["state"]
    job = await state.crons.get_job_async(job_id)
    try:
        state.crons.raise_if_store_unreadable()
    except CronStoreUnreadable as exc:
        return _cron_unreadable_response(exc)
    if not job:
        return _refused("job not found", "job_not_found", 404)
    # Only a refusal the gateway recorded for this job can be answered.
    if action != "remove" and not cron_deny_allow.refusal_offered(state, job_id, key):
        return _refused("no refusal of this rule is waiting on this job", "no_refusal", 409)
    # The store hands out the live object, which an edit changes in place while
    # this awaits: every grant below is derived from this one checked copy, so an
    # edit after the check gets a pin and an allow-once that do not match it.
    job = copy.deepcopy(job)
    # The job changed since the owner looked (an agent may rewrite it): allowing a
    # rule for what it runs now was never their decision.
    if action != "remove" and not hmac.compare_digest(work, cron_deny_allow.work_digest(job)):
        return _refused(
            "this job changed since you looked; review it and try again", "job_changed", 409
        )
    current = await asyncio.to_thread(cron_deny_allow.verified_allows, job)
    if (
        action == "allow"
        and key not in current
        and len(current) >= cron_deny_allow.MAX_ALLOWED_RULES
    ):
        return _refused("this job already allows the most rules it can", "too_many_rules", 409)
    try:
        await asyncio.to_thread(
            lambda: _sel().log_api_access(
                caller="dashboard",
                operation=f"cron.deny_rule_{action}",
                outcome="invoked",
                source="dashboard",
                resources=f"job_id={job_id} rule={key[:200]}",
                critical=True,
            )
        )
    except Exception:
        logger.warning(
            "SEL unavailable; refusing deny-rule %s for %s", action, job_id, exc_info=True
        )
        return _audit_unavailable_response(f"deny-rule {action}")
    if action == "once":
        # trigger_run is await-free, so no other run of the job starts between the
        # two calls; the allow-once is then the one the triggered run takes.
        # The allow-once lives exactly as long as the run this starts: its task's
        # end, a cancel before dispatch included, drops it.
        # Its task drops only this grant (by token), never one a later click gave.
        granted: list[int] = []

        def _drop() -> None:
            if granted:
                cron_deny_allow.end_run(job_id, token=granted[0])

        if state.crons.claims_held() is True:
            # A restart's committed hold stands: trigger_run refuses for that, not
            # because a run is in flight (the Run button answers the same).
            return _refused(
                "the gateway is restarting; connect again once it is back", "restarting", 409
            )
        # Admitted under the owner who allowed it, as Run now is.
        if not state.crons.trigger_run(job_id, on_done=_drop, initiator=actor_budget(request)):
            return _refused("job is already running", "already_running", 409)
        granted.append(cron_deny_allow.allow_once(job, key))
        cron_deny_allow.settle_refusal(state, job_id, key)
        state.push_refresh("crons")
        return web.json_response({"ok": True, "rules": current})
    rules = [r for r in current if r != key] + ([key] if action == "allow" else [])
    if rules == current and job.deny_rule_allows == current:
        if action == "allow":
            cron_deny_allow.settle_refusal(state, job_id, key)
        return web.json_response({"ok": True, "rules": current})
    try:
        pin, staged = await asyncio.to_thread(
            cron_deny_allow.mint_allows, job, rules, revoke=action == "remove"
        )
        saved = await state.crons.update_job_async(
            job_id, deny_rule_allows=rules, deny_rule_allows_pin=pin
        )
        if saved is None:
            # Removed meanwhile: nothing was saved, so nothing is committed.
            return _refused("job not found", "job_not_found", 404)
        if staged is not None and not await asyncio.to_thread(
            cron_deny_allow.commit_allows, job_id, staged
        ):
            return _refused("the job's allowed rules changed meanwhile; try again", "conflict", 409)
    except CronStoreBusy:
        return _refused("the cron store is busy; try again", "store_busy", 503)
    except CronStoreUnreadable as exc:
        return _cron_unreadable_response(exc)
    except Exception:
        logger.warning("deny-rule %s for %s failed", action, job_id, exc_info=True)
        return _refused("could not save the job's allowed rules", "save_failed", 500)
    if action == "allow":
        cron_deny_allow.settle_refusal(state, job_id, key)
    state.push_refresh("crons")
    return web.json_response({"ok": True, "rules": rules})
