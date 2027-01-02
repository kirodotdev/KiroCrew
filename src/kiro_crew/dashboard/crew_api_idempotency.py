"""``Idempotency-Key`` on the Crew API's Public POST routes (contract §4.4).

A caller that sends the header gets the first result of a key again when it retries
with the same key and the same request: the work is not run a second time. The same
key with another request is ``422 idempotency_key_reused``. A key is kept
:data:`TTL_SECS` from its first request's arrival.

A route calls :func:`run_once` once, after its own caller checks and its own body
checks, with the parsed body and the work that has the request's effect. Those checks
therefore answer as they do without the header, an oversized body is refused before
anything here reads it, and a caller a check refuses (a revoked grant, a missing
scope) is refused before any key is looked up. An app's request is judged again by its
route's own row, then by the Bot or other thing the route had asked for beyond it
(:func:`refused_now`), once it holds its key and before the work; one sent without a
key is judged there too. Such a
refusal keeps nothing and lets the key go, so once the owner gives the access back a
retry with the same key runs. A kept result is judged the same way as it leaves, and a
stream by its credential before each write: a refusal leaves it kept, for a retry once the access is back.

Whose a key is: a verified app credential's keys are its grant's
(``grant:<grant id>``); every other caller's are that person's
(``user:<request["user"]>``). The owner's keys are apart from every app's, and a key
of another caller is, to this caller, a key never sent: its request runs.

What is kept, one file per key under ``member-records/crew-api-idempotency/``, which
no sandbox reads or writes: the SHA-256 of the caller and of the key (never the key),
the SHA-256 of the request (method, route, path values and body; never the body), the
first request's arrival, its status, and its result. A route's result is either its
JSON body (:data:`BODY`, at most :data:`MAX_BODY_BYTES`) or, for ``POST
/v1/responses`` (:data:`TURN`), the id of the turn, which the response records keep,
so no reply text is written twice. A route whose answer holds a secret
(:data:`SECRET`) keeps neither, and its retry is ``404``. Only a 2xx answer is kept: any other answer did
nothing a retry would repeat, and a 5xx is retried with the same key by design.

While the first request runs, its claim is held in memory with the request's hash.
A second one with the same key is ``422`` when its request differs and ``409
idempotency_key_in_use`` when it is the same; for a turn that is readable already the
``409`` carries its ``response_id``. A gateway that stops while a request runs keeps
no claim, so after a restart that key runs again, unless the route calls
:func:`keep_first` before its effect: the key is then ``404 idempotency_result_gone``. A
result whose file could not be written is held in memory until it expires, so the key
does not run again in this process. A kept turn whose record cannot be read now is
``503``, not gone.

A turn the route stopped because its caller's connection dropped answers ``500``, is
not kept, and a retry with the same key runs a new turn; tool calls that ran before
the stop are not undone.

Every refusal here, and every replay, writes one audit row (:data:`OPERATION`).

The numbers here that the contract does not give are proposals
(``docs/request-for-change/rfc-crew-api.md`` §4.4 amendments).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry
from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner_remote import REMOTE_KEY
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, JUDGE_AGAIN_KEY, LAST_CHECK_KEY
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

HEADER: Final = "Idempotency-Key"
#: The record kind under ``member-records/``; one of ``member_records.RECORD_KINDS``.
IDEMPOTENCY_KIND: Final = "crew-api-idempotency"
#: Where the routes find the gateway's store on the application.
STORE_KEY: Final = "crew_api_idempotency_store"
#: The audit operation of every row written here.
OPERATION: Final = "crew_api.idempotency"

#: How long a key is kept: the contract's 24 hours.
TTL_SECS: Final = 24 * 60 * 60
#: The key's length: ``components.yaml`` ``IdempotencyKey``.
KEY_MIN: Final = 1
KEY_MAX: Final = 255
#: Proposal: the largest JSON body kept as a result. A larger one is answered and not
#: kept, and a retry runs again. The routes that keep a body answer metadata only.
MAX_BODY_BYTES: Final = 256 * 1024
#: Proposal: the most keys one caller has kept at once.
MAX_KEYS_PER_CALLER: Final = 10_000
#: Proposal: what a ``409 idempotency_key_in_use`` asks the caller to wait.
IN_USE_RETRY_AFTER_SECS: Final = 1
#: The longest gap between two sweeps while records are written, as the response
#: records' own (``crew_api_response_records.SWEEP_EVERY_SECS``).
SWEEP_EVERY_SECS: Final = 60 * 60

#: What a route keeps as its result.
BODY: Final = "body"
TURN: Final = "turn"
#: A route whose answer holds a secret: only that the key's request ran is kept, never the
#: answer. It is a turn's record with no id, so a retry is ``404 idempotency_result_gone``.
SECRET: Final = TURN
#: What :func:`keep_first` keeps: the request began, and nothing says how it ended.
UNFINISHED: Final = "unfinished"

_SUFFIX: Final = ".json"
_HEX64_LEN: Final = 64
_AUDIT_KEY_CHARS: Final = 12
_CLAIM_KEY: Final = "crew_api_idempotency_claim"

#: Set on a replayed stream that ended on its caller's refusal, which has its own ``denied`` row.
CUT_SHORT_KEY: Final = "crew_api_idempotency_cut_short"
_FIELDS: Final = (
    "fingerprint",
    "created_at",
    "status",
    "kind",
    "content_type",
    "body",
    "result_id",
    "stream",
    "request_id",
)


class ResultUnreadable(Exception):
    """A kept result whose record cannot be read now; it may be readable later."""


#: Sends the kept result *result_id* again (``stream`` as it was first answered), or
#: answers ``None`` when it is not kept: a turn, or what :func:`keep_first` named. Raises :class:`ResultUnreadable` when its
#: record cannot be read.
Replay = Callable[[web.Request, str, bool], Awaitable[web.StreamResponse | None]]
Work = Callable[[], Awaitable[web.StreamResponse]]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_hex64(name: str) -> bool:
    return len(name) == _HEX64_LEN and all(c in "0123456789abcdef" for c in name)


def valid_key(value: str) -> bool:
    """Whether *value* is a key this gateway takes: printable ASCII, 1 to 255 long.

    shortcut: the character set is a proposal; the contract gives only the length.
    """
    return KEY_MIN <= len(value) <= KEY_MAX and all("!" <= c <= "~" for c in value)


def fingerprint(method: str, route: str, path_values: dict[str, str], body: Any) -> str:
    """The SHA-256 of what a request asks for: two requests that ask for the same have it.

    The body is the route's parsed JSON, serialized with sorted keys, so a client that
    orders or spaces its keys differently on a retry asks for the same.
    """
    canonical = json.dumps(
        {"method": method, "route": route, "path": path_values, "body": body},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return _digest(canonical)


@dataclass
class _Claim:
    """A request with a key that is running: in memory only."""

    fingerprint: str
    created_at: float
    result_id: str | None = None
    stream: bool = False
    #: The record :func:`keep_first` wrote for it, which a refusal removes.
    kept_first: dict[str, Any] | None = None


@dataclass
class IdempotencyStore:
    """The kept keys of every caller, and the claims of the requests still running.

    *directory* is given by a test; the gateway's own is the ``crew-api-idempotency``
    member record directory, found on first use. The disk methods block; the route
    calls them off the event loop, while it holds :attr:`lock`, through
    ``drained_to_thread``: a cancelled request keeps the lock until its thread is done,
    so no late write or removal lands on the record of the key's next request.

    shortcut: one gateway process per data home, as the response records assume;
    gateways that share a data home need a lock across processes.
    """

    directory: Path | None = None
    clock: Callable[[], float] = time.time
    claims: dict[tuple[str, str], _Claim] = field(default_factory=dict)
    #: Results whose record could not be written: answered from here until they expire,
    #: so a key whose work ran never runs again in this process.
    unwritten: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: How many keys each caller has kept, read from disk once per caller and kept in
    #: step by :meth:`save`, :meth:`load` and :meth:`sweep`. An upper bound: a record
    #: that expires unread is still counted until the next sweep or a full count.
    _counts: dict[str, int] = field(default_factory=dict)
    _swept_at: float | None = None

    def _dir(self) -> Path:
        if self.directory is None:
            from kiro_crew import member_records

            self.directory = member_records.records_dir(IDEMPOTENCY_KIND)
        return self.directory

    def _path(self, caller: str, key: str) -> Path:
        return self._dir() / caller / (key + _SUFFIX)

    def _expired(self, created_at: float) -> bool:
        return created_at + TTL_SECS <= self.clock()

    def load(self, caller: str, key: str) -> dict[str, Any] | None:
        """The kept result of *key* for *caller*, or ``None``: never kept, or its time is up.

        A file that is not the shape :meth:`save` writes is removed and reads as absent.
        """
        unwritten = self.unwritten.get((caller, key))
        if unwritten is not None:
            if not self._expired(float(unwritten["created_at"])):
                return unwritten
            del self.unwritten[(caller, key)]
            if not self._path(caller, key).exists():
                self._uncount(caller)
        path = self._path(caller, key)
        try:
            raw = read_bytes_with_retry(path, max_bytes=MAX_BODY_BYTES * 8)
        except FileNotFoundError:
            return None
        try:
            record = json.loads(raw.decode("utf-8"))
            if not isinstance(record, dict) or set(record) != set(_FIELDS):
                raise ValueError("not a kept result")
            created_at = float(record["created_at"])
        except (ValueError, TypeError, RecursionError):
            logger.warning("Crew API idempotency record %s is unreadable; removed", path.name)
            path.unlink(missing_ok=True)
            self._uncount(caller)
            return None
        if self._expired(created_at):
            path.unlink(missing_ok=True)
            self._uncount(caller)
            return None
        return record

    def _uncount(self, caller: str) -> None:
        if self._counts.get(caller, 0) > 0:
            self._counts[caller] -= 1

    def keep_unwritten(self, caller: str, key: str, record: dict[str, Any]) -> None:
        """Hold *record* in memory: its file could not be written. A key whose first
        record (:func:`keep_first`) is on disk is counted already."""
        new = (caller, key) not in self.unwritten
        self.unwritten[(caller, key)] = record
        try:
            # A caller not counted yet is counted in full on its next request.
            if new and caller in self._counts and not self._path(caller, key).exists():
                self._counts[caller] += 1
        except OSError:
            pass  # the key is held; the next full count finds it

    def _prune_unwritten(self, caller: str | None = None) -> None:
        """Drop the in-memory results whose time is up: *caller*'s, or everyone's."""
        for who, key in list(self.unwritten):
            if caller is not None and who != caller:
                continue
            if self._expired(float(self.unwritten[(who, key)]["created_at"])):
                del self.unwritten[(who, key)]

    def _recount(self, caller: str) -> int:
        """*caller*'s count from its directory and its live in-memory results. A key in
        both counts once."""
        self._prune_unwritten(caller)
        on_disk = len(self._ages(caller))
        in_memory = sum(
            1 for who, key in self.unwritten if who == caller and not self._path(who, key).exists()
        )
        self._counts[caller] = on_disk + in_memory
        return self._counts[caller]

    def _counted(self, caller: str) -> int:
        if caller not in self._counts:
            return self._recount(caller)
        return self._counts[caller]

    def save(self, caller: str, key: str, record: dict[str, Any]) -> None:
        """Write *record* durably. Raises when it cannot be written, or when an unfinished
        one may not outlast a power cut: its work has not begun, so it can still not begin.
        A disk that cannot sync a folder (Windows, some network mounts) is no such failure:
        ``fsync_dir`` returns quietly there, by its own rule, and refusing would refuse
        every keyed request on it. There a power cut can lose the key."""
        path = self._path(caller, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Defence in depth only: the sandbox mask is the fence.
            platform_compat.restrict_dir_to_owner(path.parent)
        except OSError:
            pass
        kept = {name: record[name] for name in _FIELDS}
        counted = self._counted(caller)
        new = not path.exists()
        atomic_write(
            path, json.dumps(kept) + "\n", fsync=True, restrict_to_owner=True, newline="\n"
        )
        # The sweep reads a record's age from its file, without opening it.
        if new:
            self._counts[caller] = counted + 1
        os.utime(path, (kept["created_at"], kept["created_at"]))
        if kept["kind"] == UNFINISHED:
            # Any folder up to the data home may be new too; a store a test put elsewhere
            # ends at the folder that holds it.
            from kiro_crew import member_records

            home = member_records.records_root().parent
            top = home if home in path.parents else self._dir().parent
            for folder in path.parents:
                fsync_dir(folder)
                if folder == top:
                    break
        else:
            fsync_dir(path.parent, best_effort=True)
        self.sweep()

    def drop(self, caller: str, key: str, record: dict[str, Any]) -> None:
        """Remove *record*, the one of *key*: its request had no effect. When the removal
        cannot be synced a power cut may undo it, so the key stays kept, in memory, and this
        raises."""
        path = self._path(caller, key)
        try:
            path.unlink()
        except FileNotFoundError:
            return
        try:
            fsync_dir(path.parent)
        except OSError:
            self.unwritten[(caller, key)] = record
            raise
        self._uncount(caller)

    def _ages(self, caller: str) -> list[tuple[float, Path]]:
        """``(created_at, path)`` of each of *caller*'s kept files, expired ones removed."""
        kept: list[tuple[float, Path]] = []
        try:
            entries = list(os.scandir(self._dir() / caller))
        except FileNotFoundError:
            return kept
        for entry in entries:
            if not entry.name.endswith(_SUFFIX) or not _is_hex64(entry.name[: -len(_SUFFIX)]):
                continue
            try:
                created_at = entry.stat(follow_symlinks=False).st_mtime
            except FileNotFoundError:
                continue
            if self._expired(created_at):
                Path(entry.path).unlink(missing_ok=True)
            else:
                kept.append((created_at, Path(entry.path)))
        return kept

    def _running(self, caller: str) -> int:
        """*caller*'s claims with no file: :func:`keep_first`'s file is counted already."""
        return sum(
            1
            for who, key in list(self.claims)
            if who == caller and not self._path(who, key).exists()
        )

    def wait_for_room(self, caller: str) -> int:
        """``0`` when *caller* may hold one more key beside its running claims, else
        the seconds until it may.

        The count is the one kept in memory; only a caller at the limit has its
        directory read again, which drops what expired and finds the oldest key.
        """
        if self._counted(caller) + self._running(caller) < MAX_KEYS_PER_CALLER:
            return 0
        if self._recount(caller) + self._running(caller) < MAX_KEYS_PER_CALLER:
            return 0
        kept = [created_at for created_at, _path in self._ages(caller)]
        kept += [
            float(record["created_at"])
            for (who, _key), record in self.unwritten.items()
            if who == caller
        ]
        if not kept:
            return IN_USE_RETRY_AFTER_SECS
        return max(1, int(min(kept) + TTL_SECS - self.clock()) + 1)

    def sweep(self) -> int:
        """Remove the records whose time is up; how many went. At most once an hour. A
        caller whose folder cannot be read is left out and keeps its count: the save this
        runs after is done."""
        now = self.clock()
        if self._swept_at is not None and now - self._swept_at < SWEEP_EVERY_SECS:
            return 0
        self._swept_at = now
        removed = 0
        self._prune_unwritten()
        on_disk: set[str] = set()
        try:
            on_disk = {entry.name for entry in os.scandir(self._dir()) if _is_hex64(entry.name)}
        except OSError:
            pass  # the next sweep tries again
        # Every counted caller, one with results in memory only included.
        for caller in on_disk | set(self._counts):
            try:
                if caller in on_disk:
                    names = os.listdir(self._dir() / caller)
                    before = sum(1 for name in names if name.endswith(_SUFFIX))
                    removed += before - len(self._ages(caller))
                self._recount(caller)
            except OSError:
                continue
        return removed


