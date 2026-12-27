"""A Crew instance's cloud partitions, and an item as the cloud record that carries it.

**Partitions.** Each Crew instance (one data home) syncs to its own namespace of the
signed-in person's account, ``CREW-<instance id>``, so two instances of one account
never mix their memory. Every store of the instance shares that namespace; a record
names its store (``global``, or ``member:<member id>`` for a crewmate's private
store). The namespace ``CREW-INSTANCES`` holds one record per instance: the list a
reader picks an instance from. Kiro's own agents keep their memory in another
namespace, so they do not read these records.

**Record.** The item's text is the record's content. Its kind, its store, the id it
has in that store, its reserved ``crew.*`` meta, its stored value and its own
timestamps ride in the record's metadata, so a reader can rebuild the item as the
store held it. A record that does not carry :data:`META_FORMAT` was not written by
this module.

**Id.** A record's id is derived from the store, the item's id in it and a
generation. The cloud never takes a deleted id again, so an item saved again after a
delete is sent under the next generation.

**Which items.** :mod:`.kinds` says which kinds of item a record may carry: the ones
a delete in Kiro Files can be applied to here and a restore can rebuild.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from typing import Any, TypeGuard

from kiro_crew.memory_cloud_sync import kinds
from kiro_crew.memory_provider.contract import MemoryItem, NewItem, was_cut

#: The provider kinds a record can carry (:data:`.kinds.SENT_ITEM_KINDS`).
SYNC_KINDS: frozenset[str] = kinds.SENT_ITEM_KINDS

INSTANCES_NAMESPACE = "CREW-INSTANCES"
INSTANCE_NAMESPACE_PREFIX = "CREW-"
GLOBAL_STORE = "global"
MEMBER_STORE_PREFIX = "member:"

#: Record metadata this module writes beside the item's own meta.
META_OWNER_BINDING = "kms.crewOwnerBinding"  # Read-only on a registry GetMemory.
META_FORMAT = "crew.sync"
META_KIND = "crew.kind"
META_STORE = "crew.store"
META_ITEM_ID = "crew.id"
META_VALUE = "crew.value"
META_CREATED_AT = "crew.created_at"
META_UPDATED_AT = "crew.updated_at"
FORMAT_VERSION = "1"
#: ``crew.kind`` of an instance record.
INSTANCE_KIND = "instance"
_OWN_META = (
    META_FORMAT,
    META_KIND,
    META_STORE,
    META_ITEM_ID,
    META_VALUE,
    META_CREATED_AT,
    META_UPDATED_AT,
)

#: The cloud's bounds on one record (the BFF's memory model).
MAX_CONTENT_CHARS = 65_536
MAX_TITLE_CHARS = 4_096
MAX_META_PAIRS = 50
MAX_META_KEY_CHARS = 256
MAX_META_VALUE_CHARS = 4_096
MAX_SCOPES = 50
MAX_SCOPE_CHARS = 256

_INSTANCE_ID = re.compile(r"^[0-9a-f]{32}$")
_MEMBER_ID = re.compile(r"^[A-Za-z0-9-]{1,200}$")
_REMOTE_ID = re.compile(r"^crew-[0-9a-f]{40}-([0-9]{1,6})$")
#: The item fields a person can change. Ids, times and provenance are left out, so
#: a copy that differs only in those is the same memory.
_CONTENT_META = (
    "negative",
    "crew.category",
    "crew.value_json",
    "crew.tags",
    "crew.importance",
    "crew.episode",
    "crew.record_meta",
    "crew.facets",
    "crew.source",
    "crew.confidence",
)


class Unsendable(Exception):
    """An item the cloud's bounds do not take. ``reason`` names the bound."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_instance_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _INSTANCE_ID.fullmatch(value) is not None


def is_owner_binding(value: object) -> TypeGuard[str]:
    """The opaque SHA-256 digest KMS returns for a registration's tenant and owner."""
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def namespace_for_instance(instance_id: str) -> str:
    """The namespace that holds the memory of the instance *instance_id*."""
    if not is_instance_id(instance_id):
        raise ValueError("an instance id is 32 lower-case hex digits")
    return INSTANCE_NAMESPACE_PREFIX + instance_id


def store_label(store: str, owner_member_id: str, memory_version: int) -> str | None:
    """How a record names *store*, or ``None`` for a store a pass does not send.

    *store* is ``""`` for the global store. A named store is sent only when it is a
    crewmate's private store with a member id a label can spell; the store's
    directory name is minted per machine and is never sent.
    """
    if not store:
        return GLOBAL_STORE
    if memory_version != 2 or not _MEMBER_ID.fullmatch(owner_member_id or ""):
        return None
    return MEMBER_STORE_PREFIX + owner_member_id


def remote_id(store: str, item_id: str, generation: int) -> str:
    """The record id of the item *item_id* of the store labelled *store*, in its *generation*."""
    digest = hashlib.sha256(f"{store}\0{item_id}".encode("utf-8")).hexdigest()[:40]
    return f"crew-{digest}-{generation}"


def is_remote_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and len(value) <= 52 and _REMOTE_ID.fullmatch(value) is not None


def generation_of(record_id: str) -> int:
    """The generation *record_id* spells, 0 for an id of another shape."""
    match = _REMOTE_ID.fullmatch(record_id)
    return int(match.group(1)) if match else 0


