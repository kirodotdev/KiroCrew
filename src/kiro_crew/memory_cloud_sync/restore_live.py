"""Stage an owner-confirmed import, then select the closed generation at exclusive boot.

The serving gateway never opens a live database for writing here. A single no-replace
rename publishes the roster, every store, documents and receipt. The vault, singleton
lock, service home and the registered destination id stay at their original paths.

Where the work runs is one rule. Staging asks the Kiro service everything the load
depends on (the source's owner, that the source did not change while it was fetched,
this home's own registration) before ``pending`` exists, and every file it touches is
touched in a worker thread: the event loop only awaits. Activation asks the service
nothing and waits for nobody. It compares what the receipt recorded with this machine
(how long ago the stage was confirmed, the vault's sign-in, the home and its
registration, that the home still holds no memory, the staged tree's digest) and renames.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, TypeVar

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.gateway_lock import GatewayLock
from kiro_crew.memory_cloud_sync import cloud, control
from kiro_crew.memory_cloud_sync import instance as sync_instance
from kiro_crew.memory_cloud_sync import kinds, records, restore_layout, restore_record, service
from kiro_crew.memory_cloud_sync.restore import _directory, _flush_home
from kiro_crew.memory_cloud_sync.restore_record import STATE_LOADED
from kiro_crew.memory_cloud_sync.restore_remote import RestoreRemote, safe_label
from kiro_crew.memory_cloud_sync.restore_snapshot import materialize
from kiro_crew.memory_cloud_sync.restore_stores import SnapshotRows, member_anchors
from kiro_crew.platform_compat_files import rename_noreplace
from kiro_crew.sandbox_memory_generation import pinned_generation_parent

logger = logging.getLogger("kiro_crew.memory_cloud_sync")

# Why a load is refused. Each is a fixed word the page maps to its own wording.
UNSUPPORTED = "unsupported"
SHARED_CREW = "shared_crew"
NOT_SIGNED_IN = "not_signed_in"
SIGN_IN_CHANGED = "sign_in_changed"
MIGRATION_RUNNING = "migration_running"
PROVIDER_MANAGED = "provider_managed"
ALREADY_LOADED = "already_loaded"
NOT_EMPTY = "not_empty"
CREWMATE_CONFLICT = "crewmate_conflict"
UNAVAILABLE = "unavailable"
SYNC_PENDING = "sync_pending"
INVALID_INSTANCE = "invalid_instance"
OWN_INSTANCE = "own_instance"
IN_PROGRESS = "in_progress"
INTERRUPTED = "interrupted"
NO_INSTANCES = "no_instances"
SYNC_OFF = control.OFF_SETTING
SYNC_FORBIDDEN = control.OFF_POLICY
STAGE_EXPIRED = "stage_expired"

# How long a confirmed stage may wait for its restart. The stage is a copy of the source
# as the Kiro service held it at confirmation and a gateway start asks the service
# nothing, so this bounds how old that copy can be when it becomes this home's memory.
STAGE_MAX_AGE_SECS = 24 * 3600.0

#: Reasons that clear without the owner doing anything: the page asks again by itself.
CLEARS_ALONE = frozenset((MIGRATION_RUNNING, SYNC_PENDING, IN_PROGRESS))
#: Reasons nothing the owner does on this home changes: the page offers no retry.
FINAL = frozenset(
    (
        UNSUPPORTED,
        SHARED_CREW,
        PROVIDER_MANAGED,
        ALREADY_LOADED,
        NOT_EMPTY,
        CREWMATE_CONFLICT,
        INTERRUPTED,
        SYNC_FORBIDDEN,
    )
)
#: Refused activations that keep the stage for the next gateway start. Every other
#: refusal discards it, and loading takes a fresh selection.
STAGE_KEPT = frozenset((IN_PROGRESS, SYNC_PENDING, UNAVAILABLE))

#: The names a refused load or publication is written under in the security event log.
AUDIT_LOAD = "memory_cloud_restore_load"
AUDIT_ACTIVATE = "memory_cloud_restore_activate"

_T = TypeVar("_T")


class LoadRefused(Exception):
    """The home or the caller's choice does not allow a load. Carries a code, no text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def refusing_check(refusal: LoadRefused) -> str:
    """Which check refused, as ``file.py:line``. No path of the home, value or message.

    ``unsupported`` and ``unavailable`` each stand for dozens of layout checks, so the code
    alone cannot tell a person or a log reader which one a home failed.
    """
    found = ""
    step = refusal.__traceback__
    while step is not None:
        code = step.tb_frame.f_code
        if code.co_name != "_refuse":  # the shared raise helper names no check
            found = f"{Path(code.co_filename).name}:{step.tb_lineno}"
        step = step.tb_next
    return found


