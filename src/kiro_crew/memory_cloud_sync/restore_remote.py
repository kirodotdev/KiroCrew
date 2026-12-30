"""Read one owner's Crew restore catalog, snapshot and version with one pinned Kiro login.

All public operations are async. Download into disposable staging: on *any* error the caller
must discard it. The snapshot reader validates its header, instance id and records, then calls
``verify_unchanged`` with the header version and staged record revisions immediately before install.
No operation registers an instance, initializes a namespace, or updates local sync state.

No coroutine here writes a file. A download hands each chunk to the caller's :data:`Sink`
and waits for it, so where and on which thread the bytes land is the caller's decision, and
a slow disk slows the download instead of filling memory.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import aclosing
from typing import Any, BinaryIO, TypeGuard

import aiohttp

from kiro_crew import __version__
from kiro_crew.apps import kiro_calls
from kiro_crew.http_proxy import resolve_proxy
from kiro_crew.memory_cloud_sync import cloud, control, records
from kiro_crew.memory_cloud_sync.instance import MAX_NAME_CHARS
from kiro_crew.memory_cloud_sync.restore_snapshot import MAX_ROWS, MAX_SNAPSHOT_BYTES

# The Files CLI's production API edge serves IAD. There is no verified Files edge for the
# other BFF regions. Never fall back to IAD, even for a sign-in the BFF itself would accept.
_FILES_ORIGINS = {"us-east-1": "https://kirokura.kiro.dev"}
_SNAPSHOT_PATH_PREFIX = "/v1/me/crew-memory-snapshots/"
_SNAPSHOT_MEDIA = "application/x-ndjson"
_PAGE_SIZE = cloud.MEMORIES_PAGE_SIZE  # also the ListMemoryChanges minimum.
#: Record slots the catalog's listing spends at most (:func:`.cloud.memory_pages`).
_CATALOG_SLOTS = cloud.MAX_LIST_PAGES * _PAGE_SIZE
#: Registrations whose namespace the catalog asks about at one time.
_CATALOG_CHECKS = 4
_MAX_VERSION = 64
_MAX_SESSION_BYTES = 64 * 1024
_CHUNK_BYTES = 64 * 1024
_FILES_TIMEOUT = aiohttp.ClientTimeout(total=120, connect=10, sock_read=30)
_CLIENT = f"kirocrew/{__version__}"

#: Where a response body goes, one chunk at a time. The reader awaits each call before
#: it reads the next chunk from the network. Raises ``OSError`` when a chunk cannot be kept.
Sink = Callable[[bytes], Awaitable[None]]


def file_sink(destination: BinaryIO) -> Sink:
    """A :data:`Sink` that writes each chunk to *destination* in a worker thread.

    The caller keeps *destination* open until the download has returned or raised.
    """

    async def write(chunk: bytes) -> None:
        if await asyncio.to_thread(destination.write, chunk) != len(chunk):
            raise OSError("short write to the download staging file")

    return write


def _valid_id(value: object) -> TypeGuard[str]:
    # This id is also a URL segment; do not allow even a trailing newline.
    return isinstance(value, str) and len(value) == 32 and records.is_instance_id(value)


def _registration(row: Any) -> tuple[str, str] | None:
    """Read only live, recognized registrations. The BFF scopes the query to the bearer."""
    if not isinstance(row, dict) or row.get("status") != "active":
        return None
    instance_id, meta = row.get("memoryId"), row.get("metadata")
    if not _valid_id(instance_id) or not isinstance(meta, dict):
        return None
    if (
        meta.get(records.META_FORMAT) != records.FORMAT_VERSION
        or meta.get(records.META_KIND) != records.INSTANCE_KIND
        or meta.get("crew.namespace") != records.namespace_for_instance(instance_id)
    ):
        return None
    title = row.get("title")
    # A cloud-controlled label may be displayed in a terminal; exclude control sequences.
    label = (
        "".join(c for c in title[:MAX_NAME_CHARS] if c.isprintable()).strip()
        if isinstance(title, str)
        else ""
    )
    return instance_id, label or instance_id


def safe_label(label: str) -> str:
    """*label* as a person may be shown it, or ``""``.

    A label is cloud data, never a place to show paths, URLs, control sequences or
    a credential-shaped value.
    """
    from kiro_crew.security.text_redaction import redact_and_truncate

    if (
        label
        and len(label) <= MAX_NAME_CHARS
        and all(c.isalnum() or c in " .-_" for c in label)
        and redact_and_truncate(label, MAX_NAME_CHARS) == label
    ):
        return label.strip()
    return ""


def _synced_at(row: dict) -> int | None:
    """Unix seconds of the instance's last finished round, as its own record says."""
    raw = row["metadata"].get("crew.synced_at")
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit() or len(raw) > 12:
        return None
    return int(raw)