def note_result(request: web.Request, result_id: str, *, stream: bool) -> None:
    """Record that the request's work made *result_id*, readable from now on.

    Called by a :data:`TURN` route once its turn can be read back. A request without a
    key holds no claim, and this does nothing.
    """
    claim = request.get(_CLAIM_KEY)
    if isinstance(claim, _Claim):
        claim.result_id = result_id
        claim.stream = stream


async def keep_first(request: web.Request, result_id: str | None = None) -> None:
    """Keep the key, with no result, before the request's work has its effect.

    For a route whose effect must never happen twice, a gateway that stops included. The
    work's own 2xx answer replaces the record and a refusal removes it, unless the route
    called :func:`leave_unfinished`. When neither comes, whether the effect happened is
    not known: the key does not run again and answers ``404 idempotency_result_gone``,
    unless the route's *replay* finds the effect by *result_id*.
    Raises when the record cannot be written: the route then does nothing. A request
    cancelled during the write has had no effect either: its record is removed and the key
    is free. A request without a key holds no claim, and this does nothing.
    """
    claim = request.get(_CLAIM_KEY)
    if not isinstance(claim, _Claim):
        return
    store: IdempotencyStore = request.app[STORE_KEY]
    record = _record(request, claim, 202, UNFINISHED)
    record["result_id"] = result_id
    caller, key = _digest(_caller(request)), _digest(request.headers[HEADER])
    async with store.lock:
        claim.kept_first = record
        try:
            await drained_to_thread(store.save, caller, key, record)
        except asyncio.CancelledError:
            await _remove(store, caller, key, record)
            raise


