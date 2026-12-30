"""The Kiro memory service as a sync pass calls it.

Four operations of the Kiro BFF, sent through its bounded CBOR transport as the
one sign-in identity pinned for the round: ``PutMemory`` (an upsert by
record id), ``DeleteMemory``, ``GetMemory`` (registry owner proof, or an item liveness check) and ``ListMemoryChanges`` (read for the ids it lists, never for content: a
pass sends memory up and only notes which records were removed). The BFF decides whether the
person's account and organization allow memory sync, and answers
``MemorySyncDisabledException`` when they do not.

**Which sign-in a round is.** :func:`identity_pin` is the one definition: the
vault's sign-in generation, the endpoint, and the headers that name the identity
provider, the profile and the token type. The access token is no part of it. A
sign-in renews its token many times and stays the same identity; a new sign-in, a
profile choice, another provider or another endpoint is a different one.

**This Crew's own controls.** :func:`still_allowed` asks them (:mod:`.control`) before
each request is sent, not only when a round or a load begins: once the owner turns
sync off, or a policy forbids it, the next request is not sent (:class:`SyncRefused`).
An erase the owner asked for (:mod:`.erase`) asks the policy alone, the same way.

Every failure is a :class:`CloudError` whose ``kind`` is what the pass acts on.
An upload session holds no credential. No error carries credentials or memory text.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.memory_cloud_sync import control, records

if TYPE_CHECKING:
    from kiro_crew.apps.kiro_calls import SignedCall

#: The name a refused round is written under in the security event log.
AUDIT_ROUND = "memory_cloud_sync_round"

#: Changes one listing page asks for: the most the API takes.
LIST_PAGE_SIZE = 1000
#: Page budget for live listings and for change pages that return no IDs.
MAX_LIST_PAGES = 200
MAX_PAGE_TOKEN_CHARS = 4096
# Count both writes and removals, including duplicates, before retaining a page.
MAX_LIST_IDS = 200_000
#: Records one ``ListMemories`` page asks for: the most the API takes.
MEMORIES_PAGE_SIZE = 100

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
#: The reply was larger than the transport reads. A listing asks again for fewer.
KIND_TOO_LARGE = "reply_too_large"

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


class SyncRefused(CloudError):
    """A request this Crew's own controls stopped before it was sent.

    ``kind`` is the answer of :func:`.control.refusal`, the one a round or a load
    refused at its start reports.
    """


async def still_allowed(operation: str, *, audit_tool: str = "") -> None:
    """Ask this Crew's own controls before *operation* is sent; raise when they refuse.

    Every request of this feature passes here first: an upload session's call, and
    each request of a restore. The setting and the policy are read again each time,
    so turning sync off stops a round or a load at its next request.
    """
    refused = await asyncio.to_thread(control.refusal, audit_tool=audit_tool)
    if refused:
        raise SyncRefused(operation, refused)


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


#: The signed headers that name who a call is sent as: the identity provider, the
#: profile and the token type. ``Authorization`` carries the credential and is left out.
IDENTITY_HEADERS = ("X-Kiro-Idp", "X-Kiro-Profile-Arn", "TokenType")


def identity_pin(signed: SignedCall, sign_in: str) -> str:
    """The fingerprint of the sign-in identity *signed* was made for.

    *sign_in* is the vault's sign-in generation, which every completed sign-in and
    profile choice moves and a token renewal leaves alone. Two accounts of one kind
    can share a profile and a provider, so the generation is what tells them apart;
    the endpoint and :data:`IDENTITY_HEADERS` bind where the call goes and as whom.
    Nothing here is read from the access token, so the pin of one sign-in is the
    same before and after its token is renewed.
    """
    headers = {name.lower(): value for name, value in signed.headers.items()}
    named = [headers.get(name.lower(), "") for name in IDENTITY_HEADERS]
    material = json.dumps([sign_in, signed.base_url, named]).encode()
    return hashlib.sha256(material).hexdigest()


def stored_sign_in() -> str:
    """The vault's sign-in generation, ``""`` when it stores no sign-in. Blocking file I/O.

    Read under the vault's sign-out lock. A sign-in holds that lock from the moment
    it moves the generation until its credential is saved, so a read made here never
    pairs one sign-in's generation with the credential of the one before it. Raises
    ``unavailable`` when the lock cannot be taken.
    """
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.store import TokenStoreError

    store = default_token_store()
    read: list[str] = []

    def generation() -> None:
        if store.resolve() is not None:
            read.append(store.signin_generation())

    try:
        store.with_signout_lock(generation)
    except TokenStoreError:
        raise CloudError("UploadLogin", KIND_UNAVAILABLE) from None
    return read[0] if read else ""


async def _sign(operation: str) -> tuple[SignedCall, str]:
    """A call signed with the stored credential, and the sign-in generation it belongs to.

    The generation is read before and after signing. Equal readings mean no sign-in
    completed in between, so the credential is that generation's own.
    """
    from kiro_crew.apps import kiro_calls

    sign_in = await asyncio.to_thread(stored_sign_in)
    if not sign_in:
        raise CloudError(operation, KIND_SIGN_IN)
    signed = await kiro_calls.KIRO_UPSTREAM.sign()
    if await asyncio.to_thread(stored_sign_in) != sign_in:
        raise CloudError(operation, KIND_ACCOUNT_UNVERIFIED)
    return signed, sign_in


class UploadSession:
    """Pin one sign-in identity and its destination for every upload operation."""

    #: The operations a session of this kind sends.
    operations = frozenset(("GetMemory", "PutMemory", "DeleteMemory", "ListMemoryChanges"))

    def __init__(self, signed: SignedCall, sign_in: str) -> None:
        self.credential_pin = identity_pin(signed, sign_in)

    async def allowed(self, operation: str) -> None:
        """Ask this Crew's own controls before *operation* is sent; raise when they refuse."""
        await still_allowed(operation, audit_tool=AUDIT_ROUND)

    @classmethod
    async def from_login(cls) -> UploadSession:
        from kiro_crew.apps.kiro_calls import KiroCallError

        try:
            return cls(*await _sign("UploadLogin"))
        except KiroCallError as exc:
            raise CloudError("UploadLogin", _kind_of(exc)) from None

    async def call(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        from kiro_crew.apps import kiro_calls

        if operation not in self.operations:
            raise ValueError("unknown upload operation")
        await self.allowed(operation)
        # Sign again for every request: a long pass outlives an access token, and a
        # renewed token of the pinned identity is the one the service accepts. The
        # request is sent with exactly the call that was compared, so a sign-in that
        # lands between the comparison and the POST cannot take this payload.
        signed, sign_in = await _sign(operation)
        if identity_pin(signed, sign_in) != self.credential_pin:
            raise CloudError(operation, KIND_ACCOUNT_UNVERIFIED)
        return await kiro_calls.call_kiro_as_crew(operation, payload, signed=signed)


def _kind_of(exc: Exception) -> str:
    """What a failed call means for the pass. Anything unrecognised is ``unavailable``."""
    from kiro_crew.apps.kiro_calls import ReplyTooLarge

    if isinstance(exc, ReplyTooLarge):
        return KIND_TOO_LARGE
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


async def memory_pages(
    send: Call, namespace: str, *, slots: int
) -> AsyncGenerator[list[Any], None]:
    """Each ``ListMemories`` page of *namespace*, in order, until the listing ends.

    *send* is the caller's request, which raises :class:`CloudError`. A reply larger
    than the transport reads (:data:`KIND_TOO_LARGE`) is asked for again at the same
    cursor with half as many records, down to one; the smaller size is kept for the
    rest of the listing. A page is handed over only after its records and its
    ``nextToken`` were checked, so a caller never acts on a page the listing refuses.

    *slots* bounds the listing, so a service that keeps answering a ``nextToken``
    is not followed forever: each page spends the number of records it asked for,
    and a listing that has not ended when they are spent raises ``unavailable``.
    A caller that has read enough stops iterating.
    """
    size = MEMORIES_PAGE_SIZE
    payload: dict[str, Any] = {"namespace": namespace, "maxResults": size}
    tokens: set[str] = set()
    while slots > 0:
        try:
            page = await send("ListMemories", payload)
        except CloudError as exc:
            if exc.kind != KIND_TOO_LARGE or size <= 1:
                raise
            size = max(1, size // 2)
            payload["maxResults"] = size
            continue
        slots -= size
        rows = page.get("memories") if isinstance(page, dict) else None
        if not isinstance(rows, list) or len(rows) > size:
            raise CloudError("ListMemories", KIND_INVALID)
        last = "nextToken" not in page
        token = "" if last else page["nextToken"]
        if not last and (
            not isinstance(token, str)
            or not 0 < len(token) <= MAX_PAGE_TOKEN_CHARS
            or token in tokens
        ):
            raise CloudError("ListMemories", KIND_INVALID)
        yield rows
        if last:
            return
        tokens.add(token)
        payload["nextToken"] = token
    raise CloudError("ListMemories", KIND_UNAVAILABLE)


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
        token_digests: set[bytes] = set()
        empty_pages = 0
        size = LIST_PAGE_SIZE
        while True:
            payload: dict[str, Any] = {"namespace": self.namespace, "maxResults": size}
            if cursor:
                payload["from"] = cursor
            if token:
                payload["nextToken"] = token
            try:
                while True:
                    try:
                        answer = await self._send("ListMemoryChanges", payload)
                        break
                    except CloudError as exc:
                        if exc.kind != KIND_TOO_LARGE or size <= 1:
                            raise
                        size = max(1, size // 2)
                        payload["maxResults"] = size
            except CloudError as exc:
                if exc.kind == KIND_NOT_FOUND and not cursor and token is None:
                    # The cloud makes a namespace's first version with its first write.
                    return Listing((), (), None)
                if cursor and exc.kind in (KIND_NOT_FOUND, KIND_INVALID, KIND_GONE):
                    raise CloudError("ListMemoryChanges", KIND_GONE) from None
                raise
            listed = answer.get("changes")
            to = answer.get("to")
            if (
                not isinstance(listed, list)
                or len(listed) > size
                or len(written) + len(removed) + len(listed) > MAX_LIST_IDS
                or not isinstance(to, str)
                or not to
            ):
                raise CloudError("ListMemoryChanges", KIND_UNAVAILABLE)
            for raw in listed:
                record_id = raw.get("memoryId") if isinstance(raw, dict) else None
                if not records.is_remote_id(record_id):
                    raise CloudError("ListMemoryChanges", KIND_UNAVAILABLE)
                (removed if raw.get("type") == "REMOVE" else written).append(record_id)
            if "nextToken" not in answer:
                return Listing(tuple(written), tuple(removed), to)
            token = answer["nextToken"]
            if not isinstance(token, str) or not 0 < len(token) <= MAX_PAGE_TOKEN_CHARS:
                raise CloudError("ListMemoryChanges", KIND_UNAVAILABLE)
            # Retain a fixed-size fingerprint per continuation, not the full token.
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            if digest in token_digests:
                raise CloudError("ListMemoryChanges", KIND_UNAVAILABLE)
            token_digests.add(digest)
            if not listed:
                empty_pages += 1
                if empty_pages >= MAX_LIST_PAGES:
                    raise CloudError("ListMemoryChanges", KIND_UNAVAILABLE)
