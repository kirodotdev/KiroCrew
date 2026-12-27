"""Dependency resolver — install and clean up app dependencies.

Handles three types of capability dependencies (mcp, skills, agents) and system
command checks. Non-blocking — failures are recorded but don't prevent
app installation.

Capability dependencies resolve through the ``CapabilityManager`` CPP seam
(``platform/interfaces.py``): the edition owns which package manager backs them,
its invocation grammar, and its error translation — the core only calls an
operation and records the outcome.  The public edition ships no capability
manager (``available()`` is ``False``), so such entries are recorded as
unresolved instead of shelling out to any named binary.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import weakref
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from kiro_crew.apps.dependency_ledger import (
    CAPABILITY_DEP_TYPES,
    CAPABILITY_UNCLEANABLE_TYPES,
    capability_dep_id,
    capability_dep_key,
    capability_dep_type,
    get_entry,
    kept_marks,
    record_install,
    record_person_install,
    record_person_uninstall,
    record_uninstall,
)
from kiro_crew.apps.manifest import Dependencies
from kiro_crew.platform.interfaces import CapabilityResult

logger = logging.getLogger(__name__)

#: One lock per dependency, held over a manager call and the ledger access beside it, so
#: one app's install and another app's uninstall of the same dependency never overlap. A
#: lock goes with its last holder or waiter.
_DEPENDENCY_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

#: The dependencies whose lock this call chain holds, tasks it started included.
_HELD: ContextVar[frozenset[str]] = ContextVar("app_dependency_locks_held", default=frozenset())


@asynccontextmanager
async def _dependency_lock(dep_key: str) -> AsyncIterator[None]:
    """Hold *dep_key*'s lock; raises at once if this call chain already holds it.

    Nothing a manager runs asks for the same dependency again. One that did would wait
    for itself until the manager call timed out, minutes later.
    """
    key = _fold(dep_key)
    held = _HELD.get()
    if key in held:
        raise RuntimeError(f"{dep_key} is already being installed or uninstalled by this call")
    lock = _DEPENDENCY_LOCKS.setdefault(key, asyncio.Lock())
    async with lock:
        token = _HELD.set(held | {key})
        try:
            yield
        finally:
            _HELD.reset(token)


@dataclass
class DependencyResult:
    """Result of dependency resolution."""

    installed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # missing REQUIRED commands
    # Absent `optionalCommands`. Reported separately BECAUSE the distinction is
    # the whole point: an app that ships its own fallback (Papyrus provisions a
    # Tectonic compiler when no system TeX exists) must not read as broken, so
    # these never join `missing`, where a caller may treat an entry as a failure.
    missing_optional: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.installed:
            d["installed"] = self.installed
        if self.skipped:
            d["skipped"] = self.skipped
        if self.failed:
            d["failed"] = self.failed
        if self.missing:
            d["missing"] = self.missing
        if self.missing_optional:
            d["missingOptional"] = self.missing_optional
        return d


def _get_dep_id(entry: str | dict) -> str:
    """Extract the dependency ID from a string or object entry."""
    if isinstance(entry, dict):
        return str(entry.get("id", ""))
    return str(entry)


def _get_managed_by(entry: str | dict, default: str) -> str:
    """Get the effective managedBy for a dependency entry."""
    if isinstance(entry, dict):
        return str(entry.get("managedBy", default))
    return default


_CAPABILITY_UNAVAILABLE = "no capability manager available in this edition"

#: Dependency types the ``CapabilityManager`` seam can install/uninstall.
#: ``agents`` is declarable (it is in ``CAPABILITY_DEP_TYPES``) but this module
#: does not call ``CapabilityManager.install_agent``, so it is never
#: gateway-installed and is recorded as unresolved rather than silently dropped. Derived from the canonical tuple so adding a type
#: there cannot silently skip this list.
_INSTALLABLE_TYPES = tuple(
    t for t in CAPABILITY_DEP_TYPES if t not in CAPABILITY_UNCLEANABLE_TYPES
)


def _capability_manager() -> Any:
    """The edition's capability manager, or ``None`` when unavailable.

    Read through ``current_context()`` so the ``BoundedCapabilityManager``
    timeout wrapper applied at context composition is inherited (a slow
    companion op must not stall an app install).
    """
    try:
        # circular import: platform.defaults imports kiro_crew.apps.registry, so
        # apps -> platform at module scope closes the cycle. Deferred to call time,
        # the same pattern every other core seam reader uses
        # (agent_discovery_parts/agent_roster.py, mcp_discovery_server_info.py,
        # dashboard/handlers/_shared_access.py).
        from kiro_crew.platform.context import current_context

        mgr = current_context().capability_manager
    except Exception:
        logger.warning("capability_manager lookup failed; treating as unavailable", exc_info=True)
        return None
    try:
        if not mgr.available():
            return None
    except Exception:
        logger.warning("capability_manager.available() raised; treating as unavailable")
        return None
    return mgr


def _fold(value: Any) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


async def _listed_ids(mgr: Any, dep_type: str) -> frozenset[str] | None:
    """Every id the manager's installed rows answer to, or ``None`` when unknown."""
    try:
        rows = await (mgr.list_mcp() if dep_type == "mcp" else mgr.list_skills())
        if not isinstance(rows, list):
            raise TypeError(f"expected a list, got {type(rows).__name__}")
        named = [
            {_fold(row.get(k)) for k in ("server_id", "key", "name", "package")} - {""}
            for row in rows
        ]
    except Exception as exc:
        logger.warning("Cannot list installed %s: %s", dep_type, exc)
        return None
    return frozenset().union(*named) if all(named) else None


