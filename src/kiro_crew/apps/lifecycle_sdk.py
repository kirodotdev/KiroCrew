"""Lifecycle SDK — an app's own enabled state, and admission under its own lifecycle lock.

An app that starts long work from a request (a run, a sync, an import) has to refuse
it once the app is switched off, and a plain "is it enabled?" read races the disable:
the read can say yes while the disable is between its stop hook and its ``enabled``
write, and the work then starts after the stop hook already ran, so nothing stops it.
The gateway closes that race for itself by holding the app's lifecycle lock across the
stop hook and the write. Without this seam an app could close it only the same way, by
importing ``apps.manager.is_app_enabled`` and ``apps.manager.app_lifecycle_lock``: a
private layout an installed app breaks on whenever the wheel moves, and a raw lock an
app could hold for as long as it liked, which keeps the operator's disable, update and
uninstall of that app waiting behind it.

**Its own app only.** The app name comes from the context the SDK was built with, and
no method takes one, so an app can neither read another app's switch through it nor
contend on another app's lock. Like :class:`~kiro_crew.apps.audit_sdk.AuditSDK` this is
cooperative rather than unforgeable: hook code runs in the gateway process and could
build ``AppLifecycleSDK("other-app")`` or import the manager itself. What the seam
removes is the private import, not process isolation.

**Bounded, so the app cannot hold its own disable hostage.** :meth:`admit` never hands
the lock out. It takes it, reads the switch, runs the app's short check off the loop
when the app is enabled, and releases it, all inside one deadline
(:data:`MAX_ADMIT_TIMEOUT_SEC` at most). A check that outlives the deadline is
abandoned: the lock is released, the worker thread runs on and its answer is
discarded, and the app is told it was not admitted. Waiting for a disable that holds
the lock counts against the same deadline, which is also what bounds a call made from
the app's own ``on_shutdown`` hook (the disable holds the lock around that hook, and
the lock is not re-entrant): the call answers ``timed_out`` instead of deadlocking. The
start the gateway makes of the app holds it around ``on_startup`` too, and lends it to
the call (``boot_start.own_lock``).

**No permission gates it.** It reads only the app's own record and serializes only
against the app's own lifecycle, so it grants no reach an app lacks; it is populated
by :func:`~kiro_crew.apps.context.build_app_context` for every app, like ``audit``.
It is ``None`` on a hand-built context, because a default instance would have to
invent an app name.

**The one writer: the owner's yes on a grant card** (level 74).
:meth:`AppLifecycleSDK.request_host_exec_grant` asks the owner on a person-only
dashboard card for the app's missing host-exec grant and writes it only on the owner's
own yes (``apps.host_exec_grant_card``). Like ``ctx.audit.record_or_raise`` it answers
only under the name the gateway gave the app: an SDK an app built for a name of its
own choosing raises ``LookupError``, so no public spelling asks for another app's
grant.

The manager facade is imported at call time, so this module stays cheap to import
and aiohttp-free, like the context that carries it.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from typing import Any, Callable

from kiro_crew.apps.host_exec_grant_card import DEFAULT_GRANT_WAIT_SECS

logger = logging.getLogger(__name__)

#: The deadline :meth:`AppLifecycleSDK.admit` uses when the app names none.
DEFAULT_ADMIT_TIMEOUT_SEC = 10.0
#: The longest deadline an app may ask for. A longer one is clamped to this, so no
#: app can keep its own disable, update or uninstall waiting for longer than it.
MAX_ADMIT_TIMEOUT_SEC = 30.0


@dataclass(frozen=True)
class Admission:
    """What :meth:`AppLifecycleSDK.admit` decided.

    ``admitted`` is True only when the app was enabled under its lifecycle lock and
    the check, if any, returned within the deadline; ``value`` is then the check's
    return value. ``timed_out`` says the deadline passed (waiting for the lock, or in
    the check), so the app may offer a retry; otherwise a refusal means disabled. A
    check that raised propagates instead of producing an ``Admission``.
    """

    admitted: bool
    value: Any = None
    timed_out: bool = False


def _bounded_timeout(timeout: float) -> float:
    """*timeout* clamped into ``(0, MAX_ADMIT_TIMEOUT_SEC]``; a non-number is the default."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        return DEFAULT_ADMIT_TIMEOUT_SEC
    if math.isnan(timeout) or timeout <= 0:
        return DEFAULT_ADMIT_TIMEOUT_SEC
    return min(float(timeout), MAX_ADMIT_TIMEOUT_SEC)


