"""The snapshot a ``memory.send`` card is built and checked against.

Read at build, at every re-preview and again before the Send step
(``change_cards_readers.read_state``): the rows the card names as they are in the
source now (revision and shown text, redacted as the memory page shows them), the
receiving bot's store and its copy epoch. A row edited, a store rebound or restored
between the card being shown and Send makes the snapshots differ, so Send refuses
with ``changed_since_preview`` and the person sees the card again.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew import change_card_memory_send as send_kind
from kiro_crew.change_card_catalog_kinds import CardCatalogError
from kiro_crew.dashboard.member_memory_records import _lesson_kept, _tier, own_store, shown_text


def _private_target(member: str) -> str:
    """The V2 store *member*'s configuration binds, checked before anything opens it. Blocking.

    Opening a store can set one up, so a bot on a legacy (V1) store or with no
    store of its own is refused here, before the card reads it.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    store = own_store(member)
    record = KiroCrewConfig.load().memory_stores.get(store)
    if record is None or getattr(record, "memory_version", 1) != 2:
        raise CardCatalogError(
            "not_own_store", f"{member} has no memory of its own to receive into"
        )
    return store


def _tier_name(store: str) -> str:
    """The name the store cache knows *store* by: Global is ``""`` there."""
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    return "" if store == DEFAULT_MEMORY_STORE else store


def _source_still_bound(params: dict[str, Any]) -> None:
    """The card's source is still the store its sender runs on. Blocking."""
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    sender = params.get("sender") or ""
    if sender:
        if own_store(sender) != params["source"]:
            raise CardCatalogError("not_own_store", "the sending bot's memory changed")
    elif params["source"] != DEFAULT_MEMORY_STORE:
        raise CardCatalogError("not_own_store", "this chat's memory changed")


async def memory_send_state(params: dict[str, Any], state: Any) -> dict[str, Any]:
    """``{"source", "target", "epoch", "records": {kind:id -> {revision, shown}}}``."""
    from kiro_crew import memory_copy_job as jobs
    from kiro_crew import memory_edit

    await asyncio.to_thread(_source_still_bound, params)
    # Refuses a bot on the Global store and an unknown name: Global is never a target.
    target = await asyncio.to_thread(_private_target, params["to"])
    if target == params["source"]:
        raise CardCatalogError("same_memory_store", "a bot cannot send memories to itself")
    source_tier = await _tier(state, _tier_name(params["source"]))
    target_tier = await _tier(state, target)
    items = [{"kind": i["kind"], "id": i["id"]} for i in params["items"]]
    result = await asyncio.to_thread(memory_edit.refresh_records, source_tier, items)
    epoch = await asyncio.to_thread(jobs.store_epoch, target_tier)
    records: dict[str, dict[str, Any]] = {}
    for e in result.get("entries") or []:
        if e.get("kind") not in send_kind.MEMORY_KINDS:
            continue
        # A lesson shows its NOT clause and scope after the rule, as its card row
        # on the memory cleanup card does: the copy carries them too.
        kept = _lesson_kept(e) if e["kind"] == "directive" else ""
        records[send_kind.record_key(e["kind"], e["id"])] = {
            "revision": e["revision"],
            "shown": send_kind.clip(shown_text(e) + kept),
        }
    return {"source": params["source"], "target": target, "epoch": epoch, "records": records}
