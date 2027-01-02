"""The Undo of a change card whose reverse is reached by a name or an id.

A schedule's fields written back, a denied-command rule, a trusted app, a saved
workflow and a script hook are each reached by an id or a name that another tab can
edit, or revoke and make again, between the apply and the Undo. So each reverse
write here is guarded where it lands: the card step that runs it carries the
fingerprint the card's post-apply read recorded (armed by
``dashboard/handlers/change_cards_step_keys.py``), and the route compares it under
the lock it writes under. A target that differs is ``409 changed_since_apply``
and writes nothing (``dashboard/handlers/undo_identity_guard.py``).
"""

from __future__ import annotations

import urllib.parse
from typing import Any

from kiro_crew import change_card_hook as _hook_kind
from kiro_crew.change_card_catalog_kinds import (
    KIND_DENIED_COMMAND,
    KIND_SCHEDULE_UPDATE,
    KIND_TRUST_APP,
    KIND_WORKFLOW_SAVE,
)
from kiro_crew.change_card_catalog_plans import _cron_body, _q, step

#: The kinds this module reverses (a ``denied_command`` card only when it adds).
GUARDED_UNDO_KINDS = frozenset(
    {
        KIND_SCHEDULE_UPDATE,
        KIND_DENIED_COMMAND,
        KIND_TRUST_APP,
        KIND_WORKFLOW_SAVE,
        _hook_kind.KIND_HOOK_CREATE,
    }
)

#: Removal-shaped kinds: their Undo is a DELETE armed with ``after["fingerprint"]``.
FINGERPRINTED_KINDS = GUARDED_UNDO_KINDS - {KIND_SCHEDULE_UPDATE}

#: The schedule fields ``PATCH /api/crons/{id}`` leaves as they are when sent empty
#: (``cron_service.fields``), so an Undo cannot put an empty one back.
_LEFT_ALONE_WHEN_EMPTY = ("name", "message")


def reverses(kind: str, params: dict[str, Any]) -> bool:
    """Whether this module builds *kind*'s Undo."""
    return kind == KIND_SCHEDULE_UPDATE or offers_guarded_undo(kind, params)


def offers_guarded_undo(kind: str, params: dict[str, Any]) -> bool:
    """Whether *kind* is reversed here, by a delete armed with a fingerprint."""
    if kind == KIND_DENIED_COMMAND:
        return params.get("action") == "add"
    return kind in FINGERPRINTED_KINDS


def build_undo(
    kind: str,
    params: dict[str, Any],
    before: dict[str, Any],
    evidence: list[dict[str, Any]],
    context: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """``(plan, None)`` reversing the card, or ``(None, reason)``."""
    p = params
    first = evidence[0] if evidence else {}
    if kind == KIND_SCHEDULE_UPDATE:
        # Each field the card set goes back to what the preview read.
        then = before.get("fields") or {}
        old = {k: then.get(k) for k in p["fields"]}
        if any(old[k] is None for k in old if k != "timezone") or any(
            old[k] == "" for k in _LEFT_ALONE_WHEN_EMPTY if k in old
        ):
            # The job had no such value (a schedule that was not a cron
            # expression), or an empty one the update route reads as "leave it":
            # there is nothing to write back.
            return None, "identity_unknown"
        old = {k: (v if v is not None else "") for k, v in old.items()}
        return [step("PATCH", f"/api/crons/{_q(p['id'])}", _cron_body(old))], None
    if kind == KIND_DENIED_COMMAND:
        # The rule the add made, by the id the post-apply read found it under.
        rule_id = (context or {}).get("rule_id")
        if not isinstance(rule_id, str) or not rule_id:
            return None, "identity_unknown"
        return [step("DELETE", f"/api/security/denied-commands/user/{_q(rule_id)}")], None
    if kind == KIND_TRUST_APP:
        return [step("DELETE", f"/api/security/trusted-apps/{_q(p['name'])}")], None
    if kind == KIND_WORKFLOW_SAVE:
        # By the id the save returned, pinned to it, so a slug reused since is not hit.
        workflow_id = first.get("id")
        if not isinstance(workflow_id, str) or not workflow_id:
            return None, "identity_unknown"
        query = urllib.parse.urlencode({"expected_id": workflow_id})
        return [step("DELETE", f"/api/workflows/definitions/{_q(workflow_id)}?{query}")], None
    # hook.create: the hook the create returned.
    hook_id = first.get("id")
    if not isinstance(hook_id, str) or not hook_id:
        return None, "identity_unknown"
    return [step("DELETE", f"/api/hooks/{_q(hook_id)}")], None