def _caller(request: web.Request) -> str:
    """Whose keys the request's are: its grant for an app credential or the owner's
    ``owner_remote`` one, else its person."""
    credential = request.get(CREDENTIAL_KEY) or request.get(REMOTE_KEY)
    if credential is not None:
        # nosemgrep: python.flask.security.audit.directly-returned-format-string.directly-returned-format-string -- an internal key, hashed before use, never a response body
        return f"grant:{credential.grant_id}"
    # nosemgrep: python.flask.security.audit.directly-returned-format-string.directly-returned-format-string -- an internal key, hashed before use, never a response body
    return f"user:{request.get('user') or ''}"


async def _audit(request: web.Request, resources: str, error: str = "") -> None:
    """One audit row: ``denied`` with *error*, else ``allowed``. Never the key itself."""
    who = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=who,
            operation=OPERATION,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", OPERATION)


async def _refused(
    request: web.Request,
    resources: str,
    status: int,
    code: str,
    message: str,
    audit: str,
    *,
    headers: dict[str, str] | None = None,
    extra: dict[str, str | int] | None = None,
) -> web.Response:
    await _audit(request, resources, audit)
    return contract_error(status, code, message, request_id_for(request), headers, extra)


def _route(request: web.Request) -> str:
    """The pattern of the matched route, so a path value is not read twice as the route."""
    resource = getattr(getattr(request.match_info, "route", None), "resource", None)
    canonical = getattr(resource, "canonical", None)
    return canonical if isinstance(canonical, str) else request.path