class _Rows(SnapshotRows):
    """Keep the decoded rows for this module's writer; a clean exit means all decoded."""

    groups: dict[str, dict[str, Any]]

    def _finish(self) -> None:
        self.groups = self._groups


@dataclass(frozen=True)
class _Store:
    """One declared store of this home."""

    name: str  # ``default`` for the Global store
    member_id: str
    label: str | None  # how a sync record names it; None for a store a round never sends
    database: Path
    documents: Path  # the directory of its Markdown anchors


# ── the record ───────────────────────────────────────────────────────────────


def read_record() -> dict[str, Any]:
    """The load this home recorded; ``{}`` for none. An unreadable record is not "none"."""
    try:
        return restore_record.read(service._dir())
    except (ValueError, OSError):
        raise LoadRefused(UNAVAILABLE) from None


def loaded_summary(record: dict[str, Any]) -> dict[str, Any] | None:
    """What the page shows of a finished load: the count and when; no memory text."""
    if record.get("state") != STATE_LOADED:
        return None
    count, at = record.get("count"), record.get("loaded_at")
    return {
        "count": count if type(count) is int and count >= 0 else 0,
        "loaded_at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
    }


# ── this home's stores ───────────────────────────────────────────────────────


def _load_config() -> Any:
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        config = KiroCrewConfig.load()
    except Exception:  # noqa: BLE001 - an unreadable configuration names no store
        raise LoadRefused(UNAVAILABLE) from None
    if config._base_unreadable or config._overlay_unreadable:
        raise LoadRefused(UNAVAILABLE)
    return config


def _stores(config: Any) -> list[_Store]:
    """Every declared store, the Global store first. Refuses a store a provider replaces."""
    from kiro_crew.memory import MEMORY_DIR_NAME, memory_dir
    from kiro_crew.memory_provider.resolver import builtin_background_allowed
    from kiro_crew.memory_stores import (
        DEFAULT_MEMORY_STORE,
        MEMORY_DB_FILE,
        active_store_names,
        owned_store_path,
        usable_store_names,
    )

    active = set(active_store_names(config))
    names = sorted(usable_store_names(config.memory_stores) - {DEFAULT_MEMORY_STORE})
    found: list[_Store] = []
    for name in (DEFAULT_MEMORY_STORE, *names):
        store = "" if name == DEFAULT_MEMORY_STORE else name
        if not builtin_background_allowed(store or None, config):
            raise LoadRefused(PROVIDER_MANAGED)
        database = owned_store_path(name)
        if database is None or database.name != MEMORY_DB_FILE:
            raise LoadRefused(UNAVAILABLE)
        record = config.memory_stores.get(name) if store else None
        member_id = getattr(record, "owner_member_id", "") or ""
        label = (
            records.store_label(store, member_id, getattr(record, "memory_version", 1))
            if name in active
            else None
        )
        documents = database.parent / MEMORY_DIR_NAME if store else memory_dir()
        found.append(_Store(name, member_id, label, database, documents))
    return found


def _seeded(store: _Store) -> dict[str, str]:
    """The two documents as a store with nothing saved holds them (:mod:`.kinds`)."""
    from kiro_crew.memory import PREFERENCES_FILE, PROJECTS_FILE

    if store.label == records.GLOBAL_STORE:
        return {
            filename: kinds.blank_documents(False, name)[0]
            for name, filename in zip(
                kinds.DOCUMENT_NAMES, (PREFERENCES_FILE, PROJECTS_FILE), strict=True
            )
        }
    return {name: str(text) for name, text in member_anchors({}).items()}


