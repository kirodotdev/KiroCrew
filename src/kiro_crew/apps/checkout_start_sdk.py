"""``ctx.checkout_start_reservation``: an in-process start held against removal leases.

A removal of a checkout takes a removal lease on the gateway's lease route
(``/api/gateway/live-target/removal-lease``, seam level 34) and holds it across ``git
worktree remove``. A start that runs from that checkout in the gateway itself, such as an
in-process route bringing up a preview instance from a worktree, has to see those leases
and be seen by them: it must not start while a removal holds the checkout, and no removal
may begin while it runs. The registry is gateway memory
(:mod:`kiro_crew.gateway_cutover.leases`), so only code in the gateway's process can hold
it, and this is the public spelling of that hold. The hold lives here rather than in the
``gateway_cutover`` package, whose every module Dev Fleet's wheel copy mirrors as an owner
of its ``live`` facade; it reads the registries through ``leases`` at call time and keeps
no state of its own.

It is reached by the grant that already reaches the lease route: the app's approved exact
``permissions.api`` entry ``=/api/gateway/live-target/removal-lease``, with its owner's
enable recorded (``core_route_grants.app_holds_exact_entry``), read fresh on every call.
A reservation, like a lease, only delays the other side, so it adds no reach that entry
does not already give. Without the grant, or when the grant cannot be read, it yields
``False`` and records nothing. Every call writes one Security Event Log row as operation
``<app>.checkout_start_reservation``: ``denied`` without the grant, ``refused`` while a
removal lease names the checkout, ``granted`` otherwise. Seam level 57.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import AsyncIterator, Iterator

logger = logging.getLogger(__name__)

#: The route whose exact entry grants the reservation: the lease it is the other side of.
LEASE_ROUTE = "/api/gateway/live-target/removal-lease"

#: The most characters a reserved path may hold, as the lease route bounds its own.
MAX_PATH_CHARS = 4096

#: The ``error`` of the denial for an app without the grant.
NOT_GRANTED = f"the approved permissions.api entry '={LEASE_ROUTE}' is required"


def _audit(operation: str, outcome: str, path: str, error: str = "") -> None:
    """One row; best effort, so the answer stands without it."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="app_sdk",
            operation=operation,
            outcome=outcome,
            source="app_sdk",
            resources=path,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the answer must survive audit unavailability
        logger.debug("checkout start reservation audit failed", exc_info=True)


@contextlib.contextmanager
def held_checkout_start(path: str) -> Iterator[bool]:
    """Gateway-local: hold the checkout at *path* against removal leases while a start runs.

    Yields whether the start may go ahead: ``False`` while a removal lease names *path*,
    live or inside its grace barrier, and nothing is recorded; otherwise the start is
    recorded in ``leases._POD_STARTS`` until the block exits, however it exits, and
    ``cutover.acquire_removal_lease`` refuses a lease on that checkout meanwhile. The
    check and the record are adjacent with no await between them, so on the loop that
    serves the lease routes no lease can be taken in between.
    """
    from kiro_crew.gateway_cutover import leases

    if leases._lease_names(path):
        yield False
        return
    key = leases._worktree_key(path)
    starts = leases._POD_STARTS
    starts[key] = starts.get(key, 0) + 1
    try:
        yield True
    finally:
        remaining = starts.get(key, 0) - 1
        if remaining > 0:
            starts[key] = remaining
        else:
            starts.pop(key, None)


def _checked_path(path: object) -> str:
    if not isinstance(path, str):
        raise TypeError("checkout_start_reservation takes a checkout path (str)")
    if not path or "\x00" in path or len(path) > MAX_PATH_CHARS:
        raise ValueError(
            f"the checkout path must be a non-empty string without NUL bytes, "
            f"at most {MAX_PATH_CHARS} characters"
        )
    return path


@contextlib.asynccontextmanager
async def checkout_start_reservation(app_name: str, path: str) -> AsyncIterator[bool]:
    """Hold *path* against removal leases for the block, for *app_name*; yields whether to start.

    Reached only through ``AppContext.checkout_start_reservation``, which passes its own
    name. The grant is read off the event loop first; then the lease check and the
    record are one synchronous step (:func:`held_checkout_start`), so the
    race protection is the registry's own.
    """
    path = _checked_path(path)
    operation = f"{app_name}.checkout_start_reservation"
    from kiro_crew.apps.core_route_grants import app_holds_exact_entry

    try:
        held = await asyncio.to_thread(app_holds_exact_entry, app_name, LEASE_ROUTE)
    except Exception:  # noqa: BLE001 - a grant that cannot be read holds nothing
        logger.warning("could not read %s's exact entry for %s", app_name, LEASE_ROUTE)
        held = False
    if not held:
        _audit(operation, "denied", path, NOT_GRANTED)
        yield False
        return
    with held_checkout_start(path) as reserved:
        _audit(operation, "granted" if reserved else "refused", path)
        yield reserved