async def _capability_install(mgr: Any, dep_type: str, dep_id: str) -> tuple[bool, str]:
    """Install one dependency through the seam. Returns (ok, message)."""
    if dep_type == "mcp":
        res = await mgr.install_mcp(dep_id)
    elif dep_type == "skills":
        res = await mgr.install_skill(dep_id)
    else:  # pragma: no cover - guarded by _INSTALLABLE_TYPES
        return (False, f"no install operation for dependency type {dep_type!r}")
    return (bool(res.ok), str(res.message or ""))


async def _capability_uninstall(mgr: Any, dep_type: str, dep_id: str) -> tuple[bool, str]:
    """Uninstall one dependency through the seam. Returns (ok, message)."""
    if dep_type == "mcp":
        res = await mgr.uninstall_mcp(dep_id)
    elif dep_type == "skills":
        res = await mgr.uninstall_skill(dep_id)
    else:  # pragma: no cover - guarded by _INSTALLABLE_TYPES
        return (False, f"no uninstall operation for dependency type {dep_type!r}")
    return (bool(res.ok), str(res.message or ""))


async def install_for_person(mgr: Any, dep_type: str, dep_id: str) -> Any:
    """Install what the person asked for in the dashboard; it is theirs even if an app's
    install recorded it before. Returns the manager's result, or a failed one that asks
    them to try again when it is installed but could not be recorded as theirs.
    """
    dep_key = capability_dep_key(dep_type, dep_id)
    async with _dependency_lock(dep_key):
        res = await (mgr.install_mcp if dep_type == "mcp" else mgr.install_skill)(dep_id)
        if res.ok:
            try:
                await asyncio.to_thread(
                    record_person_install, dep_key, capability_dep_type(dep_type)
                )
            except Exception as exc:
                logger.warning("%r not recorded as the person's: %r", dep_key, exc)
                res = CapabilityResult(
                    ok=False,
                    message=f"{dep_id} is installed, but Kiro Crew could not record it as "
                    "yours, so uninstalling an app that uses it may remove it. Try again.",
                )
    return res


async def uninstall_for_person(mgr: Any, dep_type: str, dep_id: str) -> Any:
    """Uninstall what the person removes in the dashboard, and drop their mark on it.
    Returns the manager's result.
    """
    dep_key = capability_dep_key(dep_type, dep_id)
    async with _dependency_lock(dep_key):
        res = await (mgr.uninstall_mcp if dep_type == "mcp" else mgr.uninstall_skill)(dep_id)
        if res.ok:
            try:
                await asyncio.to_thread(record_person_uninstall, dep_key)
            except Exception as exc:
                logger.warning("%r removed, but its ledger row stays: %r", dep_key, exc)
    return res