def _controls(audit_tool: str = "") -> str:
    """This Crew's own controls (:mod:`.control`) as a load's refusal code, or ``""``."""
    return _control_code(control.refusal(audit_tool=audit_tool))


def _control_code(refused: str) -> str:
    """The load's code for an answer of :func:`.control.refusal`."""
    return UNAVAILABLE if refused == control.UNREADABLE else refused


def _account_refusal(audit_tool: str) -> str:
    from kiro_crew import workload_identity

    if service._shared_crew():
        return SHARED_CREW
    if workload_identity.active():
        return NOT_SIGNED_IN
    # Before the sign-in is read or anything is listed: a Crew whose owner or
    # administrator turned account memory sync off asks the Kiro service nothing.
    return _controls(audit_tool)


def availability(migrating: bool | None, *, audit_tool: str = "") -> str:
    """Why this home cannot take a load now, or ``""``. Local reads only; blocking.

    *migrating* is the gateway's answer about its boot migration; ``None`` when memory
    has not started. *audit_tool* names a caller that acts on the answer, so a refusal
    by the security policy is written to the security event log.
    """
    from kiro_crew.memory_startup import MemoryStartupUnavailable, require_memory_ready

    if not control.host_can_restore():
        return UNSUPPORTED
    reason = _account_refusal(audit_tool)
    if reason:
        return reason
    if migrating is not False:
        return MIGRATION_RUNNING
    try:
        record = read_record()
        if record.get("state") == STATE_LOADED:
            return ALREADY_LOADED
        if record:
            return IN_PROGRESS if record["state"] == restore_record.STATE_PENDING else INTERRUPTED
        config = _load_config()
        stores = _stores(config)
        for store in stores:
            require_memory_ready(store.name)
        # One eligibility definition for discovery, staging and boot. It reads
        # pinned, closed database copies and never follows a document alias.
        restore_layout.fingerprint(config, stores)
    except LoadRefused as refusal:
        if refusal.code in (UNSUPPORTED, UNAVAILABLE):
            logger.info("memory load refused: %s (%s)", refusal.code, refusing_check(refusal))
        return refusal.code
    except (MemoryStartupUnavailable, ValueError, OSError, sqlite3.Error) as exc:
        # The type only: a message can carry a path.
        logger.info("memory load refused: %s (%s)", UNAVAILABLE, type(exc).__name__)
        return UNAVAILABLE
    return ""


def retry_of(reason: str) -> str:
    """How the page comes back from *reason*: ``"auto"``, ``"ask"`` or ``""``.

    ``"auto"`` for a reason that clears by itself, so the page asks again without the
    owner. ``"ask"`` for one the owner can change elsewhere (sign in, turn sync on, wait
    for the service), so the page offers a retry. ``""`` when there is nothing to retry.
    """
    if reason in CLEARS_ALONE:
        return "auto"
    return "" if not reason or reason in FINAL else "ask"


def terminal_restore_offered(reason: str) -> bool:
    """Whether the page may name the terminal command beside its own answer.

    The command builds a separate new home, so it stays an option when this home
    cannot take a load. It is not one on a host that cannot restore, in a Shared
    Crew, or while this Crew's own controls turn account sync off: the command
    refuses each of those itself.
    """
    return control.host_can_restore() and reason not in (SHARED_CREW, SYNC_OFF, SYNC_FORBIDDEN)


# ── the sign-in ──────────────────────────────────────────────────────────────


def _as_owner(
    action: Callable[[], _T], expected: str | None = None, *, wait: bool = True
) -> tuple[str, _T]:
    """Run *action* under the vault's sign-out lock, for a completed, usable sign-in.

    The terminal restore's own check and its own vault, so both read one sign-in.
    Blocking. A refusal carries a code and no text. With ``wait=False`` a lock that
    somebody else holds refuses with ``in_progress`` at once.
    """
    from kiro_crew import cli_setup_restore as owner_terminal
    from kiro_crew.auth.store import TokenStoreError

    try:
        return owner_terminal._as_signed_in_owner(
            owner_terminal.default_token_store(), action, expected, wait=wait
        )
    except owner_terminal._Refused as refusal:
        code = refusal.code if refusal.code in (SIGN_IN_CHANGED, IN_PROGRESS) else NOT_SIGNED_IN
        raise LoadRefused(code) from None
    except TokenStoreError:
        # The vault could not be locked or read. Nothing about the sign-in is known.
        raise LoadRefused(UNAVAILABLE) from None


