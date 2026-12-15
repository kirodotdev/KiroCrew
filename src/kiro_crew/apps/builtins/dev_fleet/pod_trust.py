"""Which checkout a Dev Fleet pod start may boot: one the owner registered.

A pod runs its worktree's code outside the agent sandbox. So every Dev Fleet start
(the dashboard's Up and Restart, the agent ``pod_up`` and ``pod_restart`` tools)
passes :func:`start_refusal` first, which asks whether the main checkout is one the
owner registered. A checkout set by ``KIROCREW_DEVFLEET_REPO`` or
``dev_fleet.repo_path`` is registered by the owner's own setting, and the checkout
this gateway runs from is too. A checkout Dev Fleet only DISCOVERED is registered
when the gateway recorded it.

The record is this app's sealed record (App Kit seam level 54): one JSON object,
``dev-fleet.record.json``, in the data home's ``host-exec-grants/`` folder, which every
sandbox mounts read-only, the Dev Fleet backend's included, and which only the gateway
writes. The gateway reads and writes it through ``ctx.sealed_record``; the spawned
backend reads it with the backend SDK's ``read_sealed_record`` (``_host.read_record``,
``_host.write_record``). A record that exists and cannot be read as one
(``SealedRecordUnreadable``) reads as ``{}``: it registers no checkout, and it is not
"no record", so nothing is written over it.

First run: the first time the gateway wires Dev Fleet's hooks on a host, whatever
turned it on (the dashboard, ``kirocrew app enable`` while the gateway was stopped, or
the grant prompt), :func:`mark_fresh_baseline` writes an empty record, so no
discovered checkout is trusted until the owner registers one by a setting. A missing
record is a first run: by the time any of this app's code runs at an enable, the
owner's grant is already there, so the grant cannot tell an enable from a start that
follows one, and nothing here reads it. The only checkout a step writes into the
record is one the old record below already named.

The record before the seam: the app kept it as a file of its own in the same folder,
``dev-fleet.pod-trust.json``. The baseline first copies that file into the sealed
record once (:func:`_settle`), so a host whose old record was empty still trusts no
discovered checkout after the update. The file is read without following a link and
never written or deleted. Until the copy lands every read falls back to it, so only a
host with neither the record nor the file reads as having no record.

The worktree's own files (source and ``.venv``) are agent-writable by design, as the
app's description says, so this module does not vouch for them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from typing import Any

from kiro_crew.apps.builtins.dev_fleet import repository
from kiro_crew.apps.builtins.dev_fleet._host import (
    HostUnavailable,
    SealedRecordUnreadable,
    data_home,
    is_link_or_junction,
    read_bytes_nofollow,
    read_record,
    write_record,
)
from kiro_crew.apps.builtins.dev_fleet._vendored import GRANTS_LEAF
from kiro_crew.apps.builtins.dev_fleet.thread_pool import blocking_executor

logger = logging.getLogger("kirocrew.app.dev-fleet.pod-trust")

APP_NAME = "dev-fleet"
#: The file the record was before the sealed record held it, in the same folder.
_LEGACY_STORE_NAME = f"{APP_NAME}.pod-trust.json"
#: One writer process (the gateway), several threads; each write is a check-then-write.
_WRITE_LOCK = threading.Lock()


def _sealed_store() -> dict[str, Any] | None:
    """The sealed record, ``{}`` when it cannot be read as one, or None when there is none.

    ``SealedRecordUnreadable`` (a link, a hardlinked or non-regular file, over the cap,
    not a JSON object), and a process that cannot read the record at all, read as
    ``{}``: "cannot read" must never pass for "none yet", which the baseline takes for
    a first run.
    """
    try:
        record = read_record()
    except (SealedRecordUnreadable, OSError, LookupError, ValueError, HostUnavailable):
        return {}
    return record if record is None or isinstance(record, dict) else {}


def _legacy_store() -> dict[str, Any] | None:
    """The record as the app kept it before the seam, ``{}`` when it cannot be read as one,
    or None when there is no such file. Read only: nothing here writes or deletes it.

    ``<data home>/host-exec-grants/dev-fleet.pod-trust.json``, the data home being the
    context's ``data_home`` in the gateway. A link at the folder or at the file, a file
    the gateway's no-follow read refuses (hardlinked, not a regular file, outside the
    folder, unreadable or over its cap), and one that is not a JSON object all read as
    ``{}``: the file is there, so it is not "no record", and it registers nothing.
    """
    try:
        grants = data_home() / GRANTS_LEAF
        path = grants / _LEGACY_STORE_NAME
        if is_link_or_junction(grants) or is_link_or_junction(path):
            return {}
        try:
            os.lstat(path)
        except FileNotFoundError:
            return None
        data = read_bytes_nofollow(str(path), within_root=str(grants))
        record = json.loads(data.decode("utf-8")) if data is not None else None
    except Exception:  # noqa: BLE001 - a file that is there but cannot be read is unreadable
        return {}
    return record if isinstance(record, dict) else {}


def _read_store() -> dict[str, Any] | None:
    """The record, ``{}`` when it is unreadable, or None when there is none yet.

    The sealed record, or with none the file it replaced (:func:`_legacy_store`), so
    only a host with neither reads as having no record.
    """
    record = _sealed_store()
    return record if record is not None else _legacy_store()


def _write_store(data: dict[str, Any]) -> None:
    """Replace the sealed record with *data*. GATEWAY ONLY; raises ``OSError`` when it did
    not land, the folder being created owner-only on the first write."""
    write_record(data)


def _settle() -> dict[str, Any] | None:
    """The record after the file it replaced is copied into the sealed record once.

    GATEWAY ONLY, under ``_WRITE_LOCK``: the first step of :func:`mark_fresh_baseline`,
    so it runs on every path to the baseline. With a sealed record
    already there, readable or not, nothing is copied. With none, the old file's
    registered checkout is written as the record, or ``{}`` for a link, an unreadable
    file or one that registers none. A copy that does not land changes no answer, since
    every read falls back to the old file, and the next step tries again. None only
    when neither exists.
    """
    record = _sealed_store()
    if record is not None:
        return record
    legacy = _legacy_store()
    if legacy is None:
        return None
    checkout = legacy.get("checkout")
    try:
        _write_store({"checkout": checkout} if isinstance(checkout, str) and checkout else {})
    except (OSError, ValueError):
        logger.warning("could not copy the Dev Fleet pod trust record", exc_info=True)
    return legacy


def _real(path: str) -> str:
    return os.path.realpath(path)


def _own_primary_checkout() -> str:
    own = repository._own_source_checkout()
    return repository._resolve_primary_checkout(own) if own else ""


def _checkout_registered(main_repo: str, inferred: bool) -> bool:
    if not inferred:
        return True
    real = _real(main_repo)
    recorded = (_read_store() or {}).get("checkout")
    if isinstance(recorded, str) and recorded and _real(recorded) == real:
        return True
    # Read the owner's setting again: discovery latches its first answer, so a
    # dev_fleet.repo_path written after it (the refusal's own remedy) still shows the
    # checkout as inferred until a restart.
    configured = repository._configured_main_repo()
    if configured and _real(repository._resolve_primary_checkout(configured)) == real:
        return True
    own = _own_primary_checkout()
    return bool(own) and _real(own) == real


def _refusal_sync(main_repo: str, inferred: bool, name: str) -> str | None:
    if _checkout_registered(main_repo, inferred):
        return None
    return (
        f"Can't start {name!r}: Dev Fleet found the checkout {main_repo} by discovery "
        "and it is not one you registered. Set dev_fleet.repo_path in config.json to "
        "it, then start the pod again."
    )


async def start_refusal(name: str) -> str | None:
    """Why the pod for worktree *name* must not start, or None when it may."""
    return await asyncio.get_running_loop().run_in_executor(
        blocking_executor(),
        _refusal_sync,
        repository._repo(),
        repository.MAIN_REPO_INFERRED,
        name,
    )


def mark_fresh_baseline() -> None:
    """Write an empty record when there is none yet. GATEWAY ONLY.

    Runs each time the gateway wires Dev Fleet's hooks (``gateway_routes.register_routes``)
    and from :func:`ensure_baseline`, after copying the record kept before the seam
    (:func:`_settle`). It reads no grant: a missing record is a first run, however Dev
    Fleet was turned on. A write that does not land leaves no record, which the start
    check reads as nothing registered, and the next :func:`ensure_baseline` writes it.
    A read of the record, and one small write the first time. Never raises.
    """
    try:
        with _WRITE_LOCK:
            if _settle() is None:
                _write_store({})
    except Exception:  # noqa: BLE001 - the routes hook calls it, so no error may escape
        logger.warning("could not record the Dev Fleet pod trust baseline", exc_info=True)


async def ensure_baseline() -> None:
    """:func:`mark_fresh_baseline` off the event loop. GATEWAY ONLY. Never raises.

    The startup hook and every pod verb call it, so a first write that did not land is
    tried again before a pod can start. Once the record exists this is one read of it.
    """
    try:
        await asyncio.get_running_loop().run_in_executor(blocking_executor(), mark_fresh_baseline)
    except Exception:  # noqa: BLE001 - the start check reads a missing record as nothing registered
        logger.warning("dev-fleet: pod trust baseline not written", exc_info=True)