class AppLifecycleSDK:
    """The app's view of its own lifecycle. Reached as ``ctx.lifecycle``."""

    def __init__(self, app_name: str, *, named_by_gateway: bool = False) -> None:
        self._app_name = app_name
        #: Whether the gateway chose *app_name* (the context it built) rather than the
        #: app. Only then may :meth:`request_host_exec_grant` raise a card.
        self._named_by_gateway = named_by_gateway

    @property
    def app_name(self) -> str:
        """The app this SDK answers for: the context's own name."""
        return self._app_name

    def is_enabled(self) -> bool:
        """Whether this app is installed and switched on.

        A blocking read of the app's install record that never writes, safe on a
        worker thread; call it through ``asyncio.to_thread`` from the event loop. A
        missing record reads as not enabled. For a decision that starts work, use
        :meth:`admit`, which reads the same switch without racing a disable.
        """
        from kiro_crew.apps import manager

        return manager.is_app_enabled(self._app_name)

    def host_exec_granted(self) -> bool:
        """Whether the owner's enable of this app stands, from the sealed marker (level 26).

        ``apps.host_exec_grants.host_exec_granted`` for this app's own name: the marker
        under the data home's ``host-exec-grants/`` folder that only the gateway writes,
        from the owner's enable or registration, and removes on every disable and on
        uninstall. The sandbox seals that folder read-only, so in-sandbox code cannot
        forge it, unlike the install record :meth:`is_enabled` reads. It is the source
        the pod gate, the app-token exchange and :meth:`AppContext.refresh_agents` read
        the owner's enable from, for an app that must refuse host-side work the owner
        has not switched on.

        A blocking stat that never writes; call it through ``asyncio.to_thread`` from
        the event loop. It fails closed: a missing marker, an unreadable one and any
        error answer ``False``. It answers only for this app's name.
        """
        from kiro_crew.apps import host_exec_grants

        try:
            return host_exec_grants.host_exec_granted(self._app_name) is True
        except Exception:  # noqa: BLE001 - an unknown answer is not an enable
            logger.debug("app %s: host-exec marker unreadable; not granted", self._app_name)
            return False

    async def request_host_exec_grant(
        self,
        request: Any,
        *,
        text: str,
        purpose: str,
        wait_secs: float = DEFAULT_GRANT_WAIT_SECS,
    ) -> str:
        """Ask the owner on a dashboard card for this app's missing host-exec grant (level 74).

        For an install that turned the app on before the grant existed: the record
        says on, :meth:`host_exec_granted` says no. *request* is the aiohttp request
        this app's in-process route is answering; the card shows in the dashboard tab
        of its ``X-Session-Key`` session. *text* is the card's question and *purpose*
        its detail line, each a non-empty ``str`` of at most 2,000 characters
        (``TypeError`` or ``ValueError`` before anything is read); the gateway writes
        the card's title and appends to the detail line the sentence telling the owner
        to reject when they never turned the app on.

        Returns ``"granted"`` when the grant stands now, the owner's yes included;
        ``"asked"`` when the card is still open after *wait_secs* (at most 30; a
        non-number, a negative or NaN waits 20), and the card stays open; ``""`` when
        nobody is asked or the owner did not allow it. One card is open per app at a
        time, raised only while the record says on and governance permits activating
        the app, both read again under the record lock before the grant is written.
        Only an answer the shared-decision record names the owner as giving writes it:
        never a Trust or YOLO sweep, an app token, a teammate or an answer no person
        gave. The owner's no is kept until the gateway restarts, and every decision is
        a Security Event Log row under ``<app>.host_exec_grant``.

        Must be awaited on the gateway's event loop. Raises ``LookupError`` before
        anything is read when the app, not the gateway, named this SDK.
        """
        if not self._named_by_gateway:
            raise LookupError(
                f"app {self._app_name}: a host-exec grant is asked only under the name the "
                "gateway gave the app (ctx.lifecycle)"
            )
        from kiro_crew.apps.host_exec_grant_card import request_grant

        return await request_grant(
            self._app_name, request, text=text, purpose=purpose, wait_secs=wait_secs
        )

    async def admit(
        self,
        check: Callable[[], Any] | None = None,
        *,
        timeout: float = DEFAULT_ADMIT_TIMEOUT_SEC,
    ) -> Admission:
        """Decide, under this app's lifecycle lock, whether work may start now.

        Takes the lock, reads the switch and, when the app is enabled, runs *check*
        on a worker thread, then releases the lock. A disable either completes before
        this reads the switch (not admitted), or starts after it and runs the app's
        stop hook later, so a stop counter or run record the check reads stays
        honest. Keep *check* short: it runs while the operator's disable waits.

        Must be awaited on the gateway's event loop. *timeout* (seconds, at most
        :data:`MAX_ADMIT_TIMEOUT_SEC`) covers both the wait for the lock and the
        check; past it the answer is ``Admission(False, timed_out=True)``. An
        exception *check* raises propagates to the caller, after the lock is
        released.
        """
        from kiro_crew.apps.boot_start import own_lock

        def _decide() -> Admission:
            if not self.is_enabled():
                return Admission(admitted=False)
            return Admission(admitted=True, value=check() if check is not None else None)

        async def _under_lock() -> Admission:
            async with own_lock(self._app_name):
                return await asyncio.to_thread(_decide)

        try:
            return await asyncio.wait_for(_under_lock(), _bounded_timeout(timeout))
        except asyncio.TimeoutError:
            logger.warning("app %s: lifecycle admission timed out; not admitted", self._app_name)
            return Admission(admitted=False, timed_out=True)
