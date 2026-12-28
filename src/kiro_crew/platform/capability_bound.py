"""Seam-boundary LIVENESS bound for the ``CapabilityManager`` extension point.

The :class:`CapabilityManager` Protocol requires that every operation be
internally time-bounded so a slow companion op cannot stall MCP handlers. As
defense-in-depth the core ALSO wraps every mutation op with ``asyncio.wait_for``
here, and — critically — applies that wrapper at **context composition time**
(``PlatformContext.__post_init__``), NOT at a leaf dashboard accessor. That way
EVERY reader of ``current_context().capability_manager`` inherits the bound: the
dashboard handlers, and any future non-dashboard consumer (subagent, conductor,
MCP-tool code, an apps backend) that follows the documented CPP pattern of
reading the context directly. Enforcing it at the seam — where the contract is
declared — closes the gap where a new call site could obtain an unbounded
manager and reintroduce the exact hang class this exists to prevent.

The constants live here (not in a dashboard module) because the bound is now a
platform-layer contract; ``mcp.py`` imports ``CAPABILITY_UNINSTALL_TIMEOUT`` to
size its pre-lock uninstall phase budget from the same source of truth.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Dict, List

from kiro_crew import edition
from kiro_crew import extension_governance as _gov
from kiro_crew.mcp_utils import registry_accepts_query

if TYPE_CHECKING:
    from kiro_crew.platform.interfaces import CapabilityManager, CapabilityResult

logger = logging.getLogger(__name__)

#: Max seconds the core waits on a CapabilityManager UNINSTALL op. Tight,
#: because uninstall is quick and (in the apply path) the core wants a bounded
#: worst case.
CAPABILITY_UNINSTALL_TIMEOUT = 60

#: Max seconds the core waits on a CapabilityManager INSTALL op. Generous — a
#: legitimate install shells out to a package manager (npm/pip cold download
#: routinely exceeds 60s), and cancelling it mid-flight could leave partially
#: applied companion registry/filesystem state. Install call sites do NOT hold
#: the process-wide MCP lock, so a longer bound costs no lock availability.
CAPABILITY_INSTALL_TIMEOUT = 600

#: Max seconds the core waits on a CapabilityManager READ op
#: (``list_mcp``/``list_skills``/``list_agents``/``registry``). Reads are quick
#: (list a registry / parse installed entries), so a generous 30s still catches
#: a wedged companion. Bounding reads too keeps the LIVENESS guarantee symmetric:
#: the dashboard POLLS these list endpoints, so an unbounded stalled read would
#: accumulate pending gateway tasks on every poll — the exact wedge class the
#: seam bound exists to prevent — even though reads mutate nothing.
CAPABILITY_READ_TIMEOUT = 30


async def _off_loop(fn: Any, *args: Any) -> "str | None":
    """Run a governance check on the governance executor, off the event loop.

    A check reads the profile store, which stats the profiles directory.
    """
    from kiro_crew.executors import governance_executor

    return await asyncio.get_running_loop().run_in_executor(governance_executor(), fn, *args)


def _refused(reason: str) -> "CapabilityResult":
    """The result an op returns when governance refuses it (``extension_governance``).

    Checked here, at the seam every reader of ``current_context().capability_manager``
    goes through, so no call site can reach the companion's installer around it. In
    an LTS build the ``capabilities.extension_install`` baseline is off, so
    the extension signature and version rules that only apply to an install are off
    with it (RFC LTS edition, Red "Signed extensions only" and "Extension
    versions").
    """
    from kiro_crew.external_text import redact_external_text  # circular: imports platform.context
    from kiro_crew.platform.context import PlatformCompositionError
    from kiro_crew.platform.interfaces import CapabilityResult

    # The reason can carry the package id the caller sent and the names the
    # edition listed, so it is redacted like other external text. With no
    # redactor to ask, the reason is left out rather than shown unredacted.
    message = "Blocked by governance policy"
    try:
        message = redact_external_text(f"{message}: {reason}")
    except PlatformCompositionError:
        pass
    return CapabilityResult(ok=False, message=message)


class BoundedCapabilityManager:
    """Wraps a ``CapabilityManager`` so every async MUTATION op is time-bounded
    with ``asyncio.wait_for``.

    Enforces the Protocol's LIVENESS contract ONCE at the seam boundary — the
    context is composed with this wrapper in ``PlatformContext.__post_init__``,
    so ``mcp.py`` uninstall, the ``agents.py`` capability handlers, and every
    future reader of ``current_context().capability_manager`` inherit the bound
    without having to remember it. Bounds are differentiated: uninstall ops are
    tight (:data:`CAPABILITY_UNINSTALL_TIMEOUT`), install ops are generous
    (:data:`CAPABILITY_INSTALL_TIMEOUT`) so a slow-but-legitimate package-manager
    download is not cancelled mid-mutation; the async READ ops
    (``list_*``/``registry``) are bounded by the tight
    :data:`CAPABILITY_READ_TIMEOUT`. Bounding reads too keeps the guarantee
    symmetric — the dashboard polls the list endpoints, so a stalled unbounded
    read would accumulate pending gateway tasks, the same wedge class the bound
    exists to prevent. Only the sync ``available()`` probe (no subprocess or
    network call) and the optional, I/O-free ``unavailable_reason()`` and
    ``registry_name()`` beside it pass straight through.

    An explicit proxy (not a ``__getattr__`` delegator) so a Protocol method
    added later surfaces as a loud ``AttributeError`` here rather than silently
    slipping past the bound — a maintenance trap is preferable to a silent hole
    in the liveness guarantee.
    """

    def __init__(self, inner: "CapabilityManager") -> None:
        self._inner = inner

    def available(self) -> bool:
        return self._inner.available()

    def unavailable_reason(self) -> str:
        """The inner manager's OPTIONAL reason for ``available() → False``, or ``""``.

        Synchronous and I/O-free, so it passes straight through; a manager
        without the op says nothing.
        """
        read = getattr(self._inner, "unavailable_reason", None)
        reason = read() if callable(read) else ""
        return reason if isinstance(reason, str) else ""

    def registry_name(self) -> str:
        """The inner manager's OPTIONAL name for its registry, or ``""``. I/O-free."""
        read = getattr(self._inner, "registry_name", None)
        name = read() if callable(read) else ""
        return name if isinstance(name, str) else ""

    async def list_mcp(self) -> List[Dict[str, Any]]:
        return await asyncio.wait_for(self._inner.list_mcp(), timeout=CAPABILITY_READ_TIMEOUT)

    async def list_skills(self) -> List[Dict[str, Any]]:
        return await asyncio.wait_for(self._inner.list_skills(), timeout=CAPABILITY_READ_TIMEOUT)

    async def list_agents(self) -> List[Dict[str, Any]]:
        return await asyncio.wait_for(self._inner.list_agents(), timeout=CAPABILITY_READ_TIMEOUT)

    async def registry(self, query: "str | None" = None) -> List[Dict[str, Any]]:
        """Forward the optional search hint, but only to an inner op that takes it.

        The wrapper must advertise ``query`` in its OWN signature: every caller
        reaches the manager through this bind, so a wrapper that dropped the
        parameter would make the hint undetectable and every edition registry
        unsearchable past the caller's row guard. Forwarding is feature-detected
        so an edition still on the zero-arg signature is called the old way
        instead of raising ``TypeError`` — the hint is dropped, which the caller's
        own filter already tolerates.
        """
        inner = self._inner.registry
        call = inner(query=query) if query and registry_accepts_query(inner) else inner()
        return await asyncio.wait_for(call, timeout=CAPABILITY_READ_TIMEOUT)

    async def install_mcp(self, server_id: str) -> "CapabilityResult":
        denied = await _off_loop(_gov.extension_install_denied, "mcp", server_id)
        if denied:
            return _refused(denied)
        return await asyncio.wait_for(
            self._inner.install_mcp(server_id), timeout=CAPABILITY_INSTALL_TIMEOUT
        )

    async def uninstall_mcp(self, server_id: str) -> "CapabilityResult":
        denied = await _off_loop(_gov.extensions_off, "uninstall_mcp")
        if denied:
            return _refused(denied)
        return await asyncio.wait_for(
            self._inner.uninstall_mcp(server_id), timeout=CAPABILITY_UNINSTALL_TIMEOUT
        )

    async def install_skill(self, package: str) -> "CapabilityResult":
        if edition.is_lts():
            denied = await self._lts_skill_package_denied(package)
        else:
            denied = await _off_loop(_gov.extension_install_denied, "skill", package)
        if denied:
            return _refused(denied)
        return await asyncio.wait_for(
            self._inner.install_skill(package), timeout=CAPABILITY_INSTALL_TIMEOUT
        )

    async def _lts_skill_package_denied(self, package: str) -> "str | None":
        """LTS: refuse *package* unless every skill it holds is allowed (RFC D13).

        Off denies before the package is listed, so a pinned-off host makes no call.
        The skill names come from the edition's optional ``skill_names(package)``
        op, asked before anything is installed. A manager without it, or a listing
        that fails, times out or names nothing, refuses (fail-closed).
        """
        denied = await _off_loop(_gov.extensions_off, "install_skill")
        if denied:
            return denied
        names = None
        lister = getattr(self._inner, "skill_names", None)
        if lister is not None:
            try:
                listed = await asyncio.wait_for(lister(package), timeout=CAPABILITY_READ_TIMEOUT)
                names = list(listed) if isinstance(listed, (list, tuple)) else None
            except Exception as exc:  # noqa: BLE001 - an unlisted package is refused
                logger.warning("Could not list the skills in a package (%s)", type(exc).__name__)
                names = None
        return await _off_loop(_gov.skill_package_denied, package, names)

    async def uninstall_skill(self, package: str) -> "CapabilityResult":
        denied = await _off_loop(_gov.extensions_off, "uninstall_skill")
        if denied:
            return _refused(denied)
        return await asyncio.wait_for(
            self._inner.uninstall_skill(package), timeout=CAPABILITY_UNINSTALL_TIMEOUT
        )

    async def install_agent(self, package: str) -> "CapabilityResult":
        denied = await _off_loop(_gov.extension_install_denied, "agent", package)
        if denied:
            return _refused(denied)
        return await asyncio.wait_for(
            self._inner.install_agent(package), timeout=CAPABILITY_INSTALL_TIMEOUT
        )

    async def uninstall_agent(self, package: str) -> "CapabilityResult":
        denied = await _off_loop(_gov.extensions_off, "uninstall_agent")
        if denied:
            return _refused(denied)
        return await asyncio.wait_for(
            self._inner.uninstall_agent(package), timeout=CAPABILITY_UNINSTALL_TIMEOUT
        )

    async def list_plugins(self) -> List[Dict[str, Any]]:
        return await asyncio.wait_for(self._inner.list_plugins(), timeout=CAPABILITY_READ_TIMEOUT)

    async def plugins_out_of_sync(self) -> List[str]:
        return await asyncio.wait_for(
            self._inner.plugins_out_of_sync(), timeout=CAPABILITY_READ_TIMEOUT
        )

    async def sync_plugins(self) -> "CapabilityResult":
        # An INSTALL bound: reconciling drift can shell a package manager once
        # per drifted package, so it inherits the generous install budget rather
        # than the tight uninstall one.
        # Each package the sync would install is asked as ``plugin:<package>``.
        # Off denies before the drift read, so a pinned-off host makes no call.
        denied = await _off_loop(_gov.extensions_off, "sync_plugins")
        if not denied:
            for package in await self.plugins_out_of_sync():
                denied = await _off_loop(_gov.extension_install_denied, "plugin", str(package))
                if denied:
                    break
        if denied:
            return _refused(denied)
        return await asyncio.wait_for(
            self._inner.sync_plugins(), timeout=CAPABILITY_INSTALL_TIMEOUT
        )


def bind_capability_manager(inner: "CapabilityManager") -> "CapabilityManager":
    """Return *inner* wrapped in :class:`BoundedCapabilityManager` (idempotent).

    Called from ``PlatformContext.__post_init__`` on every composition, including
    the companion's ``dataclasses.replace`` path. Idempotent so a ``replace``
    that copies an already-bounded manager forward is not double-wrapped.
    """
    if isinstance(inner, BoundedCapabilityManager):
        return inner
    return BoundedCapabilityManager(inner)
