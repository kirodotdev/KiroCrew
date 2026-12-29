"""Put back an adoption the config lost, by adopting the app again.

A save from a stale copy of ``config.json`` can drop an adoption's marker and grant
together, which leaves the adopted app unable to run. The ledger still reads
``adopted``, and only a lost config has no marker at all: revoke and uninstall keep it.

Nothing the ledger or the record says is trusted for what runs. The pinned tree is
fetched and verified as on first adoption, swapped in, and only then granted, so a
forged ledger or record reaches the pinned former built-in, with its ``data/`` as on any
update. A crash between the swap and the grant leaves no grant, and the next start tries
again. The swap moves the old app files aside instead of deleting them.

The tree of a running app is never swapped. Only an app that could not run when the boot
apply pass ended is healed, and only if nothing of it may have run since (``boot_latch``)
and no backend of an earlier gateway is still on record. An app the blanket third-party
setting runs works as it is, and each start looks again. A revoke made
before the config was lost cannot be seen, and is undone (owner's decision).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path

from kiro_crew.apps import boot_latch
from kiro_crew.apps.builtin_adoption_fetch import AdoptionRefused, adoption_dir, stage_pin
from kiro_crew.apps.builtin_adoption_pins import AdoptionPin
from kiro_crew.apps.builtin_adoption_state import (
    MARKER_KEY,
    AdoptionLedger,
    TrustConflict,
    _base_agent_raw,
    finalize_marker,
    read_adoption_markers,
    read_ledger,
    write_grant_and_marker,
    write_ledger,
)

logger = logging.getLogger("kiro_crew.apps.builtin_adoption")

BACKUP_DIRNAME = "backup"


def heal_candidate(pin: AdoptionPin) -> bool:
    """Whether *pin*'s app was adopted and lost its marker and its grant. Blocking."""
    from kiro_crew.apps.builtin_adoption import record_is_adopted_from
    from kiro_crew.apps.builtin_adoption_checks import needs_newer_sdk
    from kiro_crew.apps.execution import trusted_app_repository
    from kiro_crew.apps.manager import _read_installed
    from kiro_crew.apps.registry_pipeline.catalog import _version_newer
    from kiro_crew.config import loosening_provenance

    ledger = read_ledger(pin.name)
    if ledger is None or ledger.state != "adopted" or needs_newer_sdk(pin):
        return False
    record = _read_installed(pin.name)
    if record is None or not record_is_adopted_from(record, pin.repository):
        return False
    if _version_newer(record.version, pin.version):
        return False  # never a downgrade
    if record.sourceCommit != pin.commit and not _version_newer(pin.version, record.version):
        return False  # other code under the same version may be the newer one
    if _marked(pin.name):
        return False  # a revoke or an uninstall keeps the marker
    if loosening_provenance.leaf_pending(loosening_provenance.LEAF_CONFIG):
        return False  # the grant could not be written
    # The grant, not whether the app may run: a blanket execution setting lets it run
    # without the pin-bound grant its host features ask for.
    return not trusted_app_repository(pin.name)


def _marked(name: str) -> bool:
    """Whether the config holds any marker entry for *name*, a malformed one included."""
    raw = _base_agent_raw().get(MARKER_KEY)
    return (isinstance(raw, dict) and name in raw) or name in read_adoption_markers()


def _recorded_elsewhere(pin: AdoptionPin) -> bool:
    """Whether the config names another repository for *pin*'s app, granted or not.

    :func:`plan_grant` ignores a repository left without its name grant, and the grant
    writer refuses it, which after the swap would repeat the swap on every start.
    """
    from kiro_crew.apps.execution import _trust_settings
    from kiro_crew.apps.registry_pipeline.git_targets import _same_git_target

    repositories = _trust_settings()["repositories"]
    current = repositories.get(pin.name) if isinstance(repositories, dict) else None
    return bool(current) and not _same_git_target(str(current), pin.repository)


def _left_running(name: str) -> str:
    """Why a backend of an earlier gateway may still run *name*, else "". Blocking."""
    from kiro_crew.apps.backend_runtime.pidfile import _read_pidfile_for_update

    rows = _read_pidfile_for_update()
    if rows is None:
        return "the app backend pidfile cannot be read"
    return "a backend of it is still on record" if name in rows else ""