async def _pinned_login(audit_tool: str = "") -> tuple[str, RestoreRemote]:
    """One captured credential, and the sign-in generation it belongs to.

    Each request the credential then sends asks this Crew's own controls again
    (:func:`.cloud.still_allowed`); *audit_tool* names the caller in a refusal's record.
    """
    from kiro_crew.memory_cloud_sync.restore import _login

    generation, _ = await asyncio.to_thread(_as_owner, lambda: None)
    remote = await _login()
    remote.audit_tool = audit_tool
    # A sign-out or another sign-in during the capture is another person's credential.
    await asyncio.to_thread(_as_owner, lambda: None, generation)
    return generation, remote


# ── listing ──────────────────────────────────────────────────────────────────


async def sources(migrating: bool | None) -> tuple[list[dict[str, Any]], str]:
    """The account's other instances, newest sync first, and why the list is empty.

    Each entry is ``{id, name, synced_at}``; ``name`` is ``""`` for a label that is not
    safe to show. Raises :class:`.cloud.CloudError` when the catalog cannot be read.
    """
    reason = await asyncio.to_thread(availability, migrating)
    if reason:
        return [], reason
    try:
        own = await asyncio.to_thread(sync_instance.recorded, service._dir())
    except (ValueError, cloud.CloudError):
        return [], UNAVAILABLE
    try:
        _, remote = await _pinned_login()
    except LoadRefused as refusal:
        return [], refusal.code
    try:
        catalog = await remote.catalog()
    except cloud.SyncRefused as refused:
        # Turned off, or forbidden, while the list was being read.
        return [], _control_code(refused.kind)
    return _source_entries(catalog, own.id if own else None)


def _source_entries(
    catalog: dict[str, tuple[str, int | None]], exclude: str | None = None
) -> tuple[list[dict[str, Any]], str]:
    found = [
        {"id": instance_id, "name": safe_label(label), "synced_at": synced_at}
        for instance_id, (label, synced_at) in catalog.items()
        if instance_id != exclude
    ]
    found.sort(key=lambda entry: (-(entry["synced_at"] or 0), entry["id"]))
    return found, "" if found else NO_INSTANCES


async def _launch_catalog() -> tuple[str, RestoreRemote, dict[str, tuple[str, int | None]]]:
    # The parent is not the destination. Neither its local restore state nor its
    # own registration excludes an account source from a new Crew's catalog.
    audit = "memory_cloud_restore_launch"
    reason = await asyncio.to_thread(_account_refusal, audit)
    if reason:
        raise LoadRefused(reason)
    generation, remote = await _pinned_login(audit)
    return generation, remote, await remote.catalog()


async def launch_sources() -> tuple[list[dict[str, Any]], str]:
    """List the pinned parent's account catalog without probing destination state."""
    try:
        generation, _, catalog = await _launch_catalog()
        await asyncio.to_thread(_as_owner, lambda: None, generation)
    except LoadRefused as refusal:
        return [], refusal.code
    except cloud.SyncRefused as refusal:
        return [], _control_code(refusal.kind)
    return _source_entries(catalog)


async def launch_source_owner(source_id: str) -> str:
    """Reauthorize a launch selection and return its portable KMS owner binding."""
    if not records.is_instance_id(source_id):
        raise LoadRefused(INVALID_INSTANCE)
    try:
        generation, remote, catalog = await _launch_catalog()
        if source_id not in catalog:
            raise LoadRefused(INVALID_INSTANCE)
        # GetMemory supplies the service-verified account binding; neither a UI
        # selection nor a host-local sign-in generation is portable to another Crew.
        owner = await remote.registered_owner(source_id)
        await asyncio.to_thread(_as_owner, lambda: None, generation)
        return owner
    except cloud.SyncRefused as refusal:
        raise LoadRefused(_control_code(refusal.kind)) from None


# ── the load ─────────────────────────────────────────────────────────────────

_active_load: asyncio.Task[dict[str, Any]] | None = None