def _kept_body(response: web.StreamResponse) -> tuple[str, str] | None:
    """The JSON body of *response* and its content type, when it can be kept."""
    if not isinstance(response, web.Response):
        return None
    body = response.body
    if not isinstance(body, (bytes, bytearray)) or len(body) > MAX_BODY_BYTES:
        return None
    try:
        return bytes(body).decode("utf-8"), response.headers.get("Content-Type", "")
    except UnicodeDecodeError:
        return None


async def refused_now(request: web.Request, *, expired_ok: bool = False) -> web.Response | None:
    """The refusal of an app's request whose access the owner took away while it waited
    here, or ``None``: by its route's own row, then by what the route needs beyond it.
    With *expired_ok*, for work already done, the token's own expiry refuses nothing."""
    denied: web.Response | None = None
    if (judge := request.get(JUDGE_AGAIN_KEY)) is not None:
        denied = await (judge(expired_ok=True) if expired_ok else judge())
    if denied is None and (last := request.get(LAST_CHECK_KEY)) is not None:
        denied = await last()
    return denied


async def run_once(
    request: web.Request,
    body: Any,
    work: Work,
    *,
    result: str = BODY,
    replay: Replay | None = None,
) -> web.StreamResponse:
    """Answer the request once per key: run *work*, or answer the key's first result.

    *body* is the request's parsed body, checked by the route already. *result* is
    :data:`BODY`, :data:`SECRET` or :data:`TURN`; a :data:`TURN` route passes *replay* and calls
    :func:`note_result` from its work. A route that names its effect to
    :func:`keep_first` passes *replay* too.
    """
    sent = request.headers.getall(HEADER, [])
    if not sent:
        # Reading the body off the loop, or its Bot, was a wait too.
        denied = await refused_now(request)
        return await work() if denied is None else denied
    route = _route(request)
    if len(sent) != 1 or not valid_key(sent[0]):
        return await _refused(
            request,
            f"route={route}",
            400,
            "invalid_request",
            f"{HEADER} must be sent once, as 1 to {KEY_MAX} printable ASCII characters",
            "idempotency-key-invalid",
        )
    store: IdempotencyStore = request.app[STORE_KEY]
    caller = _digest(_caller(request))
    key = _digest(sent[0])
    resources = f"route={route} key={key[:_AUDIT_KEY_CHARS]}"
    path_values = dict(request.match_info)
    asked = await asyncio.to_thread(fingerprint, request.method, route, path_values, body)

    async with store.lock:
        running = store.claims.get((caller, key))
        try:
            # A running request may have written its record already (keep_first).
            kept = None if running else await drained_to_thread(store.load, caller, key)
            wait = 0 if kept else await drained_to_thread(store.wait_for_room, caller)
        except OSError as exc:
            logger.warning("Crew API idempotency records unreadable: %s", type(exc).__name__)
            return await _refused(
                request,
                resources,
                503,
                "instance_unavailable",
                "the idempotency records cannot be used right now",
                "idempotency-records-unavailable",
            )
        claim: _Claim | None = None
        if kept is None and running is None and wait == 0:
            claim = _Claim(asked, store.clock())
            store.claims[(caller, key)] = claim

    first = kept["fingerprint"] if kept is not None else None
    if running is not None and kept is None:
        first = running.fingerprint
    if first is not None and first != asked:
        return await _refused(
            request,
            resources,
            422,
            "idempotency_key_reused",
            "The same Idempotency-Key was sent with a different body.",
            "idempotency-key-reused",
        )
    if kept is not None:
        return await _replayed(request, kept, resources, replay)
    if running is not None:
        extra: dict[str, str | int] = {}
        if running.result_id is not None:
            # Same caller and same request only: both were judged above.
            extra["response_id"] = running.result_id
        return await _refused(
            request,
            resources,
            409,
            "idempotency_key_in_use",
            "A request with this Idempotency-Key is still running; retry after it ends.",
            "idempotency-key-in-use",
            headers={"Retry-After": str(IN_USE_RETRY_AFTER_SECS)},
            extra=extra or None,
        )
    if claim is None:
        return await _refused(
            request,
            resources,
            429,
            "rate_limited",
            "Too many Idempotency-Key results are kept for this caller.",
            "idempotency-key-limit",
            headers={"Retry-After": str(wait)},
            extra={"retry_after": wait},
        )

    request[_CLAIM_KEY] = claim
    try:
        # Judged when it arrived and once its body was read; it waited for the key since.
        denied = await refused_now(request)
        if denied is not None:
            return denied
        response = await work()
        if 200 <= response.status < 300:
            await _keep(request, store, caller, key, claim, response, result)
        elif claim.kept_first:
            await _drop(store, caller, key, claim.kept_first)
        return response
    except web.HTTPException:
        # A refusal too. Any other exception may follow the effect: its record stays.
        if claim.kept_first:
            await _drop(store, caller, key, claim.kept_first)
        raise
    finally:
        # Every way out, a failure and a cancelled handler included: a claim left
        # behind would answer 409 until the gateway restarts.
        if store.claims.get((caller, key)) is claim:
            del store.claims[(caller, key)]


