"""Decision models an edition registered, on the provider and consent routes.

``GET`` and ``PUT /api/decisions/provider`` (``handlers/decisions.py``) list and
pick the built-in decision models. An edition may register more on its platform
context (``kiro_crew.decision_models``); this module is what the routes call for
them. With nothing registered every function here is a no-op that returns its
input, so the routes answer exactly as they did before the seam existed.

**The fleet policy comes first.** An entry the policy refuses (the
``capabilities.decisions`` row, its own ``providers`` item, the ``endpoints`` list
for its host or the ``models`` list for its model) is listed as not allowed and
its ``check()`` is never run: not on the read, not on a pick, not on a consent
write. :func:`entry_permitted` is that one answer for the list, and the writes ask
the same parts through their own audited checks before they reach the check.

An entry's ``check()`` runs in three places, each an owner's action in the
Decisions settings: the GET (:func:`refresh_offers`, every entry the policy
allows), the PUT that picks that entry and the consent PUT that turns consent on
for it (:func:`unavailable_reason`, that entry alone). It answers one of three
states. Offered: listed, can be picked. Not available, shown: listed with the
entry's reason line and at most one action, cannot be picked. Hidden: not listed
at all. In both not-available states the PUT refuses the pick on the server, and
a pick already saved is still listed, as saved and not available, so the owner
can clear it.

Split from ``handlers/decisions.py`` for its size.
"""

from __future__ import annotations

import asyncio
from typing import Any

CODE_ENTRY_UNAVAILABLE = "decisions_provider_entry_unavailable"


def entry_permitted(entry: Any, *, hosted_denied: bool, listed: dict) -> bool:
    """Whether the fleet policy allows *entry*: every part that governs it, ANDed.

    *hosted_denied* is the ``capabilities.decisions`` row's answer and *listed* the
    ``providers`` list's answers (``capability.permitted_providers``). The
    ``endpoints`` list is asked about the entry's host and the ``models`` list
    about its model here. An offer, like ``decisions_offers``: no SEL row is
    written, and every write asks again through the audited checks. Blocking.
    """
    from kiro_crew import decision_models
    from kiro_crew.dashboard.handlers.decisions_sagemaker import endpoint_refused

    return (
        not hosted_denied
        and listed.get(entry.id, False) is True
        and not endpoint_refused(decision_models.endpoint_for(entry.id), audit=False)
    )


def _policy_allowed_ids() -> set[str]:
    """The ids of the registered entries the fleet policy allows. Blocking, no SEL row."""
    from kiro_crew import decision_models
    from kiro_crew.decisions import capability

    hosted_denied = not capability.row_offered()
    listed = capability.permitted_providers()
    return {
        entry.id
        for entry in decision_models.registered()
        if entry_permitted(entry, hosted_denied=hosted_denied, listed=listed)
    }


async def refresh_offers() -> None:
    """Run the check of each registered entry the policy allows. A no-op with none registered.

    The policy is read first, off the event loop, so an entry it refuses is never
    asked: its check may call a host the fleet refused.
    """
    from kiro_crew import decision_models

    if not decision_models.registered():
        return
    allowed = await asyncio.to_thread(_policy_allowed_ids)
    await decision_models.refresh(only=allowed)


def entry_target(body: object) -> tuple[str, str, int] | None:
    """``(endpoint, model, timeout_ms)`` for ``{"preset": <registered id>}``, else ``None``.

    The address is built here from the registered id, and the model and timeout
    are the entry's own, so no field of the body is written verbatim.
    """
    from kiro_crew import decision_models

    if not isinstance(body, dict) or set(body) != {"preset"}:
        return None
    entry = decision_models.get(body.get("preset"))
    if entry is None:
        return None
    return decision_models.endpoint_for(entry.id), entry.model, entry.timeout_ms


async def unavailable_reason(endpoint: str) -> str | None:
    """Why the entry *endpoint* names cannot be used now, asked of its check; else ``None``.

    ``None`` for an offered entry and for every address that is not a registered
    entry's. Otherwise the entry's own reason line, or a fixed sentence when it
    gave none. The answer is kept, so a refusal also stops an entry that was
    already saved. Call it only after the fleet policy allowed the entry.
    """
    from kiro_crew import decision_models
    from kiro_crew.platform.interfaces import DECISION_MODEL_OFFERED

    entry = decision_models.for_endpoint(endpoint)
    if entry is None:
        return None
    offer = await decision_models.check(entry)
    if offer.state == DECISION_MODEL_OFFERED:
        return None
    return offer.reason or "this decision model is not available"


