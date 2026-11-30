"""Which checkout a Dev Fleet pod start may boot: one the owner registered.

A pod runs its worktree's code outside the agent sandbox. So every Dev Fleet start
(the dashboard's Up and Restart, the agent ``pod_up`` and ``pod_restart`` tools)
passes :func:`start_refusal` first, which asks whether the main checkout is one the
owner registered. A checkout set by ``KIROCREW_DEVFLEET_REPO`` or
``dev_fleet.repo_path`` is registered by the owner's own setting, and the checkout
this gateway runs from is too. A checkout Dev Fleet only DISCOVERED is registered
when the gateway recorded it.

The record is one file under the sealed ``host-exec-grants/`` crew-home directory
(``apps/host_exec_grants.py``): read-only in every sandbox, including the Dev Fleet
backend's, and written only by the gateway process. App names are kebab case, so the
dotted file name never reads as an app's grant marker.

Upgrade and first enable: every gateway start with Dev Fleet off writes an empty
record (:func:`mark_fresh_baseline`), so a later first enable trusts no discovered
checkout. A host that had Dev Fleet on before the upgrade has the grant and no
record; :func:`adopt_existing` records its current checkout once, so its pods keep
starting with no new step.

The worktree's own files (source and ``.venv``) are agent-writable by design, as the
app's description says, so this module does not vouch for them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from kiro_crew.apps.builtins.dev_fleet import repository
from kiro_crew.apps.host_exec_grants import GRANTS_LEAF, host_exec_granted
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import config_dir
from kiro_crew.executors import subprocess_executor
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger("kirocrew.app.dev-fleet.pod-trust")

APP_NAME = "dev-fleet"
_STORE_NAME = f"{APP_NAME}.pod-trust.json"
#: One writer process (the gateway), several threads; each write is a check-then-write.
_WRITE_LOCK = threading.Lock()


def _store_path() -> Path:
    return config_dir() / GRANTS_LEAF / _STORE_NAME


def _read_store() -> dict[str, Any] | None:
    """The record, ``{}`` when it is unreadable, or None when there is none yet."""
    try:
        raw = _store_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_store(data: dict[str, Any]) -> None:
    path = _store_path()
    # Owner-only like the rest of the data home: this may be the first write under it.
    mkdirs_owner_only(path.parent)
    atomic_write(path, json.dumps(data, sort_keys=True, indent=1))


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
        subprocess_executor(),
        _refusal_sync,
        repository._repo(),
        repository.MAIN_REPO_INFERRED,
        name,
    )


async def pin_checked_checkout(cfg: Any, name: str, checkout: str) -> str | None:
    """Pin the checkout the start checked, so ``pod up`` boots that one.

    With no pin the CLI resolves *name* through ``git worktree list``, where another
    worktree's branch can answer to the same name. Why not, or None.

    shortcut: the pin file sits in the agent-writable pods directory and the pod's
    boot reads it again; rewriting it between this start and a later re-exec is the
    same residual as the worktree's own files.
    """
    from kiro_crew.pod import runtime as rt

    try:
        await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), rt.pin_checkout, cfg, name, Path(checkout)
        )
    except (OSError, rt.PodError) as exc:
        return f"cannot pin the checkout of {name!r}: {exc}"
    return None


#: Set when this process started with Dev Fleet off but could not write the empty
#: record, so a later adoption here must not read the missing record as an upgrade.
_BASELINE_PENDING = False


def mark_fresh_baseline() -> None:
    """At gateway start: with no owner grant yet, write an empty record.

    This is what tells a later first enable from an upgrade, durably: turning Dev
    Fleet on afterwards (from the dashboard, or ``kirocrew app enable`` while the
    gateway is stopped) finds a record and adopts no discovered checkout. A host that
    already had Dev Fleet on has the grant and no record, which is the upgrade
    :func:`adopt_existing` is for. Called from ``gateway_routes.register_routes``; a
    stat, and one small write the first time. Never raises.

    shortcut: a host upgraded and then enabled while stopped, before this version's
    gateway ever started, still reads as an upgrade; that first start is the window.
    """
    global _BASELINE_PENDING
    try:
        if _store_path().exists() or host_exec_granted(APP_NAME):
            return
        with _WRITE_LOCK:
            if _read_store() is None:
                _write_store({})
    except OSError:
        # Fail closed: until the empty record lands, an enable in this process is
        # still a first enable, and adoption writes the empty record instead.
        _BASELINE_PENDING = True
        logger.warning("could not record the Dev Fleet pod trust baseline", exc_info=True)


def _adopt_sync(main_repo: str) -> None:
    with _WRITE_LOCK:
        if _read_store() is not None:
            return
        try:
            _write_store({} if _BASELINE_PENDING else {"checkout": _real(main_repo)})
        except OSError:
            logger.warning("could not record the Dev Fleet checkout", exc_info=True)


async def adopt_existing() -> None:
    """Record today's checkout once, so an upgraded install keeps working.

    GATEWAY ONLY. Runs only while Dev Fleet holds its owner-enable grant and no record
    exists yet; a host that started this version before Dev Fleet was turned on
    already has an empty record (:func:`mark_fresh_baseline`). After the first write
    this is a single stat. Never raises.
    """
    try:
        loop = asyncio.get_running_loop()
        store_exists = await loop.run_in_executor(
            subprocess_executor(), lambda: _store_path().exists()
        )
        if store_exists or not await asyncio.to_thread(host_exec_granted, APP_NAME):
            return
        await repository.ensure_main_repo_discovered()
        await loop.run_in_executor(subprocess_executor(), _adopt_sync, repository._repo())
    except repository.RepoUnavailable:
        return  # no checkout yet; the next call tries again
    except Exception:  # noqa: BLE001 - adoption is best-effort; the start gate decides
        logger.warning("dev-fleet: pod trust adoption skipped", exc_info=True)