async def _copy_body(
    response: aiohttp.ClientResponse,
    write: Sink,
    limit: int,
    operation: str,
    media_type: str,
) -> None:
    """Bound bytes even for chunked bodies. Never follow redirects or accept partial content.

    One chunk is in flight at a time: the next read starts only once *write* has returned.
    Meanwhile aiohttp fills its own bounded buffer and then stops reading the socket, so
    a slow sink holds a few chunks in memory, never the body.
    """
    if response.status != 200:
        kind = {
            401: cloud.KIND_SIGN_IN,
            403: cloud.KIND_FORBIDDEN,
            404: cloud.KIND_NOT_FOUND,
            410: cloud.KIND_GONE,
            413: cloud.KIND_INVALID,
            429: cloud.KIND_THROTTLED,
        }.get(response.status, cloud.KIND_UNAVAILABLE)
        raise cloud.CloudError(operation, kind)
    declared = response.content_length
    if (
        response.content_type != media_type
        or response.headers.get("Content-Encoding", "identity").lower() != "identity"
        or "Content-Range" in response.headers
        or (declared is not None and not 0 < declared <= limit)
    ):
        raise cloud.CloudError(operation, cloud.KIND_INVALID)
    maximum = declared if declared is not None else limit
    size = 0
    async for chunk in response.content.iter_chunked(_CHUNK_BYTES):
        size += len(chunk)
        if size > maximum:
            raise cloud.CloudError(operation, cloud.KIND_INVALID)
        await write(chunk)
    if size == 0 or (declared is not None and size != declared):
        raise cloud.CloudError(operation, cloud.KIND_INVALID)


def _kiro_credential(signed: kiro_calls.SignedCall, token_type: str) -> dict[str, str]:
    """The login as the Files snapshot route reads it: the session refresh's own three headers.

    Files checks that the token is the session's own person and asks the Crew policy owner with
    it on every read. The token goes to the pinned Files origin only, never to a redirect.
    """
    scheme, _, token = signed.headers["Authorization"].partition(" ")
    if scheme != "Bearer" or not token or not all("!" <= c <= "~" for c in token):
        raise cloud.CloudError("FilesDownload", cloud.KIND_SIGN_IN)
    return {
        "X-Kiro-Token": token,
        "TokenType": token_type,
        "X-Kiro-Profile-Arn": signed.headers["X-Kiro-Profile-Arn"],
    }


async def _files_session(
    http: aiohttp.ClientSession, origin: str, signed: kiro_calls.SignedCall, token_type: str
) -> str:
    """Exchange the Kiro credential for the Files session the snapshot request is sent under."""
    url = origin + "/v1/session"
    headers = {k: signed.headers[k] for k in ("Authorization", "X-Kiro-Profile-Arn")}
    headers["TokenType"] = token_type
    body = bytearray()

    async def keep(chunk: bytes) -> None:
        body.extend(chunk)  # at most _MAX_SESSION_BYTES, held in memory

    async with http.post(
        url, headers=headers, proxy=resolve_proxy(url), allow_redirects=False
    ) as r:
        await _copy_body(r, keep, _MAX_SESSION_BYTES, "FilesSession", "application/json")
    try:
        reply = json.loads(bytes(body))
    except (ValueError, RecursionError):
        raise cloud.CloudError("FilesSession", cloud.KIND_INVALID) from None
    token = reply.get("session_token") if isinstance(reply, dict) else None
    if not isinstance(token, str) or not token or not all("!" <= c <= "~" for c in token):
        raise cloud.CloudError("FilesSession", cloud.KIND_INVALID)
    return token


