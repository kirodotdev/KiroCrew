"""The request keys a change card's admitted step carries to the route it runs.

:func:`_arm_card_undo_cron_guard` sets them on each owner-authed card step
:mod:`kiro_crew.dashboard.handlers.change_cards` admits; that module serves it and
:data:`_CRON_FINGERPRINT_MISSING` under its own path. The ``REQ_CARD_*`` keys stay
defined there, where the routes that read them import them, so this module imports
them at call time.
"""

from __future__ import annotations

import urllib.parse
from typing import Any

from aiohttp import web

from kiro_crew import change_card_catalog as catalog
from kiro_crew import change_card_undo_plans
from kiro_crew.dashboard.handlers import change_cards_goal_guard

#: A fingerprint value no live cron job can ever produce (``cron_job_revision``
#: returns a 16-char hex digest). Armed when an Undo issues a cron DELETE for
#: which the card recorded NO schedule fingerprint, so the compare-and-delete
#: fails closed — a missing fingerprint refuses the delete rather than removing a
#: schedule unconditionally.
_CRON_FINGERPRINT_MISSING = "__card_undo_missing_fingerprint__"


def _arm_card_undo_cron_guard(
    request: web.Request, rec: dict[str, Any], op: str, plan_step: dict[str, Any]
) -> None:
    """Arm an Undo's name-addressed writes with the identity the card recorded.

    Each route re-checks it under the lock it writes under and answers 409
    ``changed_since_apply`` when it differs:

    * a cron DELETE in a ``schedule.create`` or ``crewmate.create`` Undo, against
      ``after["revision"]`` / ``after["schedule"]``; with no recorded fingerprint
      it fails closed on an impossible sentinel;
    * a crewmate DELETE in a ``crewmate.create`` Undo, against the ``member_id``
      the create returned;
    * a crewmate PUT in a ``crewmate.update`` Undo, against
      ``after["member_id"]``;
    * the rules clear in a ``crewmate.import`` Undo, against ``after["rules"]``;
    * a cron PATCH in a ``schedule.update`` Undo, against ``after["revision"]``;
    * the DELETE in a ``denied_command`` add, ``trust.app``, ``workflow.save`` or
      ``hook.create`` Undo, against ``after["fingerprint"]``
      (:mod:`~kiro_crew.dashboard.handlers.undo_identity_guard`).

    With no recorded fingerprint each fails closed on a value nothing matches.

    A ``folder.steering`` Apply or Undo carries the list it replaces: the
    folder's list before the card for Apply, the list the card wrote for Undo.

    A ``crewmate.goal`` or ``crewmate.key_results`` Apply or Undo has the raw record
    compared again (:mod:`change_cards_goal_guard`).

    Only the owner-authed card step carries these keys; no public HTTP
    parameter is added.
    """
    # circular import: change_cards imports this module while it loads.
    from kiro_crew.dashboard.handlers.change_cards import (
        REQ_CARD_FOLDER_STEERING_EXPECT,
        REQ_CARD_KEY_RESULTS_APPLY,
        REQ_CARD_RAW_RESTORE,
        REQ_CARD_UNDO_CRON_EXPECT,
        REQ_CARD_UNDO_RULES_EXPECT,
    )

    kind = rec["kind"]
    change_cards_goal_guard.arm(request, rec, op)
    if kind == catalog.KIND_MEMORY_SEND and op == catalog.OP_UNDO:
        from kiro_crew.dashboard.handlers.memory_copy_jobs import REQ_CARD_MEMORY_SEND_UNDO

        request[REQ_CARD_MEMORY_SEND_UNDO] = True
    if kind == catalog.KIND_MEMORY_SEND and op != catalog.OP_UNDO:
        from kiro_crew.dashboard.handlers.memory_copy_jobs import REQ_CARD_MEMORY_SEND

        # Only an admitted Send step records who sent the set, for the one notice
        # the receiving bot gets when the copy ends.
        params = rec.get("params") or {}
        request[REQ_CARD_MEMORY_SEND] = {
            "card_id": rec["id"],
            "to": str(params.get("to") or ""),
            "sender": str(params.get("sender") or ""),
        }
    if kind == catalog.KIND_CREWMATE_IMPORT and str(plan_step.get("path", "")).endswith(
        "/import-files"
    ):
        from kiro_crew.dashboard.handlers.crewmate_import_files import REQ_CARD_IMPORT_FILES

        # Only an admitted import card step may write (or take back) carried files.
        request[REQ_CARD_IMPORT_FILES] = rec["id"]
    if kind == catalog.KIND_CREWMATE_IMPORT and str(plan_step.get("path", "")).endswith(
        "/dashboard/template"
    ):
        from kiro_crew.dashboard.handlers.member_import_dashboard import (
            REQ_CARD_IMPORT_DASHBOARD,
        )

        # Only an admitted import card step may set the new Bot's dashboard.
        request[REQ_CARD_IMPORT_DASHBOARD] = True
    if _arm_app_or_skill_step(request, rec, op, plan_step):
        return
    if kind == catalog.KIND_FOLDER_STEERING:
        replaced = (rec.get("params") if op == catalog.OP_UNDO else rec.get("before")) or {}
        request[REQ_CARD_FOLDER_STEERING_EXPECT] = catalog.string_items(
            replaced.get("steering_dirs")
        )
        return
    if op != catalog.OP_UNDO:
        if kind == catalog.KIND_HOOK_CREATE:
            # Only this card's admitted apply may create a hook as the card's.
            from kiro_crew.dashboard.handlers.request_hook import REQ_CARD_HOOK_CREATE

            request[REQ_CARD_HOOK_CREATE] = True
        if kind == catalog.KIND_CREWMATE_KEY_RESULTS:
            # The user just confirmed the crewmate's milestones: the route
            # tells the crewmate so (:func:`goal_setup.schedule_milestones_nudge`).
            request[REQ_CARD_KEY_RESULTS_APPLY] = True
        elif kind == catalog.KIND_CREWMATE_DASHBOARD_PAGE:
            # The person said yes on the page offer: only this step may start the
            # crewmate's write-and-apply wake (``member_page_offer``).
            from kiro_crew.dashboard.handlers.member_page_offer import (
                REQ_CARD_PAGE_OFFER_APPLY,
                REQ_CARD_PAGE_OFFER_PAGE,
            )

            request[REQ_CARD_PAGE_OFFER_APPLY] = True
            # The page the person said yes over, as the card last previewed it: a
            # refreshed card names the template in force at the refresh.
            before = rec.get("before")
            page = before.get("page") if isinstance(before, dict) else None
            request[REQ_CARD_PAGE_OFFER_PAGE] = page if isinstance(page, dict) else None
        return
    if kind in (catalog.KIND_CREWMATE_GOAL, catalog.KIND_CREWMATE_KEY_RESULTS):
        before = rec.get("before")
        request[REQ_CARD_RAW_RESTORE] = before if isinstance(before, dict) else {}
        return
    path = str(plan_step.get("path", ""))
    after = rec.get("after") or {}
    method = str(plan_step.get("method", "")).upper()
    crew_put = path == "/api/agents" or path.startswith("/api/agents/")
    if method == "PUT" and crew_put and kind == catalog.KIND_CREWMATE_UPDATE:
        from kiro_crew.dashboard.handlers.undo_identity_guard import (
            REQ_CARD_UNDO_CREWMATE_EXPECT,
        )

        # The crewmate the apply wrote to; the update route refuses when the
        # name now belongs to a different crewmate.
        member_id = after.get("member_id")
        request[REQ_CARD_UNDO_CREWMATE_EXPECT] = member_id if isinstance(member_id, str) else ""
        return
    if method == "PUT" and path.endswith("/rules") and kind == catalog.KIND_CREWMATE_IMPORT:
        # Fail closed: with no recorded digest the sentinel never matches.
        digest = after.get("rules")
        request[REQ_CARD_UNDO_RULES_EXPECT] = (
            digest if isinstance(digest, str) and digest else _CRON_FINGERPRINT_MISSING
        )
        return
    if (
        method == "PATCH"
        and path.startswith("/api/crons/")
        and kind == catalog.KIND_SCHEDULE_UPDATE
    ):
        # The fields go back only while the job reads as this card's apply left it.
        revision = after.get("revision")
        request[REQ_CARD_UNDO_CRON_EXPECT] = (
            revision if isinstance(revision, str) and revision else _CRON_FINGERPRINT_MISSING
        )
        return
    if method == "DELETE" and change_card_undo_plans.offers_guarded_undo(
        kind, rec.get("params") or {}
    ):
        from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard

        # The rule, grant, workflow or hook goes only as this card's apply left it.
        fingerprint = after.get("fingerprint")
        request[undo_guard.REQ_CARD_UNDO_FINGERPRINT] = (
            fingerprint
            if isinstance(fingerprint, str) and fingerprint
            else undo_guard.FINGERPRINT_MISSING
        )
        return
    if method != "DELETE":
        return
    if path.startswith("/api/crons/") and kind in (
        catalog.KIND_SCHEDULE_CREATE,
        catalog.KIND_CREWMATE_CREATE,
        catalog.KIND_CREWMATE_IMPORT,
    ):
        if kind == catalog.KIND_CREWMATE_IMPORT:
            # One fingerprint per cron the import made, keyed by the id in this path.
            job_id = urllib.parse.unquote(path[len("/api/crons/") :])
            revision = (after.get("crons") or {}).get(job_id)
        else:
            revision = after.get("revision" if kind == catalog.KIND_SCHEDULE_CREATE else "schedule")
        # Fail closed: a cron DELETE in an Undo with no recorded fingerprint must
        # not delete unconditionally, so an impossible sentinel forces the 409.
        request[REQ_CARD_UNDO_CRON_EXPECT] = (
            revision if isinstance(revision, str) and revision else _CRON_FINGERPRINT_MISSING
        )
    elif path.startswith("/api/agents/") and kind in catalog.CREWMATE_CREATING_KINDS:
        from kiro_crew.dashboard.handlers.undo_identity_guard import (
            REQ_CARD_UNDO_CREWMATE_EXPECT,
        )

        evidence = rec.get("evidence") or []
        member_id = evidence[0].get("member_id") if evidence else None
        request[REQ_CARD_UNDO_CREWMATE_EXPECT] = member_id if isinstance(member_id, str) else ""


