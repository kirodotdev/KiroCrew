"""What a change card made, read for an Undo that deletes it only as it was made.

A ``denied_command`` add, a ``trust.app``, a ``workflow.save`` and a ``hook.create``
card are reversed by a delete (``change_card_undo_plans``). The read after the apply
records a fingerprint of what the card made; the Undo's pre-check reads it again,
and the route recomputes it under the lock it deletes under
(``dashboard/handlers/undo_identity_guard.py``), so a rule, grant, workflow or hook
edited, or removed and made again, since the apply is left alone.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard


def after_shows(kind: str, after: dict[str, Any]) -> bool:
    """Whether the post-apply read found what the card made, with its fingerprint."""
    present = after.get("trusted") if kind == catalog.KIND_TRUST_APP else after.get("exists")
    fp = after.get("fingerprint")
    return present is True and isinstance(fp, str) and bool(fp)


def denied_rule_state(
    rules: list[dict[str, Any]], pattern: str, scopes: dict[str, str] | None = None
) -> dict[str, Any]:
    """The user rule holding *pattern*, as a ``denied_command`` add reads it, with the
    stop *scopes* (the snapshot's ``scope`` map) holds for it."""
    hit = next((r for r in rules if r.get("pattern") == pattern), None)
    if hit is None:
        return {"exists": False}
    scope = (scopes or {}).get(hit["id"], "")
    fp = undo_guard.denied_rule_fingerprint(hit, scope)
    return {"exists": True, "id": hit["id"], "fingerprint": fp}


def trust_state(name: str, stored: set[str]) -> dict[str, Any]:
    """Whether *name* holds a trust grant and, when it does, which one. Blocking."""
    if name not in stored:
        return {"trusted": False}
    return {"trusted": True, "fingerprint": undo_guard.trusted_grant_fingerprint(name)}


async def made_state(kind: str, evidence: list[dict[str, Any]], *, state: Any) -> dict[str, Any]:
    """The workflow or hook the card's apply made (step 0's ``id``), as it reads now."""
    made_id = (evidence[0] if evidence else {}).get("id")
    if not isinstance(made_id, str) or not made_id:
        return {"exists": False}
    if kind == catalog.KIND_WORKFLOW_SAVE:
        svc = getattr(state, "workflow_service", None)
        if svc is None:
            raise catalog.CardCatalogError("workflows_unavailable", "workflows are not available")
        definition = await asyncio.to_thread(svc.get_definition, made_id)
        if not isinstance(definition, dict) or definition.get("id") != made_id:
            return {"exists": False, "id": made_id}
        return {
            "exists": True,
            "id": made_id,
            "fingerprint": undo_guard.workflow_fingerprint(definition),
        }
    # Through the hooks facade, so a test that patches the store there is the one read.
    from kiro_crew.dashboard.handlers import hooks as hooks_facade

    hook = hooks_facade._get_hook_store(state).get(made_id)
    if hook is None:
        return {"exists": False, "id": made_id}
    return {"exists": True, "id": made_id, "fingerprint": undo_guard.hook_fingerprint(hook)}