class RestoreRemote:
    """Use ``await RestoreRemote.from_login()``. All calls keep that same credential."""

    _signed: kiro_calls.SignedCall
    _origin: str
    _token_type: str
    #: The name a request the security policy refuses is written under.
    audit_tool: str = ""
    #: The owner chose this one load when they set this Crew up (the creation wizard).
    #: Its requests ask the security policy alone, not ``memory.cloud_sync_enabled``:
    #: that setting says whether this Crew keeps exchanging memory with the account,
    #: and it is off in a new home.
    chosen_load: bool = False

    async def _allowed(self, operation: str) -> None:
        """Ask this Crew's own controls before *operation* is sent; raise when they refuse."""
        if not self.chosen_load:
            await cloud.still_allowed(operation, audit_tool=self.audit_tool)
        elif await asyncio.to_thread(control.policy_forbids, audit_tool=self.audit_tool):
            raise cloud.SyncRefused(operation, control.OFF_POLICY)

    @classmethod
    async def from_login(cls) -> RestoreRemote:
        """Capture the host's stored login once; refuse unknown profile regions and token types."""
        # Imported here: the dashboard handlers load this module at gateway start, and
        # ``kiro_crew.auth`` needs the `cryptography` wheel.
        from kiro_crew.auth.login.control_plane import profile_location

        try:
            signed = await kiro_calls.KiroSignIn().sign()
        except kiro_calls.KiroCallError as exc:
            raise cloud.CloudError("RestoreLogin", exc.code) from None
        arn = signed.headers.get("X-Kiro-Profile-Arn")
        location = profile_location(arn)
        region = location["region"] if location and arn and arn.startswith("arn:aws:") else ""
        if region not in _FILES_ORIGINS or signed.base_url != kiro_calls.KIRO_ORIGINS[region]:
            raise cloud.CloudError("RestoreLogin", "kiro_region_unsupported")
        token_type = signed.headers.get("TokenType")
        if token_type is None and signed.headers.get("X-Kiro-Idp") in ("AWSIdC", "BuilderId"):
            # These stored OIDC logins need no TokenType on the BFF; Files requires one.
            token_type = "SSO_OIDC"
        if token_type not in ("SSO_OIDC", "EXTERNAL_IDP"):
            raise cloud.CloudError("RestoreLogin", cloud.KIND_SIGN_IN)
        remote = cls()
        remote._signed = signed
        remote._origin = _FILES_ORIGINS[region]
        remote._token_type = token_type
        return remote

    async def _bff(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        await self._allowed(operation)
        try:
            return await kiro_calls.call_kiro_as_crew(operation, payload, signed=self._signed)
        except kiro_calls.KiroCallError as exc:
            raise cloud.CloudError(operation, cloud._kind_of(exc)) from None

    def _memory_pages(self, namespace: str, slots: int) -> AsyncGenerator[list[Any], None]:
        """The namespace's live records a page at a time (:func:`.cloud.memory_pages`)."""
        return cloud.memory_pages(self._bff, namespace, slots=slots)

    async def catalog(self) -> dict[str, tuple[str, int | None]]:
        """Instances that hold memory, with label and last sync; never a partial catalog.

        A registration stays in the account after its memory was deleted there and
        after its Crew is gone. It names nothing to load, so it is left out: a
        source is an instance the account holds at least one record of.
        """
        found: dict[str, tuple[str, int | None]] = {}
        async for rows in self._memory_pages(records.INSTANCES_NAMESPACE, _CATALOG_SLOTS):
            for row in rows:
                entry = _registration(row)
                if entry is not None:
                    found.setdefault(entry[0], (entry[1], _synced_at(row)))
        gate = asyncio.Semaphore(_CATALOG_CHECKS)

        async def holds_memory(instance_id: str) -> bool:
            async with gate:
                return await self._holds_memory(instance_id)

        try:
            async with asyncio.TaskGroup() as group:
                held = {key: group.create_task(holds_memory(key)) for key in found}
        except BaseExceptionGroup as failed:
            # The first check that fails is the list's failure; the group has
            # cancelled the checks still out, so none goes on asking for nothing.
            raise failed.exceptions[0] from None
        return {key: found[key] for key, kept in held.items() if kept.result()}

    async def _holds_memory(self, instance_id: str) -> bool:
        """Whether the account holds a live record of *instance_id*'s namespace."""
        namespace = records.namespace_for_instance(instance_id)
        async with aclosing(self._memory_pages(namespace, _CATALOG_SLOTS)) as pages:
            async for rows in pages:
                if rows:
                    return True
        return False

    async def instances(self) -> dict[str, str]:
        """Return registered instance ids and labels; never expose a partial catalog."""
        return {instance_id: label for instance_id, (label, _) in (await self.catalog()).items()}

    async def registered_owner(self, instance_id: str) -> str:
        if not _valid_id(instance_id):
            raise cloud.CloudError("GetMemory", cloud.KIND_INVALID)
        reply = await self._bff(
            "GetMemory", {"namespace": records.INSTANCES_NAMESPACE, "memoryId": instance_id}
        )
        row = reply.get("memory")
        entry = _registration(row)
        if (
            not isinstance(row, dict)
            or not entry
            or entry[0] != instance_id
            or row.get("namespace") != records.INSTANCES_NAMESPACE
        ):
            raise cloud.CloudError("GetMemory", cloud.KIND_FORBIDDEN)

        # This field is added by the server on GetMemory only. The catalog and
        # snapshot are not authoritative sources for the account binding.
        owner = row["metadata"].get(records.META_OWNER_BINDING)
        if not records.is_owner_binding(owner):
            raise cloud.CloudError("GetMemory", cloud.KIND_ACCOUNT_UNVERIFIED)
        return owner

    async def download(self, instance_id: str, write: Sink) -> str:
        """Stream to caller-owned staging only after rechecking the owner's registration.

        Files decides each read with the Crew policy owner, using this same login: a refusal
        there is ``forbidden`` here even though the registration check above just passed.
        At most ``MAX_SNAPSHOT_BYTES`` reach *write*; a longer body is refused before the
        chunk that crosses the limit is handed over.
        """
        owner = await self.registered_owner(instance_id)
        url = self._origin + _SNAPSHOT_PATH_PREFIX + instance_id
        credential = _kiro_credential(self._signed, self._token_type)
        try:
            async with aiohttp.ClientSession(
                timeout=_FILES_TIMEOUT,
                auto_decompress=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                headers={
                    "Accept-Encoding": "identity",
                    "X-Kiro-Client-Version": _CLIENT,
                    "User-Agent": _CLIENT,
                },
            ) as http:
                await self._allowed("FilesSession")
                session = await _files_session(http, self._origin, self._signed, self._token_type)
                await self._allowed("FilesDownload")
                async with http.get(
                    url,
                    headers={
                        "Authorization": f"Bearer {session}",
                        "Accept": _SNAPSHOT_MEDIA,
                        **credential,
                    },
                    proxy=resolve_proxy(url),
                    allow_redirects=False,
                ) as r:
                    await _copy_body(r, write, MAX_SNAPSHOT_BYTES, "FilesDownload", _SNAPSHOT_MEDIA)
        except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
            raise cloud.CloudError("FilesDownload", cloud.KIND_UNAVAILABLE) from None

        return owner

    async def verify_unchanged(
        self, instance_id: str, version: str, *, record_revisions: Mapping[str, int]
    ) -> str:
        """Check every live ID/revision and the published version. Return the current owner proof.

        A deletion or edit may precede publication of the next composite. Neither a
        paginated live read nor the published version is a lease against concurrent edits.
        """
        if not isinstance(version, str) or not 0 < len(version) <= _MAX_VERSION:
            raise cloud.CloudError("ListMemoryChanges", cloud.KIND_INVALID)
        owner = await self.registered_owner(instance_id)
        namespace = records.namespace_for_instance(instance_id)
        remaining = dict(record_revisions)
        # One page more than a snapshot's rows: the listing may end on an empty page.
        async for rows in self._memory_pages(namespace, MAX_ROWS + _PAGE_SIZE):
            for row in rows:
                memory_id = row.get("memoryId") if isinstance(row, dict) else None
                if not isinstance(memory_id, str) or row.get("status") != "active":
                    raise cloud.CloudError("ListMemories", cloud.KIND_INVALID)
                revision = row.get("revision", 0)
                if type(revision) is not int or remaining.pop(memory_id, None) != revision:
                    raise cloud.CloudError("ListMemories", cloud.KIND_CONFLICT)
        if remaining:
            raise cloud.CloudError("ListMemories", cloud.KIND_CONFLICT)
        page = await self._bff(
            "ListMemoryChanges",
            {"namespace": namespace, "from": version, "to": "latest", "maxResults": _PAGE_SIZE},
        )
        # Even an empty diff can have a different target (including a snapshot ahead of KMS).
        # Only exact equality, no changes and no continuation prove that it is safe to apply.
        if page.get("namespace") != namespace or page.get("from") != version:
            raise cloud.CloudError("ListMemoryChanges", cloud.KIND_INVALID)
        if (
            page.get("to") != version
            or page.get("changes") != []
            or page.get("nextToken") is not None
        ):
            raise cloud.CloudError("ListMemoryChanges", cloud.KIND_CONFLICT)
        return owner
