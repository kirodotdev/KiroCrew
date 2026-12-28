"""What a bot's memory holds, for its ``crewmate.memory`` card and its ``memory_list`` tool.

Both read the bot's OWN store only. The store is the one the bot's configuration
binds (:func:`kiro_crew.memory_stores.require_member_memory_store`), checked again
on every read, so a card or a listing never reaches the Global store or another
bot's. Each record is shown through the memory page's own redaction
(``_redact_memory_field``), the same text the user reads on that page.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from kiro_crew import change_card_memory as memory_kind
from kiro_crew.change_card_catalog_kinds import CardCatalogError

LIST_SORTS = memory_kind.LIST_SORTS
LIST_PAGE_MAX = 50


def own_store(member: str) -> str:
    """The store *member*'s configuration binds, or raise ``CardCatalogError``. Blocking.

    A bot that has no store of its own (one on the Global store) is refused: the
    Global store is everyone's, cleaned on the Memory page.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import (
        DEFAULT_MEMORY_STORE,
        UnknownMemoryStore,
        require_member_memory_store,
    )

    try:
        store = require_member_memory_store(KiroCrewConfig.load(), member)
    except UnknownMemoryStore:
        raise CardCatalogError("not_own_store", "this bot's memory store is unavailable") from None
    if store == DEFAULT_MEMORY_STORE:
        raise CardCatalogError(
            "shared_memory",
            "this bot uses the Global memory, which only the Memory page changes",
        )
    return store


def _stored(entry: dict[str, Any]) -> Any:
    """A fact's or lesson's decoded stored value, or ``None`` when it does not decode.

    A lesson stored as one ``"<rule> — NOT: <clause>"`` string reads as the mapping
    ``write_lesson`` would rewrite it to, split by the store's key-aware lesson codec.
    """
    from kiro_crew.vector_memory_runtime.lessons import _lesson_fields_for_row

    try:
        value = json.loads(entry.get("value_json") or "null")
    except (TypeError, ValueError):
        return None
    if entry.get("kind") != memory_kind.LESSON or not isinstance(value, str):
        return value
    fields = _lesson_fields_for_row(value, entry["key"])
    if fields is None:
        return value
    rule, negative = fields
    return {"rule": rule} if negative is None else {"rule": rule, "negative": negative}


def shown_text(entry: dict[str, Any]) -> str:
    """One record's content as the memory page shows it: redacted, a fact decoded.

    A lesson shows its rule, as the memory page's lesson editor does.
    """
    from kiro_crew.change_card_catalog_plans import _plain
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    if entry.get("kind") == "episode":
        text: Any = entry.get("text") or ""
    else:
        try:
            value = json.loads(entry.get("value_json") or "null")
        except (TypeError, ValueError):
            value = entry.get("value_json") or ""
        lesson = _stored(entry) if entry.get("kind") == memory_kind.LESSON else None
        if isinstance(lesson, dict) and "rule" in lesson:
            value = lesson["rule"]
        text = _plain(value)
    return str(_redact_memory_field(text))


def _lesson_kept(entry: dict[str, Any]) -> str:
    """What a lesson's edit keeps besides its rule, as its card row shows it after the rule.

    Its NOT clause, as prompts show it, and its scope: two lessons can share a rule in
    two scopes, so the scope is what tells them apart on the card.
    """
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field
    from kiro_crew.vector_memory_runtime.lessons import _LESSON_NEGATIVE_SEP

    value = _stored(entry)
    if entry.get("kind") != memory_kind.LESSON or not isinstance(value, dict):
        return ""
    negative, scope = value.get("negative"), value.get("repo_scope")
    kept = ""
    if isinstance(negative, str) and negative.strip():
        kept = f"{_LESSON_NEGATIVE_SEP}{negative.strip()}"
    if isinstance(scope, str) and scope:
        kept += f" (scope: {scope})"
    return str(_redact_memory_field(kept))


async def _tier(state: Any, store: str) -> Any:
    from kiro_crew.dashboard.handlers._shared import vector_memory_for_store
    from kiro_crew.memory_startup import MemoryStartupUnavailable

    try:
        tier = await vector_memory_for_store(state, store)
    except (MemoryStartupUnavailable, OSError):
        tier = None
    if tier is None:
        raise CardCatalogError("store_unavailable", "this bot's memory store is unavailable")
    return tier