async def resolve_dependencies(
    app_name: str,
    deps: Dependencies,
) -> DependencyResult:
    """Resolve and install app dependencies. Non-blocking — failures don't prevent install.

    For ``managedBy="gateway"`` entries: installs via the ``CapabilityManager`` seam,
    and records whether the dependency was listed just before its install (one whose
    listing failed, or that is not listed after it either, counts as listed, so
    uninstall leaves it).
    For ``managedBy="app"`` entries: only checks existence (no install).
    For ``commands``: checks ``shutil.which()`` and reports missing.
    For ``optionalCommands``: same probe, reported in ``missing_optional`` so an
    app with its own fallback for the tool does not read as broken.

    When the edition provides no capability manager, gateway-managed capability
    entries are recorded as ``failed`` (unresolved) — the app still installs, and
    the caller surfaces the unmet dependency to the user.
    """
    result = DependencyResult()
    default_managed = deps.managedBy

    mgr: Any = None
    mgr_probed = False

    for dep_type in CAPABILITY_DEP_TYPES:
        # CAPABILITY_DEP_TYPES names the CapabilityDependencies fields 1:1; a new
        # type added there without a matching field would silently resolve to no
        # entries, so default defensively rather than raising mid-install.
        entries = getattr(deps.capabilities, dep_type, [])
        for entry in entries:
            dep_id = _get_dep_id(entry)
            if not dep_id:
                continue
            managed_by = _get_managed_by(entry, default_managed)
            dep_key = capability_dep_key(dep_type, dep_id)

            if managed_by == "app":
                # App manages this dep — just note it
                result.skipped.append(dep_key)
                continue

            if dep_type not in _INSTALLABLE_TYPES:
                result.failed.append(dep_key)
                logger.warning(
                    "Dependency %s for app %s has no capability install operation — "
                    "declare it as managedBy=app or install it out of band",
                    dep_key, app_name,
                )
                continue

            # Probe the seam once, lazily — only when there is work for it.
            if not mgr_probed:
                mgr = _capability_manager()
                mgr_probed = True
            if mgr is None:
                result.failed.append(dep_key)
                logger.info(
                    "Cannot resolve dependency %s for app %s: %s",
                    dep_key, app_name, _CAPABILITY_UNAVAILABLE,
                )
                continue

            # Gateway manages — install through the edition's capability manager
            try:
                async with _dependency_lock(dep_key):
                    marks = await asyncio.to_thread(kept_marks)
                    listed = await _listed_ids(mgr, dep_type)
                    preexisting = listed is None or _fold(dep_id) in listed
                    if not preexisting:
                        # Raises when the ledger cannot be read: installed unrecorded, the
                        # dependency would pass for the person's own next time.
                        await asyncio.to_thread(get_entry, dep_key, strict=True)
                    ok, message = await _capability_install(mgr, dep_type, dep_id)
                    if ok and not preexisting:
                        # Not listed even now: the first listing could not have shown it.
                        listed = await _listed_ids(mgr, dep_type)
                        preexisting = listed is None or _fold(dep_id) not in listed
                    # The ledger write takes a blocking file lock: keep it off the loop.
                    recorded = ok and await asyncio.to_thread(
                        record_install,
                        dep_key,
                        app_name,
                        capability_dep_type(dep_type),
                        preexisting=preexisting,
                        kept_before=marks.get(dep_key),
                    )
            except Exception as exc:
                result.failed.append(dep_key)
                logger.warning("Exception installing %s: %r", dep_key, exc)
                continue
            if recorded:
                result.installed.append(dep_key)
                logger.info("Installed dependency %s for app %s", dep_key, app_name)
            else:
                result.failed.append(dep_key)
                if not ok:
                    logger.warning(
                        "Failed to install dependency %s for app %s: %s",
                        dep_key, app_name, message[:200],
                    )

    # Check system commands — OFF the loop, in ONE hop for every probe.
    #
    # `shutil.which` walks every PATH entry and stats candidates in each, so its
    # cost is decided by the host's PATH: an entry on a wedged NFS/SMB mount blocks
    # in the kernel for the mount's timeout, and this function is reached from the
    # `/api/apps/...` enable/install handlers on the gateway's single loop. One
    # stalled probe would freeze every chat session, cron tick and the liveness
    # heartbeat. Optional commands make that strictly more likely, since they exist
    # precisely for tools a host may not have (so the scan runs to exhaustion).
    def _probe_commands() -> tuple[list[str], list[str], list[str]]:
        """BLOCKING — PATH scan per command. Returns (found, missing, missing_optional)."""
        found: list[str] = []
        missing: list[str] = []
        missing_optional: list[str] = []
        for name in deps.commands:
            (found if shutil.which(name) else missing).append(name)
        for name in deps.optionalCommands:
            (found if shutil.which(name) else missing_optional).append(name)
        return found, missing, missing_optional

    found, missing, missing_optional = await asyncio.to_thread(_probe_commands)
    result.skipped.extend(f"command:{name}" for name in found)
    result.missing.extend(missing)
    # Recorded separately from `missing` so "not installed" stays distinguishable
    # from "required and absent" — an app with its own fallback is not broken.
    result.missing_optional.extend(missing_optional)
    for name in missing:
        logger.info("Missing command %r for app %s", name, app_name)
    for name in missing_optional:
        logger.debug("Optional command %r not found for app %s", name, app_name)

    return result


