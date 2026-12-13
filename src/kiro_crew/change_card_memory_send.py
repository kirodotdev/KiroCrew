"""The ``memory.send`` change card: a chat proposes a set of its memories for another bot.

Raised with ``propose_change`` from a chat the person is using. The agent names the
bot (``to``) and the rows (``items``: a fact or lesson by its key, an experience by
its id); the gateway adds where they come from (``source``, the store the calling chat
runs on: a bot's own chat sends from that bot's memory, an ordinary chat from Global)
and ``nonce``, and refuses a caller that names either. Each row is shown ticked; the
person may untick rows (``skip``, the card's only editable field) and presses Send.

Send is one step: ``POST /api/memory/copy-jobs/start`` with the ticked rows, the
target's copy epoch as the card read it, and an ``action_id`` made from the card's
``nonce`` and its ticks, so the same press sent twice is one copy. The copy job then
copies each row deeply into the target (its duplicate rule and receipts are the copy
job's own, :mod:`kiro_crew.memory_copy_job`). Undo is that job's own Undo. When the
job ends, the receiving bot is told once (:mod:`kiro_crew.dashboard.memory_send_notice`).

Pure: no I/O. The snapshot comes from
:func:`kiro_crew.dashboard.member_memory_records.memory_send_state`.
"""

from __future__ import annotations

import hashlib
from typing import Any

KIND_MEMORY_SEND = "memory.send"

#: The record kinds a card may send, as the memory page's routes name them.
MEMORY_KINDS = ("fact", "episode", "directive")

#: The most rows one card carries. The copy job takes up to 500 hand picks; a card is
#: read row by row and stored whole, so a larger set goes on several cards.
MAX_ITEMS = 100
REASON_MAX = 200
#: The copy job's own bound on one id (``memory_member._seed_items``).
ID_MAX = 200
#: How much of one row's text the card shows; the full record stays on the memory page.
SHOWN_MAX = 240

FIELD_SKIP = "skip"
EDITABLE = (FIELD_SKIP,)

#: The ``field`` of each row, the same as the ``crewmate.memory`` card's, so the
#: dashboard draws both as one ticked list.
ROW_FIELD = "memory_change"
ACTION_SEND = "send"

START_ROUTE = "/api/memory/copy-jobs/start"
UNDO_ROUTE = "/api/memory/copy-jobs/undo"

#: Params only the gateway sets; a caller that names one is refused.
GATEWAY_FIELDS = ("source", "sender", "nonce")


def record_key(kind: str, record_id: str) -> str:
    return f"{kind}:{record_id}"


def params_schema() -> dict[str, Any]:
    """The params an agent passes, as ``list_change_kinds`` shows them."""
    item = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(MEMORY_KINDS)},
            "id": {
                "type": "string",
                "maxLength": ID_MAX,
                "description": "a fact's or lesson's key, or an experience's id",
            },
            "reason": {"type": "string", "maxLength": REASON_MAX},
        },
        "required": ["kind", "id"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "the bot that receives the memories"},
            "items": {"type": "array", "items": item, "maxItems": MAX_ITEMS},
            FIELD_SKIP: {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["to", "items"],
        "additionalProperties": False,
    }


def _clean_item(raw: Any, at: int) -> dict[str, Any]:
    from kiro_crew.change_card_catalog_kinds import _fail, _only

    where = f"item {at + 1}"
    if not isinstance(raw, dict):
        raise _fail("invalid_param", f"{where} must be an object")
    _only(raw, {"kind", "id", "reason"}, where)
    kind, record_id = raw.get("kind"), raw.get("id")
    if kind not in MEMORY_KINDS:
        raise _fail("invalid_param", f"{where}: 'kind' must be fact, episode or directive")
    if not isinstance(record_id, str) or not 1 <= len(record_id) <= ID_MAX:
        raise _fail(
            "invalid_param",
            f"{where}: 'id' must be the key or id memory_recall, learn_list or memory_list gave",
        )
    out: dict[str, Any] = {"kind": kind, "id": record_id}
    reason = raw.get("reason")
    if reason is not None:
        if not isinstance(reason, str) or len(reason) > REASON_MAX:
            raise _fail("invalid_param", f"{where}: 'reason' is one line of at most {REASON_MAX}")
        reason = " ".join(reason.split())
        if reason:
            out["reason"] = reason
    return out


