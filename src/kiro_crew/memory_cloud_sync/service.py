"""When a sync pass runs, and what it covers.

:func:`gateway_visit` is called from the gateway's memory repair loop. A round runs
when one is due (:data:`ROUND_INTERVAL_SECS` after the last, longer after the cloud
said to stop), this Crew's own controls allow it (:mod:`.control`: the owner's
setting and the installed security policy) and Crew's vault holds a Kiro sign-in.
A round those controls refuse reads no sign-in and sends nothing. The Kiro service
decides whether the account and its organization allow memory sync and refuses
the round when they do not. The outcome is recorded in ``status.json`` beside the
state.

A round is one pass (:func:`.engine.sync_instance`) over the global store and each
crewmate's private store (:func:`.records.store_label`), into the instance's own
namespace. The first round registers the instance before sending any items. It leaves out:

* a Shared Crew, where the stores hold several people's memory and the sign-in is
  one person's;
* a store a memory provider replaces (``builtin_background_allowed``), whose own
  memory stays as it was until the owner switches back;
* everything while the boot migration still runs.

**One owner per home.** Every round pins one sign-in identity
(:func:`.cloud.identity_pin`) and verifies the instance registration's
server-derived owner binding before exchanging memory. A registration the service
did not finish is finished only by the sign-in that began it; its token may have
been renewed since. A restored home verifies its source before registering its own
fresh instance.

**A registration the service has not enrolled.** The service refuses item writes
(``forbidden``) under a registration made before it published snapshots, and enrolls
that registration when its owner writes it again. The record is otherwise written
after the pass, so a pass with anything to send would never reach that write. When an
item write is refused that way and the round read and owner-verified its registration,
the round writes the record once and runs the pass once more (:func:`_enrolls`). A
second refusal stops the round as before.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
import weakref
from pathlib import Path
from typing import Any

from kiro_crew.memory_cloud_sync import control
from kiro_crew.memory_cloud_sync import instance as sync_instance_id
from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync import state as sync_state
from kiro_crew.memory_cloud_sync.cloud import (
    AUDIT_ROUND,
    KIND_ACCOUNT_UNVERIFIED,
    KIND_CONFLICT,
    KIND_DISABLED,
    KIND_FORBIDDEN,
    KIND_SIGN_IN,
    STOPPING_KINDS,
    CloudError,
    CloudMemory,
    SyncRefused,
    UploadSession,
    stored_sign_in,
)
from kiro_crew.memory_cloud_sync.engine import HeldRemovalsChanged, PassResult
from kiro_crew.memory_cloud_sync.engine import apply_held_removals as engine_apply_held_removals
from kiro_crew.memory_cloud_sync.engine import sync_instance
from kiro_crew.memory_cloud_sync.local import InstanceLocal, StoreLocal
from kiro_crew.memory_provider.contract import ProviderError

logger = logging.getLogger("kiro_crew.memory_cloud_sync")

#: Seconds between two rounds.
ROUND_INTERVAL_SECS = 300.0
#: Seconds until the next round after the cloud was busy or unreachable.
RETRY_SECS = 900.0
#: Seconds until the next round after an answer only the person can change: no
#: usable sign-in, or memory sync turned off for the account or its organization.
REFUSED_RETRY_SECS = 3600.0
#: The instance record is written again at least this often, so readers see the
#: instance is still in use.
INSTANCE_RECORD_SECS = 24 * 3600.0
STATUS_FILE = sync_instance_id.STATUS_FILE
# What the status keeps about this instance's registry record, carried from round to round.
_RECORD_KEYS = ("instance_record_at", "instance_record_name")
#: The operations that write an item of the instance's namespace.
_ITEM_WRITES = frozenset(("PutMemory", "DeleteMemory"))
_REFUSED_KINDS = frozenset((KIND_SIGN_IN, KIND_ACCOUNT_UNVERIFIED, KIND_DISABLED, KIND_FORBIDDEN))


_STORE_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def store_lock() -> asyncio.Lock:
    """The lock rounds hold while they read or write the stores."""
    return _STORE_LOCKS.setdefault(asyncio.get_running_loop(), asyncio.Lock())


def _dir() -> Path:
    from kiro_crew.config.loader_locations import memory_cloud_sync_dir

    return memory_cloud_sync_dir()


def _read_status_for_update() -> dict[str, Any]:
    """Only a missing status is an empty starting point for a write."""
    try:
        raw = json.loads((_dir() / STATUS_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("cloud sync status is not an object")
    return raw


def read_status() -> dict[str, Any]:
    """The last round's record; ``{}`` when there is none or it cannot be read."""
    try:
        return _read_status_for_update()
    except (OSError, ValueError):
        return {}