async def clean_dependencies(
    app_name: str,
    removable_deps: list[dict[str, Any]],
) -> list[str]:
    """Uninstall removable dependencies and update the ledger.

    Args:
        app_name: The app being uninstalled.
        removable_deps: List of dep dicts from ``classify_for_uninstall()``
                        with ``id`` and ``type`` keys.

    Returns:
        List of successfully uninstalled dependency keys.
    """
    cleaned: list[str] = []
    mgr: Any = None
    mgr_probed = False

    for dep in removable_deps:
        dep_id = dep.get("id", "")
        dep_type = dep.get("type", "")
        if not dep_id:
            continue

        # dep_type is like "capability.mcp" (or a legacy-prefixed equivalent) → "mcp"
        base_type = dep_type.split(".")[-1] if "." in dep_type else ""
        if base_type not in _INSTALLABLE_TYPES:
            logger.warning(
                "Unknown dependency type %r for %s — skipping uninstall", dep_type, dep_id
            )
            continue

        if not mgr_probed:
            mgr = _capability_manager()
            mgr_probed = True
        if mgr is None:
            logger.info("Cannot uninstall %s: %s", dep_id, _CAPABILITY_UNAVAILABLE)
            continue

        try:
            async with _dependency_lock(dep_id):
                # Another app may have installed it since the ledger let go of it: earlier
                # uninstalls in this loop can take minutes. A row with no owner, or a kept
                # one in any case of the id, means the person has it since. An unreadable
                # ledger raises, so the dependency stays.
                current = await asyncio.to_thread(get_entry, dep_id, strict=True)
                kept = await asyncio.to_thread(kept_marks, strict=True)
                if (current and current.installedBy != [app_name]) or _fold(dep_id) in map(
                    _fold, kept
                ):
                    logger.info("Keeping %s: another app or the person has it now", dep_id)
                    continue
                ok, message = await _capability_uninstall(
                    mgr, base_type, capability_dep_id(dep_id)
                )
                if ok:
                    await asyncio.to_thread(record_uninstall, dep_id, app_name)
        except Exception as exc:
            logger.warning("Exception uninstalling %s: %r", dep_id, exc)
            continue
        if not ok:
            logger.warning("Failed to uninstall %s: %s", dep_id, message[:200])
            continue

        cleaned.append(dep_id)
        logger.info("Cleaned dependency %s for app %s", dep_id, app_name)

    return cleaned