def _check_edits(tier: Any, params: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    """Refuse the card when the memory editor would refuse one of its ticked edits. Blocking.

    Runs the editor's own check (``memory_edit._after``) on each record as it is now,
    so a card never starts its writes when one edit would be refused part way.
    A record that is gone is left to ``build_preview`` (``not_found``).
    """
    from kiro_crew import memory_edit

    by_key = {memory_kind.record_key(e["kind"], e["id"]): e for e in entries}
    skip = set(params.get(memory_kind.FIELD_SKIP) or [])
    for at, change in enumerate(params["changes"]):
        if change["action"] != memory_kind.ACTION_EDIT or at in skip:
            continue
        entry = by_key.get(memory_kind.record_key(change["kind"], change["id"]))
        if entry is None:
            continue
        operation = memory_kind.edit_operation(change, _stored(entry))
        try:
            with tier._db_lock:
                memory_edit._after(tier, entry, operation)
        except memory_edit.MemoryEditError as exc:
            raise CardCatalogError(
                "memory_not_editable",
                f"memory {change['id']} cannot be edited this way: {exc}; "
                "leave it out or delete it instead",
            ) from None


async def memory_state(params: dict[str, Any], state: Any) -> dict[str, Any]:
    """The snapshot a ``crewmate.memory`` card is built and checked against.

    ``{"store", "records": {kind:id -> {revision, shown, updated_at}}}`` for every
    record the card names that still exists; a lesson's also carries its stored
    ``value``, which its edit keeps all but the rule of, and ``kept``, the part of it
    the row shows after the rule (``_lesson_kept``). The card's store must be the
    one the bot's configuration binds now, or the read refuses. A ticked edit the memory
    editor would refuse refuses the read too (``memory_not_editable``); the read
    runs at build, at every re-preview and again before the first apply step.
    """
    store = await asyncio.to_thread(own_store, params["member"])
    if store != params["store"]:
        raise CardCatalogError("not_own_store", "a bot can change only its own memory")
    from kiro_crew import memory_edit

    tier = await _tier(state, store)
    items = [{"kind": c["kind"], "id": c["id"]} for c in params["changes"]]
    result = await asyncio.to_thread(memory_edit.refresh_records, tier, items)
    await asyncio.to_thread(_check_edits, tier, params, result.get("entries") or [])
    records: dict[str, dict[str, Any]] = {}
    for e in result.get("entries") or []:
        if e.get("kind") not in memory_kind.MEMORY_KINDS:
            continue
        record = {
            "revision": e["revision"],
            "shown": shown_text(e),
            "updated_at": e.get("updated_at") or "",
        }
        if e["kind"] == memory_kind.LESSON:
            kept = _lesson_kept(e)
            record.update(shown=record["shown"] + kept, kept=kept, value=_stored(e))
        records[memory_kind.record_key(e["kind"], e["id"])] = record
    return {"store": store, "records": records}


def _lesson_fields(entry: dict[str, Any]) -> dict[str, str]:
    """A lesson's NOT clause, scope and tier, for its ``memory_list`` row, when it has them."""
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    value = _stored(entry)
    if not isinstance(value, dict):
        return {}
    return {
        key: str(_redact_memory_field(value[key]))
        for key in ("negative", "repo_scope", "applies")
        if isinstance(value.get(key), str) and value[key]
    }


def _last_used(tier: Any, entries: list[dict]) -> dict[str, tuple[str, int | None]]:
    """When recall last returned each row, and how often (``None``: not counted). Blocking.

    V1 records it for experiences only (``last_accessed_at``) and keeps no count. V2
    records every kind in ``memory_usage``; a row recall never returned has no entry.
    """
    if tier.algorithm_version == "v2":
        from kiro_crew import memory_usage
        from kiro_crew.memory_record_metadata import record_identity_or_none

        idents = {
            str(e["id"]): ident
            for e in entries
            if (ident := record_identity_or_none(e["kind"], e["id"])) is not None
        }
        found = memory_usage.read(tier, idents.values())
        return {rid: found[ident] for rid, ident in idents.items() if ident in found}
    episode_ids = [str(e["id"]) for e in entries if e.get("kind") == "episode"]
    if not episode_ids:
        return {}
    marks = ",".join("?" for _ in episode_ids)
    with tier._db_lock:
        rows = tier.db.execute(
            f"SELECT id, last_accessed_at FROM episodic_memories WHERE id IN ({marks})",
            episode_ids,
        ).fetchall()
    return {str(r["id"]): (str(r["last_accessed_at"] or ""), None) for r in rows}


def _verdicts(tier: Any, entries: list[dict]) -> dict[str, dict[str, Any]]:
    """Each row's ``memory_rate`` verdicts on its current version, by record id. Blocking.

    A row no agent rated, or rated only on an earlier version, has no entry.
    """
    from kiro_crew import memory_verdicts
    from kiro_crew.memory_record_metadata import record_identity_or_none

    idents = {
        str(e["id"]): ident
        for e in entries
        if (ident := record_identity_or_none(e["kind"], e["id"])) is not None
    }
    found = memory_verdicts.read(tier, idents.values())
    return {rid: found[ident] for rid, ident in idents.items() if ident in found}


async def list_own(
    state: Any,
    member: str,
    *,
    kind: str,
    query: str = "",
    sort: str = "updated",
    offset: int = 0,
    limit: int = 25,
) -> dict[str, Any]:
    """One page of *member*'s own facts, experiences or lessons, for ``memory_list``.

    Each row: ``kind``, ``id`` (a lesson's is its ``lesson.*`` key), ``text`` (as the
    memory page shows it), ``created_at``, ``updated_at``, ``last_used`` (when recall last returned the
    row: every kind on V2, which also gives ``uses``; experiences only on V1), ``confidence`` (facts and lessons) or
    ``importance`` (experiences), a lesson's ``negative``, ``repo_scope`` and
    ``applies`` when it has them, and, when an agent rated the row's current
    version with ``memory_rate``, ``helped``, ``wrong``, ``helped_n``,
    ``last_helped_at``, ``last_verdict``, ``last_day`` and ``replaced_by``. Raises ``CardCatalogError`` or
    ``memory_edit.MemoryEditError``.
    """
    from kiro_crew import memory_edit

    if kind not in memory_kind.MEMORY_KINDS:
        raise CardCatalogError("invalid_param", "'kind' must be fact, episode or directive")
    if sort not in LIST_SORTS:
        raise CardCatalogError("invalid_param", "'sort' must be one of " + ", ".join(LIST_SORTS))
    store = await asyncio.to_thread(own_store, member)
    tier = await _tier(state, store)
    page = await asyncio.to_thread(
        memory_edit.list_records,
        tier,
        {"q": query, "kind": kind},
        limit=limit,
        offset=offset,
        sort=sort,
        descending=True,
    )
    entries = [e for e in page.get("entries") or [] if e.get("kind") in memory_kind.MEMORY_KINDS]
    used = await asyncio.to_thread(_last_used, tier, entries)
    rated = await asyncio.to_thread(_verdicts, tier, entries)
    rows = []
    for e in entries:
        row: dict[str, Any] = {
            "kind": e["kind"],
            "id": e["id"],
            "text": shown_text(e),
            "created_at": e.get("created_at") or "",
            "updated_at": e.get("updated_at") or "",
        }
        if e["kind"] == "episode":
            row["importance"] = e.get("importance")
        else:
            row["confidence"] = e.get("importance")
        if tier.algorithm_version == "v2":
            # No entry is unknown (recall may have used it before counting began).
            if str(e["id"]) in used:
                row["last_used"], row["uses"] = used[str(e["id"])]
        elif e["kind"] == "episode":
            row["last_used"] = used.get(str(e["id"]), ("", None))[0]
        # helped, wrong, helped_n, last_helped_at, last_verdict, last_day, replaced_by.
        row.update(rated.get(str(e["id"]), {}))
        if e["kind"] == memory_kind.LESSON:
            row.update(_lesson_fields(e))
        rows.append(row)
    return {
        "entries": rows,
        "total": page.get("total", len(rows)),
        "has_more": bool(page.get("has_more")),
        "next_offset": offset + limit if page.get("has_more") else None,
    }