def _guarded_steps() -> dict[tuple[str, str], tuple[str, str, str]]:
    """``(kind, op) -> (method, path suffix, record field)`` of each app or skill card step
    whose route compares its target under its lock with the fingerprint the card read:
    every step that removes or switches an app or deletes a skill folder that was there."""
    from kiro_crew import change_card_app_kinds as app_kinds

    return {
        (app_kinds.KIND_APP_INSTALL, catalog.OP_UNDO): ("POST", "/uninstall", "after"),
        (app_kinds.KIND_APP_UNINSTALL, catalog.OP_APPLY): ("POST", "/uninstall", "before"),
        (app_kinds.KIND_APP_ENABLE, catalog.OP_APPLY): ("POST", "/enable", "before"),
        (app_kinds.KIND_APP_ENABLE, catalog.OP_UNDO): ("POST", "/disable", "after"),
        (app_kinds.KIND_APP_DISABLE, catalog.OP_APPLY): ("POST", "/disable", "before"),
        (app_kinds.KIND_APP_DISABLE, catalog.OP_UNDO): ("POST", "/enable", "after"),
        (catalog.KIND_PLUGIN_IMPORT, catalog.OP_UNDO): ("POST", "/uninstall", "after"),
        (catalog.KIND_SKILL_INSTALL, catalog.OP_UNDO): ("DELETE", "", "after"),
        (catalog.KIND_SKILL_REMOVE, catalog.OP_APPLY): ("DELETE", "", "before"),
    }


def _arm_app_or_skill_step(
    request: web.Request, rec: dict[str, Any], op: str, plan_step: dict[str, Any]
) -> bool:
    """Arm an app or skill card's step with the fingerprint its route compares; ``True``
    when the step is one. With none recorded it fails closed on a value nothing matches.
    """
    guarded = _guarded_steps().get((rec["kind"], op))
    if guarded is None:
        return False
    method, suffix, field = guarded
    path = str(plan_step.get("path", ""))
    if str(plan_step.get("method", "")).upper() != method or not path.endswith(suffix):
        return False
    from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard

    read = rec.get(field) or {}
    value = read.get("fingerprint") if isinstance(read, dict) else None
    key = (
        undo_guard.REQ_CARD_PREVIEW_FINGERPRINT
        if op == catalog.OP_APPLY
        else undo_guard.REQ_CARD_UNDO_FINGERPRINT
    )
    request[key] = value if isinstance(value, str) and value else undo_guard.FINGERPRINT_MISSING
    return True
