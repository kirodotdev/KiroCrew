"""Stand-ins for the memory cloud sync tests: the Kiro memory service and an instance's memory.

:class:`FakeBff` answers the four BFF operations a pass sends, with the service's own
rules: a put is an upsert by ``clientToken``, a deleted id is never taken again
(``ConflictException``), a listing without ``from`` is every live record as an ``ADD``
with no removal, a listing from a cursor is the writes and removals since, and a
namespace nobody wrote to answers ``ResourceNotFoundException``.

:class:`FakeInstance` is an instance's memory as
:class:`kiro_crew.memory_cloud_sync.local.LocalMemory` sees it: items by store, each
with an id that is its key (a lesson, a fact) or minted (an episode).
"""

from __future__ import annotations

import hashlib
from typing import Any

from kiro_crew.apps.kiro_calls import KiroCallError
from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync.local import LocalItem
from kiro_crew.memory_provider.contract import MemoryItem, NewItem


def bff_error(status: int, kind: str) -> KiroCallError:
    """The error the BFF call raises for an upstream answer of *status* and *kind*."""
    return KiroCallError(
        502,
        "kiro_operation_failed",
        "refused",
        upstream={"status": status, "type": kind, "message": "refused"},
    )


class FakeBff:
    """One account's memory namespaces. ``calls`` lists every ``(operation, memory id)`` sent."""

    def __init__(self, *, owner_binding: str | None = "1" * 64) -> None:
        self.owner_binding = owner_binding
        self.records: dict[str, dict[str, dict[str, Any]]] = {}
        self.log: dict[str, list[tuple[str, str]]] = {}
        self.calls: list[tuple[str, str]] = []
        self.clock = 1_000_000.0
        #: Raise this for the next call of the operation it is keyed by, once.
        self.fail_next: dict[str, KiroCallError] = {}
        #: Cursors the service dropped.
        self.pruned: set[str] = set()

    def live(self, namespace: str) -> dict[str, dict[str, Any]]:
        return {
            rid: rec["entry"]
            for rid, rec in self.records.get(namespace, {}).items()
            if not rec["retired"]
        }

    def contents(self, namespace: str) -> list[str]:
        return sorted(entry["content"] for entry in self.live(namespace).values())

    def user_deletes(self, namespace: str, content: str) -> str:
        """Delete the record holding *content*, as the person does in Kiro Files; its id."""
        (rid,) = [rid for rid, e in self.live(namespace).items() if e["content"] == content]
        self.records[namespace][rid]["retired"] = True
        self.log[namespace].append(("remove", rid))
        return rid

    async def __call__(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        namespace = payload["namespace"]
        self.calls.append((operation, payload.get("clientToken") or payload.get("memoryId") or ""))
        pending = self.fail_next.pop(operation, None)
        if pending is not None:
            raise pending
        self.clock += 1.0
        held = self.records.setdefault(namespace, {})
        log = self.log.setdefault(namespace, [])
        if operation == "PutMemory":
            rid = payload["clientToken"]
            existing = held.get(rid)
            revision = existing["entry"]["revision"] if existing else 0
            if payload.get("expectedRevision", revision) != revision or (
                existing and existing["retired"]
            ):
                raise bff_error(409, "ConflictException")
            entry = {
                "memoryId": rid,
                "namespace": namespace,
                "status": "active",
                "content": payload["content"],
                "title": payload.get("title", ""),
                "scopes": list(payload.get("scopes", [])),
                "metadata": dict(payload.get("metadata", {})),
                "memoryType": payload.get("memoryType", "SEMANTIC"),
                "createdAt": existing["entry"]["createdAt"] if existing else self.clock * 1000,
                "updatedAt": self.clock * 1000,
                "revision": revision + 1,
            }
            entry["metadata"].pop(records.META_OWNER_BINDING, None)
            held[rid] = {"entry": entry, "retired": False}
            log.append(("write", rid))
            return {"memoryId": rid, "revision": entry["revision"]}
        if operation == "DeleteMemory":
            existing = held.get(payload["memoryId"])
            if existing is not None and not existing["retired"]:
                existing["retired"] = True
                log.append(("remove", payload["memoryId"]))
            return {}
        if operation == "GetMemory":
            existing = held.get(payload["memoryId"])
            if existing is None or existing["retired"]:
                raise bff_error(404, "ResourceNotFoundException")
            entry = existing["entry"]
            if namespace == records.INSTANCES_NAMESPACE and self.owner_binding is not None:
                entry = {
                    **entry,
                    "metadata": {
                        **entry["metadata"],
                        records.META_OWNER_BINDING: self.owner_binding,
                    },
                }
            return {"memory": entry}
        assert operation == "ListMemoryChanges", operation
        start = payload.get("from")
        if not log:
            raise bff_error(404, "ResourceNotFoundException")
        if start in self.pruned:
            raise bff_error(410, "MemoryVersionGoneException")
        to = f"v{len(log)}"
        if start is None:
            changes = [
                {"type": "ADD", "memoryId": rid, "changedAt": 1, "memory": rec["entry"]}
                for rid, rec in held.items()
                if not rec["retired"]
            ]
            return {"namespace": namespace, "to": to, "changes": changes}
        since = log[int(start[1:]) :]
        written = list(dict.fromkeys(r for op, r in since if op == "write"))
        removed = list(dict.fromkeys(r for op, r in since if op == "remove"))
        changes = [
            {"type": "UPDATE", "memoryId": rid, "changedAt": 1, "memory": held[rid]["entry"]}
            for rid in written
            if not held[rid]["retired"]
        ]
        changes += [{"type": "REMOVE", "memoryId": rid, "changedAt": 1} for rid in removed]
        return {"namespace": namespace, "from": start, "to": to, "changes": changes}


def fake_login(monkeypatch, bff: FakeBff, *, pin: str = "a" * 64):
    """A newly captured upload session, without reading or refreshing the host vault."""
    from types import SimpleNamespace

    from kiro_crew.memory_cloud_sync.cloud import UploadSession

    session = SimpleNamespace(credential_pin=pin, call=bff)

    async def capture():
        return session

    monkeypatch.setattr(UploadSession, "from_login", capture)
    return session


def _item_id(item: NewItem, minted: str) -> str:
    if item.kind in ("preference", "fact"):
        return f"fact:{item.title}"
    if item.kind in ("rule", "finding"):
        return "lesson:lesson." + hashlib.sha256(item.text.encode()).hexdigest()[:12]
    if item.kind == "document":
        return f"doc:{item.title}"
    return f"episode:{minted}"


class FakeInstance:
    """One instance's memory. ``name`` seeds the ids it mints for episodes."""

    def __init__(self, name: str = "a") -> None:
        self.name = name
        self.held: dict[str, LocalItem] = {}
        self.tombstones: set[str] = set()
        self.excluded: set[str] = set()
        self.clock = 2_000_000.0
        self._minted = 0
        #: Refuse every delete a pass asks for (a Markdown document has none).
        self.keep_all = False

    def save(self, item: NewItem, store: str = "global", *, value: str = "") -> LocalItem:
        """Save *item* in *store* as Crew does on this machine; an equal id is replaced."""
        self._minted += 1
        self.clock += 1.0
        stored = MemoryItem(
            id=_item_id(item, f"{self.name}-{self._minted}"),
            kind=item.kind,
            text=item.text,
            title=item.title,
            scopes=tuple(item.scopes),
            meta=dict(item.meta),
            created_at=self.clock,
            updated_at=self.clock,
        )
        entry = LocalItem(store, stored, value)
        self.tombstones.discard(entry.local_id)
        self.held[entry.local_id] = entry
        return entry

    def forget(self, entry: LocalItem) -> None:
        """Remove the item as Crew itself does (a replaced lesson, an owner's delete)."""
        del self.held[entry.local_id]
        if entry.item.id.startswith(("fact:", "lesson:lesson.", "episode:")):
            self.tombstones.add(entry.local_id)

    def texts(self, store: str | None = None) -> list[str]:
        return sorted(e.item.text for e in self.held.values() if store in (None, e.store))

    async def items(self) -> list[LocalItem]:
        return [entry for entry in self.held.values() if entry.store not in self.excluded]

    async def confirmed_deletions(self, missing: set[str]) -> set[str]:
        return {
            local_id
            for local_id in self.tombstones & missing
            if local_id.partition("|")[0] not in self.excluded
        }

    async def delete(self, entry: LocalItem) -> bool:
        if self.keep_all or entry.store in self.excluded or entry.local_id not in self.held:
            return False
        self.forget(entry)
        return True