async def load(instance_id: str, migrating: bool | None) -> dict[str, Any]:
    """Once confirmed, the gateway owns the load, even if the browser disconnects."""
    global _active_load
    if not records.is_instance_id(instance_id) or len(instance_id) != 32:
        raise LoadRefused(INVALID_INSTANCE)
    if _active_load is not None and not _active_load.done():
        raise LoadRefused(IN_PROGRESS)

    async def locked() -> dict[str, Any]:
        async with service.store_lock():
            return await _load(instance_id, migrating)

    def finished(task: asyncio.Task[dict[str, Any]]) -> None:
        global _active_load
        if _active_load is task:
            _active_load = None
        if not task.cancelled():
            task.exception()  # A disconnected caller may not be awaiting the result.

    _active_load = asyncio.create_task(locked())
    _active_load.add_done_callback(finished)
    return await asyncio.shield(_active_load)


def _registered(source: str) -> sync_instance.Instance:
    instance = sync_instance.recorded(service._dir())
    if (
        instance is None
        or not instance.owner_binding
        or instance.first_sign_in
        or instance.credential_pin
    ):
        raise LoadRefused(SYNC_PENDING)
    if instance.id == source:
        raise LoadRefused(OWN_INSTANCE)
    if instance.source_id:
        raise LoadRefused(ALREADY_LOADED)
    return instance


def _pin(generation: str) -> str:
    return hashlib.sha256(generation.encode()).hexdigest()


@dataclass(frozen=True)
class _Built:
    """A closed, flushed stage and what its snapshot said."""

    version: str
    revisions: dict[str, int]
    added: int  # crewmates this home did not have
    binding: str  # the empty destination layout the stage was built for
    digest: str


class _Staging:
    """What one load holds on disk: the pinned parent, a scratch tree, the raw download.

    Every step runs in a worker thread through :meth:`run`, one at a time. Leaving takes
    the same lock, so a load cancelled while a step is still in its thread waits there
    for that step and then removes the tree: it never deletes under a builder, and a
    step that had not started finds the staging closed and touches nothing.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scope = ExitStack()
        self._closed = False
        self._parent = -1
        self._scratch = Path()
        self._raw: BinaryIO | None = None

    async def run(self, step: Callable[..., _T], *args: Any) -> _T:
        def locked() -> _T:
            with self._lock:
                if self._closed:
                    raise LoadRefused(UNAVAILABLE)
                return step(*args)

        return await asyncio.to_thread(locked)

    def open(self) -> None:
        from kiro_crew.snapshot import scratch_tree

        # No cleartext stage on an unsupported host. The original parent stays pinned
        # until publication: a swapped parent must never acquire the confirmed stage.
        self._parent = self._scope.enter_context(pinned_generation_parent())
        self._scratch = self._scope.enter_context(scratch_tree("crew-memory-load-"))
        self._raw = self._scope.enter_context(tempfile.TemporaryFile(dir=self._scratch))

    def close(self) -> None:
        """Remove everything that was not published. Blocking; waits for a running step."""
        with self._lock:
            self._closed = True
            self._scope.close()

    async def write(self, chunk: bytes) -> None:
        """Keep one downloaded chunk. The download waits here for the disk."""
        assert self._raw is not None
        if await self.run(self._raw.write, chunk) != len(chunk):
            raise OSError("short write to the download staging file")

    def build(self, instance_id: str) -> _Built:
        """Decode the download and build the whole generation, flushed and measured."""
        assert self._raw is not None
        self._raw.seek(0)
        rows = _Rows()
        version, revisions = materialize(self._raw, instance_id, None, rows=rows)
        stage = self._scratch / "generation"
        stage.mkdir(mode=0o700)
        config = _load_config()
        stores = _stores(config)
        binding = restore_layout.fingerprint(config, stores)
        added = restore_layout.build(
            stage, rows.groups, config, stores, expected_fingerprint=binding
        )
        # Flushed and hashed here, so that only a receipt and one rename stand between
        # the service's last answer and publication.
        _flush_home(stage)
        with _directory(stage) as staged:
            digest = restore_record.tree_digest(staged)
        return _Built(version, revisions, added, binding, digest)

    def publish(
        self,
        own: sync_instance.Instance,
        source: str,
        owner: str,
        generation: str,
        built: _Built,
    ) -> None:
        """Write the receipt and give the stage its published name. Under the sign-out lock."""
        from kiro_crew.atomic_write import atomic_write_at

        if read_record() or own != _registered(source):
            raise LoadRefused(IN_PROGRESS)
        stage = self._scratch / "generation"
        with (
            pinned_generation_parent() as parent,
            _directory(self._scratch) as work,
            _directory(stage) as staged,
        ):
            if not os.path.samestat(os.fstat(parent), os.fstat(self._parent)):
                raise LoadRefused(UNAVAILABLE)
            control = os.fstat(parent)
            meta = dict(
                control=[control.st_dev, control.st_ino],
                source_id=source,
                destination=own.id,
                version=built.version,
                revisions=built.revisions,
                owner=owner,
                login=_pin(generation),
                binding=built.binding,
                count=len(built.revisions),
                confirmed_at=time.time(),
                digest=built.digest,
            )
            atomic_write_at(
                staged, restore_record.RECORD_FILE, json.dumps(meta), fsync=True, mode=0o600
            )
            os.fsync(staged)
            rename_noreplace(stage.name, "pending", src_dir_fd=work, dst_dir_fd=parent)
            os.fsync(parent)


@asynccontextmanager
async def _staging() -> AsyncIterator[_Staging]:
    """One load's staging, opened and removed in worker threads, cancelled or not."""
    staging = _Staging()
    try:
        await staging.run(staging.open)
        yield staging
    finally:
        # Shielded: a cancellation delivered here ends this wait only. Unshielded it
        # would also drop a removal still queued for a thread, and leave the tree.
        await asyncio.shield(asyncio.to_thread(staging.close))