def _write_status(status: dict[str, Any]) -> None:
    from kiro_crew import platform_compat
    from kiro_crew.atomic_write import atomic_write

    directory = _dir()
    platform_compat.make_owner_only_dir(directory)
    atomic_write(directory / STATUS_FILE, json.dumps(status, sort_keys=True), mode=0o600)


def _shared_crew() -> bool:
    try:
        from kiro_crew.shared_crew.preview import personal_memory_allowed

        return not personal_memory_allowed()
    except Exception:  # noqa: BLE001 - an unreadable switch reads as shared: nothing is sent
        return True


def _sign_in() -> str | None:
    """The vault's sign-in generation, or ``None`` when no sign-in can be read from it."""
    try:
        return stored_sign_in() or None
    except CloudError:
        return None


def _crew_version() -> str:
    try:
        from importlib.metadata import version

        return version("kirocrew")
    except Exception:  # noqa: BLE001 - the version is a label on the instance record only
        return ""


def targets() -> list[tuple[str, str, str]]:
    """``(store, member id, label)`` for each store a round sends; ``""`` is the global store."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_provider.resolver import builtin_background_allowed
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, active_store_names

    config = KiroCrewConfig.load()
    if config._base_unreadable or config._overlay_unreadable:
        raise ValueError("the store configuration could not be read")
    found: list[tuple[str, str, str]] = []
    for name in active_store_names(config):
        store = "" if name == DEFAULT_MEMORY_STORE else name
        record = config.memory_stores.get(name) if store else None
        member_id = getattr(record, "owner_member_id", "") or ""
        label = records.store_label(store, member_id, getattr(record, "memory_version", 1))
        if label is None or not builtin_background_allowed(store or None, config):
            continue
        found.append((store, member_id, label))
    return found


async def _sync(
    instance: sync_instance_id.Instance,
    sign_in: str,
    session: UploadSession,
    status: dict[str, Any],
) -> PassResult:
    """Register before any item write. Never discard a checkpoint to change accounts."""
    namespace = records.namespace_for_instance(instance.id)
    state = await asyncio.to_thread(sync_state.load, _state_path(instance))
    registry = CloudMemory(records.INSTANCES_NAMESPACE, session.call)
    # Open stores before touching the cloud. An inaccessible index must not be
    # mistaken for an empty store or advance a checkpoint.
    stores = await _open_stores()
    initial = not (state.sign_in or state.rows or state.cursor or status.get("instance_record_at"))
    update_revision = await _verify_registration(
        instance, sign_in, session, registry, status, initial
    )
    if state.sign_in != sign_in:
        state.sign_in = sign_in
        await asyncio.to_thread(state.save)

    local, memory = InstanceLocal(stores), CloudMemory(namespace, session.call)
    try:
        result = await sync_instance(local, memory, state)
    except CloudError as exc:
        if update_revision is None or not _enrolls(exc):
            raise
        # Once a round: a second refusal is raised and stops it.
        logger.info("cloud sync %s: an item write was refused; writing the registration", namespace)
        await _put_instance_record(instance, registry, status, expected_revision=update_revision)
        update_revision = None
        result = await sync_instance(local, memory, state)
    written = status.get("instance_record_at")
    stale = not isinstance(written, (int, float)) or time.time() - written >= INSTANCE_RECORD_SECS
    if update_revision is not None and (
        stale or result.changed_cloud or status.get("instance_record_name") != instance.name
    ):
        await _put_instance_record(instance, registry, status, expected_revision=update_revision)
    return result


def _enrolls(exc: CloudError) -> bool:
    """Whether *exc* is the service refusing an item write, which a registration write may end.

    Not a request this Crew's own controls stopped (:class:`.cloud.SyncRefused`):
    that one was never sent, and no registration is written for it. Not a refused
    read or listing either, which the service answers under any registration.
    """
    return (
        not isinstance(exc, SyncRefused)
        and exc.kind == KIND_FORBIDDEN
        and exc.operation in _ITEM_WRITES
    )


async def _verify_registration(
    instance: sync_instance_id.Instance,
    sign_in: str,
    session: UploadSession,
    registry: CloudMemory,
    status: dict[str, Any],
    initial: bool,
) -> int | None:
    """Return the revision eligible for a heartbeat, or None if just registered."""
    if instance.source_id is not None:
        source = await registry.registration(instance.source_id)
        if source.owner_binding != instance.owner_binding:
            raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
        if instance.first_sign_in is None:
            instance = await asyncio.to_thread(
                instance.pin_first_login, _dir(), session.credential_pin, sign_in
            )
    register = (
        initial
        and instance.first_sign_in == sign_in
        and instance.credential_pin == session.credential_pin
    )
    if register:
        try:
            await _put_instance_record(instance, registry, status, expected_revision=0)
        except CloudError as exc:
            if exc.kind != KIND_CONFLICT:
                raise
            # A prior create may have landed without returning its reply. Do not
            # overwrite it. Continue only with an owner-verified read of that id.
    # The same pinned identity must read this *destination* record, even after a
    # successful Put. An old server, copied registry, or changed tenant cannot pass.
    registration = await registry.registration(instance.id)
    await asyncio.to_thread(instance.confirm_owner, _dir(), registration.owner_binding)
    return None if register else registration.revision


async def _put_instance_record(
    instance: sync_instance_id.Instance,
    registry: CloudMemory,
    status: dict[str, Any],
    *,
    expected_revision: int,
) -> None:
    import socket

    payload = records.instance_input(
        instance.id,
        instance.name,
        host=socket.gethostname(),
        version=_crew_version(),
        synced_at=time.time(),
    )
    payload["expectedRevision"] = expected_revision
    await registry.put(payload)
    status["instance_record_at"] = time.time()
    status["instance_record_name"] = instance.name


def _round_instance(
    credential_pin: str, sign_in: str, status: dict[str, Any]
) -> sync_instance_id.Instance:
    """This home's instance for the round, minted or begun again when it has to be.

    A registration that never finished and that another sign-in began is replaced by
    one with a new id (:func:`.instance.begin_again`). What the status holds about the
    registry record belongs to the discarded id and is dropped first, on disk too:
    kept, it would make the new id look registered and its first round would skip the
    registration.
    """

    def forget() -> None:
        for key in _RECORD_KEYS:
            status.pop(key, None)
        _write_status(status)

    return sync_instance_id.begin_again(
        _dir(), credential_pin=credential_pin, sign_in=sign_in, forget=forget
    ) or sync_instance_id.load_or_create(_dir(), credential_pin=credential_pin, sign_in=sign_in)


async def _open_stores() -> list[StoreLocal]:
    """Every store a round covers, opened. An index that is not ready is not an empty store."""
    from kiro_crew.context import ContextBuilder

    stores: list[StoreLocal] = []
    for store, member_id, label in await asyncio.to_thread(targets):
        if store and await ContextBuilder.ensure_store(store) is None:
            raise ProviderError("Crew's memory index is not ready")
        stores.append(StoreLocal(store, label, member_id))
    return stores


def _instance_for_counts() -> sync_instance_id.Instance | None:
    try:
        return sync_instance_id.recorded(_dir())
    except (CloudError, ValueError, OSError):
        # A count without a verifiable local instance must not be displayed.
        return None


def _state_path(instance: sync_instance_id.Instance) -> Path:
    return _dir() / f"{records.namespace_for_instance(instance.id)}.json"


def _deletions_held(instance: sync_instance_id.Instance) -> int:
    """Deletions the last pass of *instance* kept from the account, as that pass reported."""
    status = read_status()
    owner, last = status.get("instance"), status.get("pass")
    if not isinstance(owner, dict) or owner.get("id") != instance.id or not isinstance(last, dict):
        return 0
    value = last.get("deletions_held")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def held() -> dict[str, Any]:
    """The held batch of this instance, read from its sync state when asked.

    ``removals`` is how many of its members the account confirmed removed, which is
    what the owner's action deletes here; ``unconfirmed`` how many an erase only
    intends to delete, which no action deletes; ``batch`` its id
    (:meth:`.state.SyncState.held_id`), which the owner's action sends back, and
    ``source`` what held it (``listing`` or ``erase``); zero and empty for none. No
    round has to run or be allowed for this: the state is the only place a held
    batch is kept. ``deletions`` is what the last pass kept from the account.
    """
    answer: dict[str, Any] = {
        "removals": 0,
        "unconfirmed": 0,
        "deletions": 0,
        "batch": "",
        "source": "",
    }
    instance = _instance_for_counts()
    if instance is None:
        return answer
    answer["deletions"] = _deletions_held(instance)
    try:
        state = sync_state.load(_state_path(instance))
    except ValueError:
        return answer
    if state.held_batch is not None:
        members = state.held_rows()
        confirmed = sum(1 for row in members if row.confirmed)
        answer.update(
            removals=confirmed,
            unconfirmed=len(members) - confirmed,
            batch=state.held_id(),
            source=state.held_batch.source,
        )
    return answer


async def apply_held_removals(batch: str) -> int:
    """Delete on this machine the memories of the held batch *batch*; how many.

    The owner's one action on a held batch (:func:`.engine.apply_held_removals`). It
    holds the lock rounds hold and asks the Kiro service nothing, so it needs no
    sign-in and does not ask the owner's sync setting: this only finishes what the
    owner confirmed. Only members the account confirmed removed are deleted; the
    ones an erase only intends stay, and :func:`held` counts them afterwards. A
    Shared Crew, whose stores hold several people's memory, is refused.

    *batch* is the id :func:`held` gave the owner. When the state holds another
    batch, or none, nothing is deleted and
    :class:`.engine.HeldRemovalsChanged` is raised, so the owner is shown the count
    again before anything is applied.
    """
    async with store_lock():
        if await asyncio.to_thread(_shared_crew):
            raise ValueError("shared_crew")
        instance = await asyncio.to_thread(sync_instance_id.recorded, _dir())
        if instance is None:
            raise HeldRemovalsChanged
        state = await asyncio.to_thread(sync_state.load, _state_path(instance))
        applied = await engine_apply_held_removals(
            InstanceLocal(await _open_stores()), state, batch
        )
        logger.info("cloud sync %s: the owner applied %d held removals", instance.id, applied)
        return applied


async def run_round() -> dict[str, Any]:
    """Run and record a personal-home pass. A refused home is left untouched."""
    async with store_lock():
        if await asyncio.to_thread(_shared_crew):
            return {"stopped": "shared_crew"}
        return await _run_round()


async def _run_round() -> dict[str, Any]:
    previous = await asyncio.to_thread(_read_status_for_update)
    status: dict[str, Any] = {"started_at": time.time(), "stopped": ""}
    for key in _RECORD_KEYS:
        if key in previous:
            status[key] = previous[key]
    # This Crew's own controls come first: a refused round reads no sign-in, signs
    # nothing and sends nothing.
    refused = await asyncio.to_thread(control.refusal, audit_tool=AUDIT_ROUND)
    sign_in = None if refused else await asyncio.to_thread(_sign_in)
    status["sign_in"] = sign_in or ""
    if refused:
        status["stopped"] = refused
    elif sign_in is None:
        status["stopped"] = KIND_SIGN_IN
    else:
        try:
            session = await UploadSession.from_login()
            if (await asyncio.to_thread(_sign_in)) != sign_in:
                raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
            instance = await asyncio.to_thread(
                _round_instance, session.credential_pin, sign_in, status
            )
            status["instance"] = {"id": instance.id, "name": instance.name}
            result = await _sync(instance, sign_in, session, status)
            status["pass"] = result.to_json()
            logger.info(
                "cloud sync %s: sent %d, deleted %d there, deleted %d here for the person",
                instance.id,
                result.pushed,
                result.pushed_removed,
                result.removed_here,
            )
        except SyncRefused as exc:
            # The setting or the policy changed while the round ran. Nothing more was
            # sent, and the round ends as one refused at its start does.
            status["stopped"] = exc.kind
        except CloudError as exc:
            status["error"] = exc.kind
            if exc.kind in STOPPING_KINDS:
                status["stopped"] = exc.kind
        except (ProviderError, ValueError, OSError, sqlite3.Error) as exc:
            # The instance's memory, state or identity could not be read.
            status["error"] = f"local:{type(exc).__name__}"
            logger.warning("cloud sync round skipped: %s", type(exc).__name__)
    stopped = status["stopped"]
    if stopped:
        logger.info("cloud sync round stopped: %s", stopped)
    wait = (
        REFUSED_RETRY_SECS
        if stopped in _REFUSED_KINDS or stopped in control.REFUSALS
        else RETRY_SECS if stopped else ROUND_INTERVAL_SECS
    )
    status["finished_at"] = time.time()
    status["next_round_at"] = status["finished_at"] + wait
    await asyncio.to_thread(_write_status, status)
    return status


async def gateway_visit(orchestrator: Any) -> bool:
    """Run a round when one is due; whether one ran.

    Called from the gateway's memory repair loop.
    """
    migration = getattr(orchestrator, "_auto_migrate_task", None)
    if migration is not None and not migration.done():
        return False
    if await asyncio.to_thread(_shared_crew):
        return False
    status = await asyncio.to_thread(read_status)
    due = status.get("next_round_at")
    if isinstance(due, (int, float)) and not isinstance(due, bool) and time.time() < due:
        stopped = status.get("stopped")
        if stopped in control.REFUSALS:
            # Waiting on this Crew's own controls: the wait ends when they allow it.
            if await asyncio.to_thread(control.refusal):
                return False
        elif stopped not in _REFUSED_KINDS:
            return False
        # Waiting on the person: a sign-in made since ends the wait.
        elif (await asyncio.to_thread(_sign_in) or "") == status.get("sign_in", ""):
            return False
    return (await run_round()).get("stopped") != "shared_crew"