async def require_offered(endpoint: str) -> None:
    """Refuse a pick of the entry *endpoint* names unless its check says offered now.

    Raises ``decisions_sagemaker.ProviderRefused`` (409) carrying the entry's own
    reason line when it gave one. A no-op for every other address.
    """
    from kiro_crew.dashboard.handlers.decisions_sagemaker import ProviderRefused

    reason = await unavailable_reason(endpoint)
    if reason is not None:
        raise ProviderRefused(409, CODE_ENTRY_UNAVAILABLE, reason)


def _row(entry: Any, offer: Any) -> dict:
    """One listed entry in its fixed wire shape.

    *offer* is ``None`` for an entry the policy refuses (its check was not run, and
    ``provider_permitted`` says why it cannot be picked) and for the saved entry
    with no answer that counts, where the pick stands
    (``decision_models.blocks``). Both read as available here.
    """
    from kiro_crew.platform.interfaces import DECISION_MODEL_OFFERED
    from kiro_crew.provider_checks import one_line

    available = offer is None or offer.state == DECISION_MODEL_OFFERED
    action = None if available else getattr(offer, "action", None)
    return {
        "id": entry.id,
        # The entry's own text, one line each and bounded as boot checked it.
        "label": one_line(entry.label, 80) or entry.id,
        "description": one_line(entry.description, 300) or "",
        "consent_text": one_line(entry.consent_text, 300) or "",
        "position": entry.position,
        "available": available,
        "reason": "" if available else (getattr(offer, "reason", "") or ""),
        "action": None if action is None else {"kind": action.kind, "label": action.label},
    }


def entries_payload(payload: dict, endpoint: str, offers: dict, hosted_denied: bool) -> dict:
    """*payload* with the registered entries added; *payload* itself with none registered.

    Reads the answers the last checks left (:func:`refresh_offers` on the GET), runs
    none. Adds ``entries`` and one ``provider_permitted`` answer per listed entry
    (:func:`entry_permitted`). An entry the policy refuses is listed as not
    allowed, with nothing a check said. An entry the policy allows is listed when
    its last answer was offered or not-available-shown; a hidden one, or one with
    no answer, is left out of every field. The entry the config names is always
    listed.

    When the config names a registered entry, ``saved_entry`` is its id and
    ``active`` is that id while the entry can answer; when the entry is stopped
    (``decision_models.blocks``) or the ceiling refuses it, ``active`` reads
    ``"none"``, as it does for a refused hosted default, and the config is not
    rewritten. Blocking (the ceiling read): call off the event loop.
    """
    from kiro_crew import decision_models
    from kiro_crew.decisions.local_models import PRESET_NONE
    from kiro_crew.platform.interfaces import DECISION_MODEL_HIDDEN

    registered = decision_models.registered()
    if not registered:
        return payload
    saved = decision_models.for_endpoint(endpoint)
    rows = []
    permitted = dict(payload["provider_permitted"])
    for entry in registered:
        is_saved = saved is not None and saved.id == entry.id
        if not entry_permitted(entry, hosted_denied=hosted_denied, listed=offers["listed"]):
            rows.append(_row(entry, None))
            permitted[entry.id] = False
            continue
        # The saved entry reads as the gate does: a not-available answer that
        # lapsed stops nothing. Any other entry shows what its last check said.
        offer = (
            decision_models.standing_offer(entry.id)
            if is_saved
            else decision_models.last_offer(entry.id)
        )
        if (offer is None or offer.state == DECISION_MODEL_HIDDEN) and not is_saved:
            continue
        rows.append(_row(entry, offer))
        permitted[entry.id] = True
    payload = {**payload, "entries": rows, "provider_permitted": permitted}
    if saved is not None:
        usable = permitted[saved.id] and not decision_models.blocks(endpoint)
        payload["saved_entry"] = saved.id
        payload["active"] = saved.id if usable else PRESET_NONE
    return payload
