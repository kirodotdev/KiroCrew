"""Stage an owner-confirmed import, then select the closed generation at exclusive boot.

The serving gateway never opens a live database for writing here. Both confirmation
and activation verify the source version and sign-in. A single no-replace rename
publishes the roster, every store, documents and receipt. The vault, singleton lock,
service home and the registered destination id stay at their original paths.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.gateway_lock import GatewayLock
from kiro_crew.memory_cloud_sync import cloud
from kiro_crew.memory_cloud_sync import instance as sync_instance
from kiro_crew.memory_cloud_sync import records, restore_layout, restore_record, service
from kiro_crew.memory_cloud_sync.restore import _directory, _flush_home
from kiro_crew.memory_cloud_sync.restore_record import STATE_LOADED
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
    from kiro_crew.memory import (
        _DEFAULT_PREFERENCES,
        _DEFAULT_PROJECTS,
        PREFERENCES_FILE,
        PROJECTS_FILE,
    )

    if store.label == records.GLOBAL_STORE:
        return {PREFERENCES_FILE: _DEFAULT_PREFERENCES, PROJECTS_FILE: _DEFAULT_PROJECTS}
    return {name: str(text) for name, text in member_anchors({}).items()}


def availability(migrating: bool | None) -> str:
    """Why this home cannot take a load now, or ``""``. Local reads only; blocking.

    *migrating* is the gateway's answer about its boot migration; ``None`` when memory
    has not started.
    """
    from kiro_crew import workload_identity
    from kiro_crew.memory_startup import MemoryStartupUnavailable, require_memory_ready

    if os.name != "posix":
        return UNSUPPORTED
    if service._shared_crew():
        return SHARED_CREW
    if workload_identity.active():
        return NOT_SIGNED_IN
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


# ── the sign-in ──────────────────────────────────────────────────────────────


def _as_owner(action: Callable[[], _T], expected: str | None = None) -> tuple[str, _T]:
    """Run *action* under the vault's sign-out lock, for a completed, usable sign-in.

    The terminal restore's own check and its own vault, so both read one sign-in.
    Blocking. A refusal carries a code and no text.
    """
    from kiro_crew import cli_setup_restore as owner_terminal

    try:
        return owner_terminal._as_signed_in_owner(
            owner_terminal.default_token_store(), action, expected
        )
    except owner_terminal._Refused as refusal:
        code = SIGN_IN_CHANGED if refusal.code == SIGN_IN_CHANGED else NOT_SIGNED_IN
        raise LoadRefused(code) from None


async def _pinned_login() -> tuple[str, Any]:
    """One captured credential, and the sign-in generation it belongs to."""
    from kiro_crew.memory_cloud_sync.restore import _login

    generation, _ = await asyncio.to_thread(_as_owner, lambda: None)
    remote = await _login()
    # A sign-out or another sign-in during the capture is another person's credential.
    await asyncio.to_thread(_as_owner, lambda: None, generation)
    return generation, remote


# ── listing ──────────────────────────────────────────────────────────────────


async def sources(migrating: bool | None) -> tuple[list[dict[str, Any]], str]:
    """The account's other instances, newest sync first, and why the list is empty.

    Each entry is ``{id, name, synced_at}``; ``name`` is ``""`` for a label that is not
    safe to show. Raises :class:`.cloud.CloudError` when the catalog cannot be read.
    """
    from kiro_crew.memory_cloud_sync.restore_remote import safe_label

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
    catalog = await remote.catalog()
    found = [
        {"id": instance_id, "name": safe_label(label), "synced_at": synced_at}
        for instance_id, (label, synced_at) in catalog.items()
        if own is None or instance_id != own.id
    ]
    found.sort(key=lambda entry: (-(entry["synced_at"] or 0), entry["id"]))
    return found, "" if found else NO_INSTANCES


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


async def _load(instance_id: str, migrating: bool | None) -> dict[str, Any]:
    from kiro_crew.snapshot import scratch_tree

    global _boot_failure
    reason = await asyncio.to_thread(availability, migrating)
    if reason:
        raise LoadRefused(reason)
    own = await asyncio.to_thread(_registered, instance_id)
    generation, remote = await _pinned_login()
    # No cleartext stage on an unsupported host. Keep the original parent pin
    # until confirmation; a swapped parent must never acquire the confirmed stage.
    with (
        pinned_generation_parent() as original_parent,
        scratch_tree("crew-memory-load-") as scratch,
        tempfile.TemporaryFile(dir=scratch) as raw,
    ):
        owner = await remote.download(instance_id, raw)
        if not records.is_owner_binding(owner) or own.owner_binding != owner:
            raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)
        raw.seek(0)
        rows = _Rows()
        version, revisions = await asyncio.to_thread(materialize, raw, instance_id, None, rows=rows)
        stage = scratch / "generation"
        stage.mkdir(mode=0o700)

        def prepare() -> tuple[int, str]:
            config = _load_config()
            stores = _stores(config)
            binding = restore_layout.fingerprint(config, stores)
            return (
                restore_layout.build(
                    stage, rows.groups, config, stores, expected_fingerprint=binding
                ),
                binding,
            )

        added, binding = await asyncio.to_thread(prepare)
        confirmed = await remote.verify_unchanged(instance_id, version, record_revisions=revisions)
        if confirmed != owner or await remote.registered_owner(own.id) != owner:
            raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)

        def confirm() -> None:
            from kiro_crew.atomic_write import atomic_write_at

            if read_record() or own != _registered(instance_id):
                raise LoadRefused(IN_PROGRESS)
            with (
                pinned_generation_parent() as parent,
                _directory(scratch) as work,
                _directory(stage) as staged,
            ):
                if not os.path.samestat(os.fstat(parent), os.fstat(original_parent)):
                    raise LoadRefused(UNAVAILABLE)
                control = os.fstat(parent)
                meta = dict(
                    control=[control.st_dev, control.st_ino],
                    source_id=instance_id,
                    destination=own.id,
                    version=version,
                    revisions=revisions,
                    owner=owner,
                    login=_pin(generation),
                    binding=binding,
                    count=len(revisions),
                    confirmed_at=time.time(),
                    digest=restore_record.tree_digest(staged),
                )
                atomic_write_at(
                    staged, restore_record.RECORD_FILE, json.dumps(meta), fsync=True, mode=0o600
                )
                _flush_home(stage)
                rename_noreplace(stage.name, "pending", src_dir_fd=work, dst_dir_fd=parent)
                os.fsync(parent)

        await asyncio.to_thread(_as_owner, confirm, generation)
    _boot_failure = None
    return dict(
        status="restart_required",
        instanceId=instance_id,
        importedRecords=len(revisions),
        loaded=len(revisions),
        crewmates_added=added,
    )


def _activate(record: dict[str, Any], lock: GatewayLock) -> None:
    """Boot only: caller holds GatewayLock, before starting stores, HTTP or sync."""
    from kiro_crew import workload_identity

    if service._shared_crew() or workload_identity.active():
        raise LoadRefused(UNSUPPORTED)

    async def verify() -> str:
        generation, remote = await _pinned_login()
        if _pin(generation) != record["login"]:
            raise LoadRefused(SIGN_IN_CHANGED)
        owner = await remote.verify_unchanged(
            record["source_id"], record["version"], record_revisions=record["revisions"]
        )
        if (
            owner != record["owner"]
            or await remote.registered_owner(record["destination"]) != owner
        ):
            raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)
        return generation

    generation = asyncio.run(verify())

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

    _as_owner(publish, generation)


# Boot diagnostics are scoped to this gateway instance. A rejected confirmation
# is not replayed; a transient failure retains the same stage for the next boot.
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
        reason = {
            cloud.KIND_CONFLICT: "source_changed",
            cloud.KIND_ACCOUNT_UNVERIFIED: "account_unverified",
            cloud.KIND_NOT_FOUND: "not_found",
            cloud.KIND_FORBIDDEN: "forbidden",
            cloud.KIND_GONE: "snapshot_expired",
            cloud.KIND_SIGN_IN: NOT_SIGNED_IN,
        }.get(exc.kind, "cloud_unavailable")
    except (ValueError, OSError):
        reason = UNAVAILABLE
    if reason not in (IN_PROGRESS, SYNC_PENDING, UNAVAILABLE, "cloud_unavailable"):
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
        instanceId=record["source_id"],
        importedRecords=record["count"],
    )
    logger.warning("Memory generation stayed unpublished: %s", reason)