def clean_params(p: dict[str, Any]) -> dict[str, Any]:
    """Normalize the card's parameters, the gateway's fields included. Raises ``CardCatalogError``."""
    from kiro_crew.change_card_catalog_kinds import _fail, _member_name, _only
    from kiro_crew.memory_stores import memory_store_name_defect

    _only(p, {"to", "items", FIELD_SKIP, *GATEWAY_FIELDS})
    to = _member_name(p, "to")
    source = p.get("source")
    if not isinstance(source, str) or memory_store_name_defect(source) is not None:
        raise _fail("invalid_param", "this chat has no memory to send from")
    sender = p.get("sender", "")
    if not isinstance(sender, str):
        raise _fail("invalid_param", "'sender' is set by the gateway")
    nonce = p.get("nonce")
    if not isinstance(nonce, str) or not 16 <= len(nonce) <= 64 or not nonce.isalnum():
        raise _fail("invalid_param", "'nonce' is set by the gateway")
    raw = p.get("items")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ITEMS:
        raise _fail(
            "invalid_param",
            f"'items' holds 1-{MAX_ITEMS} memories; send a larger set on several cards",
        )
    items = [_clean_item(c, i) for i, c in enumerate(raw)]
    keys = [record_key(c["kind"], c["id"]) for c in items]
    if len(set(keys)) != len(keys):
        raise _fail("invalid_param", "each memory may appear only once")
    skip_raw = p.get(FIELD_SKIP, [])
    if not isinstance(skip_raw, list) or not all(
        isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(items) for i in skip_raw
    ):
        raise _fail("invalid_param", "'skip' lists row numbers of this card")
    out: dict[str, Any] = {
        "to": to,
        "items": items,
        "source": source,
        "sender": sender,
        "nonce": nonce,
    }
    skip = sorted(set(skip_raw))
    if skip:
        out[FIELD_SKIP] = skip
    return out


def action_id(p: dict[str, Any]) -> str:
    """The copy job's press id: one per card and set of ticks, never caller-chosen."""
    ticks = ",".join(str(i) for i in p.get(FIELD_SKIP) or [])
    digest = hashlib.sha256(f"{p['nonce']}|{ticks}".encode()).hexdigest()
    return f"send_{digest[:40]}"


def clip(text: str) -> str:
    """One row's text as the card keeps it (whole records can be large)."""
    return text if len(text) <= SHOWN_MAX else text[: SHOWN_MAX - 1] + "…"


def _shown(record: dict[str, Any]) -> str:
    return clip(str(record.get("shown") or ""))


def build_preview(
    p: dict[str, Any], snapshot: dict[str, Any], out: dict[str, Any], context: dict[str, Any]
) -> None:
    """Fill *out* (title, scope, changes, apply) for one ``memory.send`` card.

    *snapshot* is ``{"source", "target", "epoch", "records": {kind:id -> {revision,
    shown}}}`` as the reader took it; *context* carries the display names (``to_label``).
    A row whose record is gone refuses the card unless it is unticked: the agent looks
    its rows up again and proposes what is still there.
    """
    from kiro_crew.change_card_catalog_kinds import _fail

    if snapshot.get("source") != p["source"]:
        raise _fail("not_own_store", "this chat's memory changed; propose the card again")
    if snapshot.get("target") == p["source"]:
        raise _fail("same_memory_store", "a bot cannot send memories to itself")
    records = snapshot.get("records") or {}
    skip = set(p.get(FIELD_SKIP) or [])
    rows: list[dict[str, Any]] = []
    send: list[dict[str, str]] = []
    for at, item in enumerate(p["items"]):
        rec = records.get(record_key(item["kind"], item["id"]))
        if not isinstance(rec, dict) and at in skip:
            rec = {}
        elif not isinstance(rec, dict):
            raise _fail(
                "not_found",
                f"memory {item['id']} is not in this chat's memory; look it up again",
            )
        rows.append(
            {
                "field": ROW_FIELD,
                "index": at,
                "memory_kind": item["kind"],
                "action": ACTION_SEND,
                "label": item.get("reason", ""),
                "before": _shown(rec),
                "included": at not in skip,
            }
        )
        if at not in skip:
            # With the revision the person reviewed: the copy, which runs later in
            # steps, takes this record only as it is shown here.
            send.append({"kind": item["kind"], "id": item["id"], "revision": rec["revision"]})
    if not send:
        raise _fail("no_change", "every row is unticked; decline the card instead")
    to_label = str(context.get("to_label") or p["to"])
    out["title"] = f"Send {len(send)} memories to {to_label}"
    out["scope"] = {"members": [to_label], "count": 1, "only_this_member": True}
    out["changes"] = rows
    from kiro_crew.change_card_catalog_plans import step

    out["apply"] = [
        step(
            "POST",
            START_ROUTE,
            {
                "store": snapshot["target"],
                "source_store": p["source"],
                "action_id": action_id(p),
                "epoch": snapshot.get("epoch") or "",
                "items": send,
            },
        )
    ]


def undo_plan(p: dict[str, Any], start: dict[str, Any]) -> tuple[list[dict] | None, str | None]:
    """The copy job's own Undo, bound to the job the Send step started."""
    from kiro_crew.change_card_catalog_plans import step

    job_id, run, epoch, store = (start.get(k) for k in ("job_id", "run", "epoch", "store"))
    if not isinstance(job_id, str) or not isinstance(run, int) or not isinstance(store, str):
        return None, "identity_unknown"
    body = {"store": store, "job_id": job_id, "run": run, "epoch": epoch or ""}
    return [step("POST", UNDO_ROUTE, body)], None