async def _load(instance_id: str, migrating: bool | None) -> dict[str, Any]:
    reason = await asyncio.to_thread(availability, migrating, audit_tool=AUDIT_LOAD)
    if reason:
        raise LoadRefused(reason)
    own = await asyncio.to_thread(_registered, instance_id)
    generation, remote = await _pinned_login(AUDIT_LOAD)
    try:
        return await _staged(instance_id, own, generation, remote)
    except cloud.SyncRefused as refused:
        # Turned off, or forbidden, after the load began: the request was not sent,
        # the stage is discarded, and the load ends as one refused at its start does.
        raise LoadRefused(_control_code(refused.kind)) from None


async def _staged(
    instance_id: str, own: sync_instance.Instance, generation: str, remote: Any
) -> dict[str, Any]:
    """Download, build and publish the stage of one load, under its pinned login."""
    global _boot_failure
    async with _staging() as staging:
        owner = await remote.download(instance_id, staging.write)
        if not records.is_owner_binding(owner) or own.owner_binding != owner:
            raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)
        built = await staging.run(staging.build, instance_id)
        # The last questions for the Kiro service, asked of the finished stage: the
        # source still holds exactly these revisions, it and this home's registration
        # belong to one owner. A gateway start asks none of them again.
        confirmed = await remote.verify_unchanged(
            instance_id, built.version, record_revisions=built.revisions
        )
        if confirmed != owner or await remote.registered_owner(own.id) != owner:
            raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)
        await staging.run(
            _as_owner,
            lambda: staging.publish(own, instance_id, owner, generation, built),
            generation,
        )
    _boot_failure = None
    return dict(
        status="restart_required",
        instanceId=instance_id,
        importedRecords=len(built.revisions),
        loaded=len(built.revisions),
        crewmates_added=built.added,
    )