def fingerprint(item: MemoryItem | NewItem, value: str = "") -> str:
    """A digest of what a person can change about *item*; *value* is its stored value."""
    content = [
        item.kind,
        item.text,
        sorted(item.scopes),
        item.title or "",
        [item.meta.get(key) or "" for key in _CONTENT_META],
        value,
    ]
    if item.kind in ("fact", "preference") and item.meta.get("crew.value_json") == "1":
        # Re-send structured facts once, even if their old projection was already uploaded.
        content.append("native-fact-projection-v2")
    body = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _iso(stamp: float | None) -> str:
    from datetime import datetime, timezone

    if stamp is None:
        return ""
    try:
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def outbound(item: MemoryItem, value: str = "") -> NewItem:
    """*item* as it leaves the machine: credentials and exfiltration URLs redacted.

    A background pass sends every saved item, whoever wrote it, so each one gets the
    redaction Crew applies to memory a model wrote before it goes to a provider. The
    stored *value* and the row's own timestamps travel in the meta, so they are
    redacted with it.
    """
    from kiro_crew.memory_provider.migration import redact_model_written

    meta = {k: v for k, v in item.meta.items() if k not in _OWN_META}
    if value:
        meta[META_VALUE] = value
    for key, stamp in ((META_CREATED_AT, item.created_at), (META_UPDATED_AT, item.updated_at)):
        text = _iso(stamp)
        if text:
            meta[key] = text
    clean = redact_model_written(
        NewItem(
            kind=item.kind,
            text=item.text,
            title=item.title,
            scopes=tuple(item.scopes),
            meta=meta,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )
    )
    if item.kind in ("fact", "preference") and meta.get("crew.value_json") == "1" and value:
        from kiro_crew.memory_provider.builtin import _fact_item

        # Both copies use the scrubbed native value. Respect the provider's cut marker.
        projection = _fact_item({"value_json": clean.meta[META_VALUE]})
        clean = replace(clean, text=projection.text)
    return clean


def put_input(
    namespace: str, record_id: str, store: str, item_id: str, item: NewItem
) -> dict[str, Any]:
    """The ``PutMemory`` input that carries *item* (as :func:`outbound` made it).

    Raises :class:`Unsendable` for an item of a kind that is not sent
    (:attr:`.kinds.Kind.sent`), for one without the meta its kind needs to be restored,
    for one whose id the outbound redaction would change (a credential in a fact key),
    for one past the cloud's bounds (it is never cut), and for one a restore's decoder
    would refuse (``unrestorable``), whatever its kind.
    """
    kind = kinds.classify(item.kind, item_id)
    if kind is None or not kind.sent:
        # Sent, it could not be deleted here from Kiro Files, or would make a restore
        # refuse the whole snapshot.
        raise Unsendable("unsupported_kind")
    if not kind.needs <= item.meta.keys():
        raise Unsendable("unrestorable")
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    if _redact_memory_field(item_id) != item_id:
        # The id travels in the metadata as written and names the item for a restore,
        # so it is neither sent holding a credential nor renamed: the item stays here.
        raise Unsendable("credential_in_id")
    if was_cut(item.text):
        # Read past its kind's cap and shortened: a short copy is never sent as the item.
        raise Unsendable("too_long")
    if not item.text.strip() or len(item.text) > MAX_CONTENT_CHARS:
        raise Unsendable("text_length")
    if item.title and len(item.title) > MAX_TITLE_CHARS:
        raise Unsendable("title_length")
    if len(item.scopes) > MAX_SCOPES or any(
        not scope or len(scope) > MAX_SCOPE_CHARS for scope in item.scopes
    ):
        raise Unsendable("scopes")
    metadata = dict(item.meta)
    metadata.pop(META_OWNER_BINDING, None)
    metadata.update(
        {
            META_FORMAT: FORMAT_VERSION,
            META_KIND: item.kind,
            META_STORE: store,
            META_ITEM_ID: item_id,
        }
    )
    if len(metadata) > MAX_META_PAIRS or any(
        not key or len(key) > MAX_META_KEY_CHARS or len(value) > MAX_META_VALUE_CHARS
        for key, value in metadata.items()
    ):
        raise Unsendable("meta")
    payload: dict[str, Any] = {
        "namespace": namespace,
        "clientToken": record_id,
        "content": item.text,
        "memoryType": "USER_PREFERENCE" if item.kind == "preference" else "SEMANTIC",
        "metadata": metadata,
    }
    if item.title:
        payload["title"] = item.title
    if item.scopes:
        payload["scopes"] = list(item.scopes)
    if item.created_at is not None and item.created_at > 0:
        payload["createdAt"] = int(item.created_at * 1000)
    from kiro_crew.memory_cloud_sync.restore_stores import validate_restorable

    # Every kind: a restore refuses the whole snapshot over one row it cannot rebuild.
    validate_restorable(payload)
    return payload


def instance_input(
    instance_id: str, name: str, *, host: str, version: str, synced_at: float
) -> dict[str, Any]:
    """The ``PutMemory`` input of the instance record: one per instance, in :data:`INSTANCES_NAMESPACE`."""
    label = (name or host or instance_id)[:200]
    return {
        "namespace": INSTANCES_NAMESPACE,
        "clientToken": instance_id,
        "content": label,
        "title": label,
        "memoryType": "SEMANTIC",
        "metadata": {
            META_FORMAT: FORMAT_VERSION,
            META_KIND: INSTANCE_KIND,
            "crew.namespace": namespace_for_instance(instance_id),
            "crew.host": host[:200],
            "crew.version": version[:64],
            "crew.synced_at": str(int(synced_at)),
        },
    }