def leave_unfinished(request: web.Request) -> None:
    """Leave the record :func:`keep_first` wrote when the request ends in a refusal: its
    effect came first, so the key must not run again."""
    claim = request.get(_CLAIM_KEY)
    if isinstance(claim, _Claim):
        claim.kept_first = None


async def _drop(store: IdempotencyStore, caller: str, key: str, record: dict[str, Any]) -> None:
    async with store.lock:
        await _remove(store, caller, key, record)


async def _remove(store: IdempotencyStore, caller: str, key: str, record: dict[str, Any]) -> None:
    """Remove *record*; the caller holds the store's lock."""
    try:
        await drained_to_thread(store.drop, caller, key, record)
    except OSError as exc:  # the record must never change the answer
        logger.warning("Crew API idempotency record not removed: %s", type(exc).__name__)


def _record(request: web.Request, claim: _Claim, status: int, kind: str) -> dict[str, Any]:
    """A record of *claim* with no result."""
    return {
        "fingerprint": claim.fingerprint,
        "created_at": claim.created_at,
        "status": status,
        "kind": kind,
        "content_type": "",
        "body": None,
        "result_id": None,
        "stream": False,
        "request_id": request_id_for(request),
    }


async def _keep(
    request: web.Request,
    store: IdempotencyStore,
    caller: str,
    key: str,
    claim: _Claim,
    response: web.StreamResponse,
    result: str,
) -> None:
    """Write the first result of *key*, while the claim is still this request's."""
    record = _record(request, claim, response.status, result)
    if result == TURN:
        # A turn that was not kept leaves no id, and its key answers that it is gone.
        record["result_id"] = claim.result_id
        record["stream"] = claim.stream
    else:
        body = _kept_body(response)
        if body is None:
            logger.warning("Crew API idempotency result not kept: the body is too large")
            return
        record["body"], record["content_type"] = body
    async with store.lock:
        if store.claims.get((caller, key)) is not claim:
            return
        try:
            await drained_to_thread(store.save, caller, key, record)
        except Exception as exc:  # the record must never change the answer
            # The work ran: hold its result in memory, so this process never runs
            # the key again. A restart loses it, as it loses a running claim.
            logger.warning(
                "Crew API idempotency result kept in memory only: %s", type(exc).__name__
            )
            await drained_to_thread(store.keep_unwritten, caller, key, record)
        del store.claims[(caller, key)]