def _activate(record: dict[str, Any], lock: GatewayLock) -> None:
    """Boot only: caller holds GatewayLock, before starting stores, HTTP or sync.

    Local reads and one rename. Nothing here asks the Kiro service or waits for it: the
    stage was verified against the service when it was confirmed, and what could change
    on this machine since is compared with the receipt below.
    """
    from kiro_crew import workload_identity

    if service._shared_crew() or workload_identity.active():
        raise LoadRefused(UNSUPPORTED)
    # A stage is memory fetched from the account. Turned off or forbidden since it was
    # confirmed, it is not published.
    refused = _controls(AUDIT_ACTIVATE)
    if refused:
        raise LoadRefused(refused)
    # A stage confirmed more than the limit away from this clock, in either direction,
    # is not published: its age cannot be shown to be within the limit.
    confirmed = record.get("confirmed_at")
    if (
        isinstance(confirmed, bool)
        or not isinstance(confirmed, (int, float))
        or not abs(time.time() - confirmed) <= STAGE_MAX_AGE_SECS
    ):
        raise LoadRefused(STAGE_EXPIRED)
    # The sign-in the stage was verified under, read from the vault alone. A sign-out,
    # or any sign-in since confirmation, leaves the stage unpublished. A start never
    # waits for the vault: a restore in a terminal keeps this lock for its whole
    # download, and the stage is still there for the next start.
    generation, _ = _as_owner(lambda: None, wait=False)
    if _pin(generation) != record["login"]:
        raise LoadRefused(SIGN_IN_CHANGED)

    def publish() -> None:
        own = _registered(record["source_id"])
        if (own.id, own.owner_binding) != (record["destination"], record["owner"]):
            raise LoadRefused(SIGN_IN_CHANGED)
        stores = _stores(_load_config())
        with pinned_generation_parent() as parent, restore_layout.destination_fence(stores):
            control = os.fstat(parent)
            if (
                not lock.owns_home(service._dir().parent)
                or [control.st_dev, control.st_ino] != record["control"]
                or service._shared_crew()
            ):
                raise LoadRefused(UNAVAILABLE)
            config = _load_config()
            if (
                _stores(config) != stores
                or restore_layout.fingerprint(config, stores) != record["binding"]
            ):
                raise LoadRefused(NOT_EMPTY)
            fd = os.open("pending", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                if (
                    {**restore_record.read_at(fd), "state": restore_record.STATE_PENDING} != record
                    or restore_record.tree_digest(fd) != record["digest"]
                    or not os.path.samestat(
                        os.fstat(fd), os.stat("pending", dir_fd=parent, follow_symlinks=False)
                    )
                ):
                    raise LoadRefused(UNAVAILABLE)
                rename_noreplace("pending", "active", src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
            finally:
                os.close(fd)

    _as_owner(publish, generation, wait=False)


# Boot diagnostics are scoped to this gateway instance. A rejected confirmation
# is not replayed; a refusal that can clear on its own (a writer still holding a store,
# an unreadable file) retains the same stage for the next boot.
_boot_failure: tuple[Path, dict[str, Any]] | None = None


def activation_failure() -> dict[str, Any]:
    if _boot_failure and _boot_failure[0] == service._dir():
        return _boot_failure[1]
    return {}


def activate_pending(lock: GatewayLock) -> None:
    from kiro_crew.snapshot import scratch_tree

    global _boot_failure
    _boot_failure = None
    if not lock.owns_home(service._dir().parent):
        raise LoadRefused(IN_PROGRESS)
    record = read_record()
    if record.get("state") != restore_record.STATE_PENDING:
        return
    try:
        _activate(record, lock)
        return
    except LoadRefused as exc:
        reason = exc.code
    except cloud.CloudError as exc:
        # Raised by the read of this home's own instance record, never by a request:
        # the record does not carry the registration the stage was confirmed for.
        reason = "account_unverified" if exc.kind == cloud.KIND_ACCOUNT_UNVERIFIED else UNAVAILABLE
    except (ValueError, OSError):
        reason = UNAVAILABLE
    if reason not in STAGE_KEPT:
        # A fresh selection is required. Unpublish precisely this request into
        # a private disposable scratch tree; never delete a caller-supplied path.
        with (
            pinned_generation_parent() as parent,
            scratch_tree("crew-memory-refused-") as scratch,
            _directory(scratch) as work,
        ):
            if read_record() != record or not lock.owns_home(service._dir().parent):
                raise LoadRefused(UNAVAILABLE)
            rename_noreplace("pending", "refused", src_dir_fd=parent, dst_dir_fd=work)
            os.fsync(parent)
    _boot_failure = service._dir(), dict(
        status="activation_failed",
        reason=reason,
        stage_kept=reason in STAGE_KEPT,
        instanceId=record["source_id"],
        importedRecords=record["count"],
    )
    logger.warning("Memory generation stayed unpublished: %s", reason)