def _backup_path(name: str) -> Path:
    """Where the swap moves *name*'s old app files. ``data/`` and ``.app_secret`` stay."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return adoption_dir() / BACKUP_DIRNAME / f"{name}-{stamp}"


async def _recover_killed_heal(name: str) -> None:
    """Put back the old app when a hard kill in the middle of a heal left no record."""
    from kiro_crew.apps.builtin_adoption_apply import audit
    from kiro_crew.apps.manager import (
        _read_installed,
        app_lifecycle_lock,
        recover_interrupted_adoption,
    )

    ledger = await asyncio.to_thread(read_ledger, name)
    if ledger is None or ledger.state != "adopted":
        return
    async with app_lifecycle_lock(name):
        if await asyncio.to_thread(_read_installed, name) is None:
            if await asyncio.to_thread(recover_interrupted_adoption, name):
                audit(name, ledger.commit, "recovered")


async def heal_lost_adoption(pin: AdoptionPin) -> str:
    """Adopt *pin*'s app again when :func:`heal_candidate`: ``healed`` or why not.

    A failure leaves the app as it is, for the next start.
    """
    from kiro_crew.apps.builtin_adoption_apply import (
        _git_available,
        _prepare_tree,
        _recheck_refusal,
        _tree_checks,
        _trust_write_code,
        audit,
        no_copy_baseline,
        plan_grant,
    )
    from kiro_crew.apps.manager import app_lifecycle_lock, readopt_record

    name = pin.name
    await _recover_killed_heal(name)
    if name not in (boot_latch.held() or ()):
        return "skipped"  # it could run at boot, or this process took no snapshot
    if not await asyncio.to_thread(heal_candidate, pin):
        return "skipped"

    def _failed(code: str) -> str:
        audit(name, pin.commit, "heal_failed", code=code)
        logger.warning("Could not restore the adoption of %s: %s", name, code)
        return "heal_failed"

    fetched = await stage_pin(
        pin,
        git_available=await asyncio.to_thread(_git_available),
        verify=lambda tree: _tree_checks(pin, tree),
    )
    if fetched.staged is None or not fetched.ok:
        return _failed(fetched.code or "network_unreachable")
    async with app_lifecycle_lock(name):
        if not await asyncio.to_thread(heal_candidate, pin):
            return "skipped"
        try:
            tmp, tree, manifest = await asyncio.to_thread(_prepare_tree, pin, fetched.staged)
        except (AdoptionRefused, OSError) as exc:
            return _failed(getattr(exc, "code", "stage_io_failed"))
        try:
            with boot_latch.claim(name) as mine:
                if not mine:  # something of it may have run since the boot
                    return "skipped"
                left = await asyncio.to_thread(_left_running, name)
                if left:
                    logger.warning("The adoption of %s waits for a restart: %s", name, left)
                    return "skipped"
                # Policy, permissions, a conflicting grant: every refusal APPLY has.
                refusal = await asyncio.to_thread(_recheck_refusal, pin, tree, manifest)
                if refusal is not None:
                    return _failed(refusal)
                # Before the swap: a refused grant would otherwise repeat it on every start.
                plan = await asyncio.to_thread(plan_grant, name, pin)
                if await asyncio.to_thread(_recorded_elsewhere, pin):
                    return _failed("trust_conflict")
                if isinstance(plan, str):
                    return _failed(plan)
                baseline = await asyncio.to_thread(no_copy_baseline, pin)
                backup = _backup_path(name)
                kept: list[str] = []
                swap = asyncio.ensure_future(
                    asyncio.to_thread(
                        readopt_record,
                        name,
                        tree,
                        repository=pin.repository,
                        commit=pin.commit,
                        baseline=baseline,
                        keep_old=backup,
                        kept=kept,
                    )
                )
                try:
                    result = await asyncio.shield(swap)
                finally:
                    # A cancel does not stop the thread: keep the claim until it ends.
                    while not swap.done():
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.wait([swap])
                if kept:
                    logger.info("The old files of %s are in %s", name, kept[0])
                if not result.ok:  # no grant for a tree that is not known to be the pin's
                    return _failed(result.error_code or "update_failed")
                try:
                    await write_grant_and_marker(name, pin, plan=plan, unmarked=True)
                except TrustConflict:  # the config changed since the check above
                    return _failed("trust_conflict")
                except Exception as exc:  # noqa: BLE001 - classified below
                    # A raise here would make the staging loop swap again every few minutes.
                    code = _trust_write_code(exc)
                    if code is None:
                        raise
                    return _failed(code)
                await finalize_marker(name, pin)
                await asyncio.to_thread(
                    write_ledger, AdoptionLedger(name=name, commit=pin.commit, state="adopted")
                )
        finally:
            await asyncio.to_thread(shutil.rmtree, tmp, True)
    audit(name, pin.commit, "healed", path=kept[0] if kept else "")
    return "healed"
