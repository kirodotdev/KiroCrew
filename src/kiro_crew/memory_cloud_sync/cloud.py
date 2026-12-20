"""The Kiro memory service as a sync pass calls it.

Four operations of the Kiro BFF, sent through its bounded CBOR transport using
one credential captured for the round: ``PutMemory`` (an upsert by
record id), ``DeleteMemory``, ``GetMemory`` (registry owner proof, or an item liveness check) and ``ListMemoryChanges`` (read for the ids it lists, never for content: a
pass sends memory up and takes only removals down). The BFF decides whether the
person's account and organization allow memory sync, and answers
``MemorySyncDisabledException`` when they do not.

Every failure is a :class:`CloudError` whose ``kind`` is what the pass acts on.
Upload calls keep one credential in memory only. No error carries credentials or memory text.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.apps.kiro_calls import SignedCall

#: Changes one listing page asks for: the most the API takes.
LIST_PAGE_SIZE = 1000
#: Pages one listing follows at most, so a backend that keeps answering a
#: ``nextToken`` cannot keep a pass listing forever.
MAX_LIST_PAGES = 200

#: The sign-in cannot be used: nothing more is sent until the person signs in.
KIND_SIGN_IN = "sign_in"
#: The signed request cannot be attributed to this home’s existing upload binding.
KIND_ACCOUNT_UNVERIFIED = "account_unverified"
#: Memory sync is off for the account or its organization.
KIND_DISABLED = "disabled"
#: The service refused the caller for another reason.
KIND_FORBIDDEN = "forbidden"
#: The record id was deleted, or another write of it landed at the same time.
KIND_CONFLICT = "conflict"
#: The cloud dropped the listing cursor: list again from the start.
KIND_GONE = "gone"
KIND_NOT_FOUND = "not_found"
KIND_THROTTLED = "throttled"
#: The service refused the request's shape; sending it again changes nothing.
KIND_INVALID = "invalid"
KIND_UNAVAILABLE = "unavailable"

#: Kinds after which a pass sends nothing more.
STOPPING_KINDS = frozenset(
    (
        KIND_SIGN_IN,
        KIND_ACCOUNT_UNVERIFIED,
        KIND_DISABLED,
        KIND_FORBIDDEN,
        KIND_THROTTLED,
        KIND_UNAVAILABLE,
    )
)

_SIGN_IN_CODES = frozenset(
    ("kiro_sign_in_required", "kiro_sign_in_refused", "kiro_sign_in_unavailable")
)
_KIND_BY_TYPE = {
    "MemorySyncDisabledException": KIND_DISABLED,
    "ConflictException": KIND_CONFLICT,
    "MemoryVersionGoneException": KIND_GONE,
    "ResourceNotFoundException": KIND_NOT_FOUND,
    "ThrottlingException": KIND_THROTTLED,
    "BadRequestException": KIND_INVALID,
    "ValidationException": KIND_INVALID,
}
_KIND_BY_STATUS = {
    400: KIND_INVALID,
    403: KIND_FORBIDDEN,
    404: KIND_NOT_FOUND,
    409: KIND_CONFLICT,
    410: KIND_GONE,
    429: KIND_THROTTLED,
}


class CloudError(Exception):
    """A memory operation that did not succeed. ``kind`` is one of the ``KIND_*`` values."""

    def __init__(self, operation: str, kind: str) -> None:
        super().__init__(f"{operation}: {kind}")
        self.operation = operation
        self.kind = kind


@dataclass(frozen=True)
class Listing:
    """The record ids changed since a cursor, and the cursor to list from next time.

    ``written`` are ids the cloud holds live (added or updated); ``removed`` are ids
    deleted there. ``cursor`` is ``None`` while the namespace holds nothing.
    """

    written: tuple[str, ...]
    removed: tuple[str, ...]
    cursor: str | None


@dataclass(frozen=True)
class Registration:
    """A verified owner and the revision that a subsequent registry write may update."""

    owner_binding: str
    revision: int


Call = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class UploadSession:
    """Pin the exact bearer, routing headers and destination for every upload operation."""

    def __init__(self, signed: SignedCall) -> None:
        self._signed = signed
        material = json.dumps([signed.base_url, signed.headers], sort_keys=True).encode()
        self.credential_pin = hashlib.sha256(material).hexdigest()

    @classmethod
    async def from_login(cls) -> UploadSession:
        from kiro_crew.apps.kiro_calls import KIRO_UPSTREAM, KiroCallError

        try:
            return cls(await KIRO_UPSTREAM.sign())
        except KiroCallError as exc:
            raise CloudError("UploadLogin", _kind_of(exc)) from None

    async def call(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        from kiro_crew.apps import kiro_calls

        if operation not in ("GetMemory", "PutMemory", "DeleteMemory", "ListMemoryChanges"):
            raise ValueError("unknown upload operation")
        # Check the vault again, but send with the captured credential. A login
        # between the check and the POST cannot redirect this payload to its account.
        if await kiro_calls.KIRO_UPSTREAM.sign() != self._signed:
            raise CloudError(operation, KIND_ACCOUNT_UNVERIFIED)
        return await kiro_calls.call_kiro_as_crew(operation, payload, signed=self._signed)


def _kind_of(exc: Exception) -> str:
    """What a failed call means for the pass. Anything unrecognised is ``unavailable``."""
    code = getattr(exc, "code", "")
    if code in _SIGN_IN_CODES:
        return KIND_SIGN_IN
    upstream = getattr(exc, "upstream", None)
    if code != "kiro_operation_failed" or not isinstance(upstream, dict):
        return KIND_INVALID if code == "invalid_json" else KIND_UNAVAILABLE
    by_type = _KIND_BY_TYPE.get(str(upstream.get("type") or ""))
    if by_type is not None:
        return by_type
    status = upstream.get("status")
    return _KIND_BY_STATUS.get(status if isinstance(status, int) else 0, KIND_UNAVAILABLE)


class CloudMemory:
    """The memory operations of one namespace. *call* is the BFF call; tests pass a fake."""

    def __init__(self, namespace: str, call: Call) -> None:
        self.namespace = namespace
        self._call = call

    async def _send(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        from kiro_crew.apps.kiro_calls import KiroCallError

        try:
            answer = await self._call(operation, payload)
        except KiroCallError as exc:
            # The kind only: an upstream message can echo what was sent.
            raise CloudError(operation, _kind_of(exc)) from None
        if not isinstance(answer, dict):
            raise CloudError(operation, KIND_UNAVAILABLE)
        return answer

    async def put(self, payload: dict[str, Any]) -> None:
        """Write one record (:func:`.records.put_input`). ``conflict`` when its id is not writable."""
        await self._send("PutMemory", payload)

    async def delete(self, record_id: str) -> None:
        """Delete one record. A record the cloud does not hold is already deleted."""
        try:
            await self._send("DeleteMemory", {"namespace": self.namespace, "memoryId": record_id})
        except CloudError as exc:
            if exc.kind != KIND_NOT_FOUND:
                raise

    async def is_live(self, record_id: str) -> bool:
        """Whether the cloud holds *record_id* as a live record (not deleted, not missing)."""
        try:
            await self._send("GetMemory", {"namespace": self.namespace, "memoryId": record_id})
        except CloudError as exc:
            if exc.kind == KIND_NOT_FOUND:
                return False
            raise
        return True

    async def registration(self, instance_id: str) -> Registration:
        """Read the server's owner proof from this exact live registry entry, or stop."""
        from kiro_crew.memory_cloud_sync import records

        if self.namespace != records.INSTANCES_NAMESPACE or not records.is_instance_id(instance_id):
            raise ValueError("an owner binding requires an instance id in the registry namespace")
        try:
            answer = await self._send(
                "GetMemory", {"namespace": self.namespace, "memoryId": instance_id}
            )
        except CloudError as exc:
            if exc.kind == KIND_NOT_FOUND:
                raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED) from None
            raise
        entry = answer.get("memory")
        meta = entry.get("metadata") if isinstance(entry, dict) else None
        if (
            not isinstance(entry, dict)
            or entry.get("namespace") != self.namespace
            or entry.get("memoryId") != instance_id
            or entry.get("status") != "active"
            or type(revision := entry.get("revision")) is not int
            or revision <= 0
            or not isinstance(meta, dict)
            or meta.get(records.META_FORMAT) != records.FORMAT_VERSION
            or meta.get(records.META_KIND) != records.INSTANCE_KIND
            or meta.get("crew.namespace") != records.namespace_for_instance(instance_id)
            or not records.is_owner_binding(binding := meta.get(records.META_OWNER_BINDING))
        ):
            raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
        return Registration(binding, revision)

    async def list_changes(self, cursor: str | None) -> Listing:
        """Every change after *cursor*; the whole namespace, as writes only, when it is ``None``.

        Raises ``gone`` when the cloud does not keep *cursor* (it answers a pruned,
        unknown or unreadable cursor alike); the caller lists again without one.
        """
        written: list[str] = []
        removed: list[str] = []
        token: str | None = None
        target: str | None = None
        for _page in range(MAX_LIST_PAGES):
            payload: dict[str, Any] = {"namespace": self.namespace, "maxResults": LIST_PAGE_SIZE}
            if cursor:
                payload["from"] = cursor
            if token:
                payload["nextToken"] = token
            try:
                answer = await self._send("ListMemoryChanges", payload)
            except CloudError as exc:
                if exc.kind == KIND_NOT_FOUND and not cursor and token is None:
                    # The cloud makes a namespace's first version with its first write.
                    return Listing((), (), None)
                if cursor and exc.kind in (KIND_NOT_FOUND, KIND_INVALID, KIND_GONE):
                    raise CloudError("ListMemoryChanges", KIND_GONE) from None
                raise
            listed = answer.get("changes")
            to = answer.get("to")
            if not isinstance(listed, list) or not isinstance(to, str) or not to:
                raise CloudError("ListMemoryChanges", KIND_UNAVAILABLE)
            target = to
            for raw in listed:
                record_id = raw.get("memoryId") if isinstance(raw, dict) else None
                if not isinstance(record_id, str) or not record_id:
                    continue
                (removed if raw.get("type") == "REMOVE" else written).append(record_id)
            token = answer.get("nextToken") if isinstance(answer.get("nextToken"), str) else None
            if not token:
                return Listing(tuple(written), tuple(removed), target)
        raise CloudError("ListMemoryChanges", KIND_UNAVAILABLE)