async def _replayed(
    request: web.Request, kept: dict[str, Any], resources: str, replay: Replay | None
) -> web.StreamResponse:
    """The first result of a key, again, or ``404 idempotency_result_gone``. An app is
    judged last, once the row is written: a refusal leaves the result kept."""
    where = f"{resources} first_request={kept['request_id']}"
    if kept["kind"] in (TURN, UNFINISHED):
        response = None
        if kept["result_id"] is not None and replay is not None:
            try:
                response = await replay(request, str(kept["result_id"]), bool(kept["stream"]))
            except ResultUnreadable:
                # Not gone: the record may read again, so the key keeps its result.
                return await _refused(
                    request,
                    where,
                    503,
                    "instance_unavailable",
                    "the first result of this Idempotency-Key cannot be read right now",
                    "idempotency-result-unreadable",
                )
        if response is not None:
            # A credential refused after the read has its own ``denied`` row.
            if response.status >= 400 or response.get(CUT_SHORT_KEY):
                return response
            await _audit(request, where)
            # A stream was judged before each of its writes.
            denied = None if response.prepared else await refused_now(request, expired_ok=True)
            return response if denied is None else denied
        return await _refused(
            request,
            where,
            404,
            "idempotency_result_gone",
            (
                "The first request with this Idempotency-Key was cut off: it may or may not have"
                " taken effect. It is not run again."
                if kept["kind"] == UNFINISHED
                else "The first result of this Idempotency-Key is no longer kept; it is not run"
                " again."
            ),
            "idempotency-result-gone",
        )
    await _audit(request, where)
    denied = await refused_now(request, expired_ok=True)
    if denied is not None:
        return denied
    return web.Response(
        body=str(kept["body"]).encode("utf-8"),
        status=int(kept["status"]),
        headers={"Content-Type": str(kept["content_type"]) or "application/json"},
    )
