"""The credentials a gateway publishes per listener, and the guards that keep them true.

The secret files, the listener sidecars recorded for each bound address, the Windows
listener guards with their reconciliation against the live socket, and the
listener-lost exit.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
from collections.abc import Sequence
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        LISTENER_LOST_EXIT_CODE,
        DashboardState,
        ListenerGuard,
        SecondaryLoopback,
        _bind_once,
        logger,
        platform_compat,
        port_resolution,
        release_site,
        run_marker,
        shutdown_event,
    )


def _live_sibling_port(own_port: int) -> int | None:
    """A DIFFERENT port in this data home whose gateway is verifiably alive.

    ``None`` when this start is the only live gateway in the home, which is the
    normal single-instance case. Uses the same ownership proof the client port
    discovery already trusts (recorded pid, actually holds the port, same uid,
    argv looks like a gateway), so a stale marker left by a crash does not count
    as a sibling and never blocks a legitimate credential write.

    Blocking (/proc + filesystem); call from the executor, never the loop.
    """
    try:
        for port in run_marker.marker_ports():
            if int(port) == int(own_port):
                continue
            if port_resolution._gateway_owns_port(int(port)):
                return int(port)
    except Exception:
        # Discovery failing must not block startup: fall through to the write.
        # A missed sibling degrades to the pre-existing last-writer-wins
        # behaviour, never to a gateway that cannot start.
        logger.debug("live-sibling discovery failed", exc_info=True)
    return None


def _write_instance_credentials(
    secret_path: Path,
    port: int,
    host: str,
    secret: str,
    extra_hosts: Sequence[str] = (),
) -> None:
    """Publish this gateway's internal-API credential.

    Before any credential it writes the identity record, ``run/gateway-<port>.pid``
    and its ``.start`` token (:func:`run_marker.write_identity_record`): every CLI
    command that sends the owner secret checks the peer it reached against that
    record, so a credential on disk without it is refused. Best-effort, as
    ``write_marker`` is: it never raises, so it cannot stop the gateway starting.

    Then writes up to three files with different lifetimes:

    * ``run/gateway-<port>.secret`` -- ALWAYS, and first of these. Paired with the port
      rather than the listener, for readers that resolve a port and nothing
      finer. First because it is load-bearing for boot: a pod waits on it.
    * ``run/gateway-<port>-<address>.secret`` -- whenever the bound address is
      known. Names ONE listener, so a client that dialled a specific address
      either reads the credential of the party it reached or reads nothing. A
      port number alone cannot carry that: ``KIROCREW_BIND=::1`` leaves IPv4
      ``127.0.0.1:<port>`` free for a co-resident to take, and a port-keyed
      lookup would hand that co-resident this gateway's credential.
    * ``.local_secret`` -- only when no other gateway in this data home is
      verifiably alive on a different port. Overwriting it while a sibling is
      serving is the desync this guard exists to prevent: the sibling keeps
      comparing against its own in-memory value, every internal caller then
      sends the newcomer's credential, and the whole internal channel answers
      403 with a bare ``Forbidden`` until one of them restarts. The shared file
      is still written in the single-instance case because pre-per-port clients
      (an older CLI, a cron script from a previous install) read only that path.

    The listener-keyed write is CONTAINED rather than fatal, and it is ordered
    after the credential a booting pod waits on. ``_write_secret_file`` raises
    ``OSError`` on any failure -- including a Windows DACL apply that cannot
    resolve the invoking SID -- and the caller answers an ``OSError`` here by
    tearing the runner down, so letting this one propagate would let an extra
    artifact stop the gateway from starting at all. Its absence is safe in a way
    that is not true of the others: a client that finds no entry for the address
    it dialled refuses and asks for a token, so the cost is one explicit
    sign-in.

    An empty *host* suppresses the listener-keyed write for the same reason
    rather than filing the credential under a guessed address.

    Blocking fs I/O; the caller offloads this whole function.
    """
    run_marker.write_identity_record(int(port))
    _write_secret_file(run_marker.secret_path(int(port)), secret)
    # One sidecar per address this generation actually bound. The SET of them is
    # what a client reads to answer "does this gateway hold every family the host
    # I am dialling can resolve to?" -- so a gateway holding both loopback
    # families publishes two, and a name that resolves to either reaches only
    # this gateway. A single-family gateway publishes one, and a client dialling
    # the name finds a family uncovered and signs in explicitly instead.
    for address in dict.fromkeys(a for a in (host, *extra_hosts) if a):
        listener_path = run_marker.listener_secret_path(int(port), address)
        try:
            _write_secret_file(listener_path, secret)
        except OSError:
            # Named, not silent: a client dialling this address falls through to
            # the sign-in prompt, and the operator should be able to see why.
            # Only the file NAME is logged, never a value read from it.
            logger.warning(
                "Could not publish the listener sidecar %s; clients dialling that "
                "address will sign in explicitly instead.",
                listener_path.name,
                exc_info=True,
            )
        else:
            # Recorded only on success, so shutdown deletes exactly what this
            # generation put on disk and never a sibling's entry (see
            # run_marker.clear_marker).
            run_marker.note_published_listener(int(port), address)
    sibling = _live_sibling_port(int(port))
    if sibling is not None:
        logger.warning(
            "Not overwriting %s: another gateway in this data home is live on port %d. "
            "This instance's credential is published as %s; clients that resolve port %d "
            "will authenticate against it.",
            secret_path,
            sibling,
            run_marker.secret_path(int(port)).name,
            port,
        )
        return
    _write_secret_file(secret_path, secret)


def _write_secret_file(secret_path: Path, secret: str) -> None:
    """Write *secret* to *secret_path* with mode 0o600.

    Creates the parent directory if needed. On failure the (possibly
    truncated) file is removed and the original ``OSError`` is re-raised. On
    Windows an open refused because another program holds the file is retried
    for a moment first, off the event loop only.
    Caller is responsible for any further cleanup (e.g. tearing down the app
    runner). Both blocking steps (``mkdir`` and the ``os.open``/``os.close`` +
    ``restrict_to_owner`` write) live here so the caller can offload the whole
    thing with a single ``run_in_executor`` (no-blocking-call-on-event-loop).
    """
    from kiro_crew.atomic_write import retry_read_sharing_window

    try:
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        # Replace an existing file whatever its Windows attributes: the chmod's
        # write bit clears read-only, which refuses every write open, and the
        # truncation waits until the file is open, because Windows refuses a
        # truncating open of a hidden or system file. Only a regular file at the
        # name is chmodded: the mode change must not reach through a link.
        with contextlib.suppress(FileNotFoundError):
            if stat.S_ISREG(os.lstat(secret_path).st_mode):
                os.chmod(secret_path, 0o600)
        # Only the open is retried: it is the step a holder that denies write
        # sharing refuses, and nothing has been truncated or written yet.
        fd = retry_read_sharing_window(
            lambda: os.open(str(secret_path), os.O_WRONLY | os.O_CREAT, 0o600), secret_path
        )
        try:
            os.ftruncate(fd, 0)
            # Enforce perms even if the file already exists at looser mode.
            # restrict_to_owner (fail-loud), NOT fchmod_safe: fchmod_safe swallows
            # OSError, which would defeat the cleanup-and-reraise below — a
            # pre-existing file with loose perms would stay loose and the caller
            # never learns. On POSIX this applies chmod 0o600 by path;
            # on Windows an owner-only DACL (fchmod doesn't exist on
            # Windows, where a raw fchmod would be a silent no-op).
            platform_compat.restrict_to_owner(secret_path)
            with os.fdopen(fd, "w") as f:
                fd = -1  # fdopen took ownership; skip the redundant close below
                f.write(secret)
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
    except OSError:
        try:
            secret_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _register_listener_guard_shutdown(app: web.Application, state: DashboardState) -> None:
    """Register the on_cleanup hook that detaches the listener guard(s).

    MUST be called BEFORE ``runner.setup()`` freezes the app's signal lists. The
    guard is created after the TCP site binds (:func:`_arm_listener_guard`) and
    resolved here lazily via ``getattr``. Detaching first matters: cleanup stops
    every site, and a guard still armed would read its own site's closed
    listener as a lost one and try to rebind it mid-shutdown.

    Both guards are detached, SECONDARY FIRST, because that is the reverse of the
    order they were armed and the order is load-bearing. ``arm()`` captures the
    handler it displaced and delegates to it, so the secondary guard sits in
    front of the primary, and each guard restores its neighbour only while it is
    still the installed handler. Detaching the primary first therefore restores
    nothing and leaves the secondary's handler installed on the loop for good.
    The entry-port guards are armed between the two
    (:func:`_arm_entry_listener_guards`), so they are detached between them,
    newest first. The tailnet-direct and SSM guards are armed after the entry
    guards and before the secondary one (:func:`_arm_feature_listener_guards`),
    so they are detached after the secondary, newest first.
    """

    async def _listener_guard_shutdown(app_: web.Application) -> None:
        guards = [
            getattr(state, "_secondary_listener_guard", None),
            *reversed(getattr(state, "_feature_listener_guards", ())),
            *reversed(getattr(state, "_entry_listener_guards", ())),
            getattr(state, "_listener_guard", None),
        ]
        for guard in guards:
            if guard is not None:
                guard.stop()

    app.on_cleanup.append(_listener_guard_shutdown)


def _arm_listener_guard(
    state: DashboardState, runner: web.AppRunner, site: web.TCPSite | web.SockSite
) -> None:
    """Watch the just-started *site* and rebind it if its listener dies.

    Windows only, because the defect is: one failed ``accept()``
    (``ERROR_NETNAME_DELETED`` from an aborted tunnelled peer) makes the
    proactor loop close the LISTEN socket for good while the process and its
    accepted connections live on. The guard hooks the loop's exception handler
    for that exact report, self-probes ``/api/live`` over loopback
    periodically, rebinds the same host/port with bounded backoff, and exits
    non-zero when it cannot -- see
    :mod:`kiro_crew.dashboard.listener_guard`. Shared by ``start_dashboard``
    and the headless ``start_api_server``. POSIX selector loops keep the
    listener registered across a failed accept, so on those platforms this is
    a no-op rather than an idle probe task.
    """
    if not platform_compat.IS_WINDOWS:
        return

    # The guard's recovery contract is "rebind the listener's REAL bound name"
    # (see ``ListenerGuard.__init__``): it captures host/port from the live
    # LISTEN socket at construction. A site with no live asyncio server — an
    # inert site double in wiring tests, or a site whose ``start()`` was faked
    # out — gives the guard no name to capture and no listener to probe, and
    # arming it would misread boot as a dead listener. Real sites cannot hit
    # this: both callers arm immediately after ``await site.start()``, which
    # is what creates ``_server`` and its sockets.
    if not getattr(getattr(site, "_server", None), "sockets", None):
        return

    guard = ListenerGuard(
        runner,
        site,
        shutdown_event,
        bind_factory=_bind_once,
        # The primary's listener-keyed sidecar is subject to the same invariant
        # as the secondary's: it claims this gateway holds that address NOW, and
        # a rebind window is a stretch of time when nobody holds it. The
        # port-keyed credential is deliberately untouched -- it names the
        # generation, not a listener, and a booting pod waits on it.
        on_listener_lost=lambda: _listener_lost(state, "primary"),
        on_listener_restored=lambda: _listener_restored(state, "primary"),
    )
    guard.arm()
    state._listener_guard = guard


def _withdraw_listener_sidecar(state: DashboardState, which: str) -> bool:
    """Stop advertising one listener's address while this gateway does not hold it.

    Returns whether the address is unadvertised, which is a fact about the FILE
    rather than about this call: a claim that was never recorded advertises
    nothing, so it answers True. False means the sidecar could neither be
    removed nor blanked, so the credential is still readable for an address this
    generation does not hold -- the one outcome a caller must not treat as
    cleanup, because a co-resident that takes the address receives whatever a
    client sends to the name.
    """
    claim = getattr(state, "_listener_sidecars", {}).get(which)
    if claim is None:
        return True
    port, address, _secret = claim
    if run_marker.withdraw_published_listener(port, address):
        logger.warning(
            "Withdrew the %s listener sidecar for [%s]:%d: this gateway no longer holds "
            "that address, so clients dialling a name that resolves there will sign in "
            "explicitly instead of sending a credential to whoever takes it.",
            which,
            address,
            port,
        )
        return True
    # A False from the retraction has TWO causes that must not be collapsed: the
    # filesystem refused, and there was nothing of ours to retract (an address
    # this process never published, or one a previous call already withdrew --
    # the give-up path repeats the withdrawal by design). Only the first is an
    # advertised credential, so the answer is read off the file rather than off
    # the call: absent or empty covers no family, and a reader skips a blank
    # secret. An unreadable file is the refusal case and answers False.
    try:
        sidecar = run_marker.listener_secret_path(port, address)
        return not sidecar.exists() or sidecar.stat().st_size == 0
    except OSError:
        return False


def _republish_listener_sidecar(state: DashboardState, which: str) -> None:
    """Re-advertise a listener's address after a rebind has actually bound it."""
    claim = getattr(state, "_listener_sidecars", {}).get(which)
    if claim is None:
        return
    port, address, secret = claim
    if not secret:
        return
    try:
        _write_secret_file(run_marker.listener_secret_path(port, address), secret)
    except OSError:
        logger.warning(
            "Could not re-publish the %s listener sidecar for [%s]:%d after a rebind; "
            "clients dialling that address will sign in explicitly.",
            which,
            address,
            port,
            exc_info=True,
        )
        return
    run_marker.note_published_listener(port, address)


def _note_listener_sidecar(
    state: DashboardState, which: str, port: int, address: str, secret: str
) -> None:
    """Tell the guards which sidecar each listener owns, so they can maintain it.

    Called AFTER publication, because a claim that was never written must not be
    withdrawn or re-published. Recorded on *state* rather than captured in the
    guard's closure because the guard is armed at bind time, before the resolved
    port and the bound address are known -- the hooks resolve the claim when they
    fire instead.

    The credential rides along, and that is not a second copy of it: ``secret`` is
    the same immutable ``str`` object already held as ``app["local_secret"]`` for
    the auth middleware to compare against, so the process's exposure is
    unchanged. The alternative -- reading the value back off the port-keyed
    sidecar at re-publication time -- would make a rebind trust a file instead of
    the value this generation minted.
    """
    if not address:
        return
    sidecars = getattr(state, "_listener_sidecars", None)
    if sidecars is None:
        sidecars = {}
        state._listener_sidecars = sidecars
    sidecars[which] = (int(port), address, secret)


def _arm_secondary_listener_guard(
    state: DashboardState,
    runner: web.AppRunner,
    secondary: SecondaryLoopback,
    port: int,
) -> None:
    """Watch the SECOND loopback listener and stop advertising it if it dies.

    The primary listener gets :func:`_arm_listener_guard`; this one needs its own
    guard for the same Windows defect and a different terminal action. One failed
    ``accept()`` closes a LISTEN socket for good while the process lives on, so
    without this the second family's socket can be gone while its sidecar still
    tells every client that this gateway holds that address -- and a co-resident
    that then binds the freed address receives the credential a client sends to
    the name. The sidecar's whole meaning is presence, so an unguarded second
    listener makes the claim unfalsifiable.

    Two differences from the primary, both deliberate:

    * **Its own attribute.** ``ListenerGuard`` keeps a reference to the handler it
      displaced and delegates to it, so two guards chain correctly -- but
      ``state._listener_guard`` is a single slot and reusing it would drop the
      primary's guard on the floor. Detachment then has to run in the REVERSE of
      the arming order (see :func:`_register_listener_guard_shutdown`), or the
      inner guard stays installed on the loop.
    * **It never exits the process.** The primary's terminal action is right for
      the listener a gateway exists to serve. Losing an ADDITIONAL family costs a
      client dialling a name one explicit sign-in, so killing a gateway that is
      still serving its primary listener would turn a degradation into an outage.
      The injected action withdraws the sidecar and stops guarding, which lands
      exactly in the degraded state this feature already handles and tests: a
      family uncovered, so clients refuse to send and prompt instead.
    """
    if not platform_compat.IS_WINDOWS:
        return
    if not getattr(getattr(secondary.site, "_server", None), "sockets", None):
        return
    guard = ListenerGuard(
        runner,
        secondary.site,
        shutdown_event,
        bind_factory=_bind_once,
        on_listener_lost=lambda: _listener_lost(state, "secondary"),
        on_listener_restored=lambda: _listener_restored(state, "secondary"),
        on_give_up=lambda reason: _secondary_listener_given_up(state, port, secondary, reason),
    )
    guard.arm()
    state._secondary_listener_guard = guard


def _login_host_lock(state: DashboardState) -> RLock:
    """The lock that serializes the two Windows guards' writes of the login-host record.

    Made on first use; ``dict.setdefault`` is atomic, so two guards firing at once
    still share one lock.
    """
    # A local import: owner functions run against the facade's globals.
    from threading import RLock

    lock: RLock = vars(state).setdefault("_login_host_rlock", RLock())
    return lock


def _loopback_literal(address: str) -> str:
    """The loopback literal of *address*'s family: ``::1`` for v6, else ``127.0.0.1``."""
    return "::1" if ":" in address else "127.0.0.1"


def _sync_login_host(state: DashboardState) -> bool:
    """Write the login-host record from which listeners are down right now.

    Only a gateway that bound BOTH loopback families owns the record here: one that
    holds a single family keeps whatever boot wrote (``_start_secondary_loopback_site``
    records a refused family, and no record means the host lacks it), so a guard
    never names, or clears the warning for, an address this gateway never held.
    Nothing down clears the record; one listener down names the literal the other
    still holds; both down leaves the record as it was. Returns whether the write
    landed. Serialized, because the two guards' hooks can run at once.
    """
    with _login_host_lock(state):
        sidecars = getattr(state, "_listener_sidecars", {})
        if "primary" not in sidecars or "secondary" not in sidecars:
            return True
        down: set[str] = getattr(state, "_listeners_down", set())
        port = sidecars["primary"][0]
        held = [
            _loopback_literal(claim[1]) for which, claim in sidecars.items() if which not in down
        ]
        if len(held) == len(sidecars):
            return run_marker.write_login_host(port, "")
        if not held:
            return True
        return run_marker.write_login_host(port, held[0])


def _listener_lost(state: DashboardState, which: str) -> bool:
    """A listener died: stop advertising it and record at once that ``localhost`` is shared.

    The guard retries the bind for a while before it gives up, and through those
    retries the freed address can already be another process's. So the login-host
    record (``run_marker.write_login_host``) changes from the moment of the loss,
    not only at the give-up, and clients that read it stop treating ``localhost``
    as this gateway's. Returns False when either step did not land, which the
    guard answers by ending this listener's life.
    """
    if not _withdraw_listener_sidecar(state, which):
        return False
    with _login_host_lock(state):
        down: set[str] | None = getattr(state, "_listeners_down", None)
        if down is None:
            down = set()
            setattr(state, "_listeners_down", down)
        down.add(which)
        return _sync_login_host(state)


def _listener_restored(state: DashboardState, which: str) -> None:
    """A rebind bound the address again: re-advertise it and update the record.

    A record that cannot be rewritten while a listener is still down would keep
    naming the address that is down, which another process may hold, so that ends
    the gateway the way a lost primary does.
    """
    _republish_listener_sidecar(state, which)
    with _login_host_lock(state):
        down: set[str] = getattr(state, "_listeners_down", set())
        down.discard(which)
        if not _sync_login_host(state) and down:
            _request_listener_lost_exit(state, "the login-host record could not be updated")


async def _entry_listener_probe(host: str, port: int, *, timeout: float) -> bool:
    """The entry guards' probe: sends nothing and says the listener answers.

    A request to the entry port is judged by the entry gate, and the guard's own
    ``GET /api/live`` is not a Crew API path there: each probe would be answered 404
    and written to the security event log as a refusal. The guard still checks on
    every interval that the LISTEN socket is open, and still hears a failed accept
    from the loop, which are the two signs of the defect it exists for.
    """
    return True


def _arm_entry_listener_guards(
    state: DashboardState,
    runner: web.AppRunner,
    sites: Sequence[web.SockSite],
    ref: Any,
) -> None:
    """Watch each entry-port listener and rebind it if it dies. Windows only.

    The same Windows defect as :func:`_arm_listener_guard`: one failed ``accept()``
    closes a LISTEN socket for good while the process lives on. Each entry site
    gets its own guard, which rebinds the loopback address and port it read from
    the live socket through ``_bind_once``. When a guard cannot, the entry port is
    closed and the gateway keeps serving its own listener
    (:func:`_close_entry_port`): the entry port is one the owner added for callers
    on other machines, and the programs on this machine do not depend on it.

    Call it right after the primary guard is armed and before the secondary one:
    the shutdown hook stops the guards in the reverse of that order
    (:func:`_register_listener_guard_shutdown`). The caller then asks
    :func:`_listener_closed_before_arming`.
    """
    if not platform_compat.IS_WINDOWS:
        return
    loop = asyncio.get_running_loop()

    def _given_up(reason: str) -> None:
        # A guard runs its hooks on a worker thread; the listeners, the guards and
        # the gate belong to the loop.
        loop.call_soon_threadsafe(_close_entry_port, state, ref, reason)

    def _rebound() -> None:
        # A guard that was in the middle of a rebind when the port was closed still
        # finishes it. That listener is closed again here.
        loop.call_soon_threadsafe(_reclose_entry_listeners, state, ref)

    for site in sites:
        if not getattr(getattr(site, "_server", None), "sockets", None):
            continue
        guard = ListenerGuard(
            runner,
            site,
            shutdown_event,
            bind_factory=_bind_once,
            probe=_entry_listener_probe,
            on_listener_restored=_rebound,
            on_give_up=_given_up,
        )
        guard.arm()
        state._entry_listener_guards.append(guard)


def _close_entry_port(state: DashboardState, ref: Any, reason: str) -> None:
    """Close the entry port after a guard gave up, and tell the owner. On the loop.

    *ref* is the app's ``entry_gate.GateRef``. Both entry listeners go, the one that
    still serves too: a proxy that dials ``localhost`` would otherwise reach the
    entry on one address and not the other. Their guards are stopped first, newest
    first, so none rebinds what is being closed. The gateway's own listener and its
    guard are not touched, and nothing reopens the port: a restart of the gateway
    does.
    """
    if ref.closed:
        return
    guards = list(getattr(state, "_entry_listener_guards", ()))
    # Not ``guard.stop()``: that cancels the probe task, and a rebind running inside
    # it would be cut off after its listener opened, with no guard holding that
    # listener. A retired guard finishes a rebind it had begun, and
    # :func:`_reclose_entry_listeners` closes that listener.
    for guard in reversed(guards):
        guard.retire()
    told = ref.close([guard.site for guard in guards], reason)
    if told is None:
        return
    logger.warning("%s (%s)", told.body, reason)
    try:
        state.notification_bus.push(told)
    except Exception:
        logger.debug("the entry-port-closed notification failed", exc_info=True)


def _reclose_entry_listeners(state: DashboardState, ref: Any) -> None:
    """Close an entry listener a guard reopened after the port was closed. On the loop.

    :func:`_close_entry_port` does not interrupt a rebind a guard has already begun,
    so one may land after it. A stopped guard begins no other. Does nothing while
    the port is open.
    """
    if not ref.closed:
        return
    for guard in getattr(state, "_entry_listener_guards", ()):
        release_site(guard.site)


def _arm_feature_listener_guards(
    state: DashboardState,
    runner: web.AppRunner,
    sites: Sequence[web.BaseSite],
    name: str,
) -> None:
    """Watch the tailnet-direct or SSM listeners and rebind one if it dies. Windows only.

    The same Windows defect as :func:`_arm_listener_guard`: one failed ``accept()``
    closes a LISTEN socket for good while the process lives on. These sites are
    plain ``TCPSite``s, so a rebind is a fresh ``TCPSite`` on the host, port and
    ``reuse_address`` the dead one was given, and the gate that decides every
    request on them (``SsmGate.owns`` by port, ``DirectGate.owns`` by address)
    claims the rebound listener the same way. A site that closed before this ran
    has no name to read, and the guard falls back to the host and port the site
    was created with, which for these sites is the same name.

    Two choices match the entry guards rather than the primary:

    * The probe sends nothing (:func:`_entry_listener_probe`): ``/api/live`` on
      these ports is a request their gate judges, so each probe would be one more
      refused or whois-checked request. The open-socket check and the loop's
      ``Accept failed`` report are the two signs of the defect.
    * Giving up logs and leaves the listener closed. These listeners are features
      the owner turned on beside the gateway's own, and ending a gateway that still
      serves its own listener would turn one lost feature into an outage.

    Call it right after the sites start and before the secondary guard is armed:
    the shutdown hook stops the guards in the reverse of that order
    (:func:`_register_listener_guard_shutdown`).
    """
    if not platform_compat.IS_WINDOWS:
        return

    def _given_up(reason: str) -> None:
        logger.error(
            "The %s listener was closed after a failed connection and could not be "
            "bound again (%s); it stays closed until the gateway restarts",
            name,
            reason,
        )

    guards = getattr(state, "_feature_listener_guards", None)
    if guards is None:
        guards = []
        state._feature_listener_guards = guards
    for site in sites:
        if not isinstance(site, web.TCPSite):
            continue
        if not getattr(getattr(site, "_server", None), "sockets", None):
            continue
        guard = ListenerGuard(
            runner,
            site,
            shutdown_event,
            probe=_entry_listener_probe,
            on_give_up=_given_up,
        )
        guard.arm()
        guards.append(guard)


def _listener_closed_before_arming(state: DashboardState) -> str:
    """Which listener was already closed when its guard was armed: ``"primary"``,
    ``"entry"`` or ``""`` for none.

    The entry binds are awaits between each listener's start and its guard. A guard
    reads the name it rebinds from the live socket, and a closed socket has none,
    so such a guard would later rebind some other port and call it a recovery.
    Always ``""`` off Windows, where no guard is armed.
    """
    primary = getattr(state, "_listener_guard", None)
    if primary is not None and not primary.listener_open():
        return "primary"
    if any(not guard.listener_open() for guard in getattr(state, "_entry_listener_guards", ())):
        return "entry"
    return ""


def _reconcile_listener_publication(
    state: DashboardState, which: str, port: int, address: str
) -> None:
    """Check a just-published listener against its live socket, once.

    Closes the window neither half can see on its own. Publication is an executor
    await, and a Windows accept failure landing inside it leaves a published claim
    for a closed listener: the guard either is not armed yet (the second family) or
    is armed with no claim recorded yet (the primary), and a withdrawal with no
    recorded claim answers True without touching the file, which recovery reads as
    "proceed". Either way the sidecar keeps naming an address this gateway does not
    hold, and nothing revisits it -- the probe is 60 seconds away and a rebind only
    helps if it binds.

    So EVERY published claim is reconciled the moment it is recorded, on every
    startup path. ``listener_open`` is the same test the guard's probe uses, so this
    asks the probe's question early rather than a different question, and a closed
    socket goes to ``check_now`` -- the guard's own entry point -- so the remedy is
    withdraw, rebind, escalate, not a second implementation of them here.

    Scheduled as a task because recovery is async and boot must not wait on a
    rebind; the guard holds every decision that follows. An unarmed guard (every
    POSIX platform, where the defect does not exist) has nothing to reconcile.
    """
    attr = "_listener_guard" if which == "primary" else "_secondary_listener_guard"
    guard = getattr(state, attr, None)
    if guard is None or guard.listener_open():
        return
    logger.critical(
        "The %s listener on [%s]:%d was already closed when its credential finished "
        "publishing, so the sidecar named an address this gateway does not hold; "
        "reconciling now instead of waiting for the probe",
        which,
        address,
        port,
    )
    task = asyncio.create_task(guard.check_now("closed during credential publication"))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _request_listener_lost_exit(state: DashboardState, reason: str) -> None:
    """Ask every armed guard for the listener-lost exit, so the process ends.

    Both guards, because the exit status is read off ONE of them
    (``_listener_guard``) while the condition can be discovered by the other, and
    a request that lands only on the discoverer would set the shutdown event with
    an exit status of 0 -- a clean stop, which is what a supervisor does NOT
    relaunch. Missing guards are skipped rather than required: neither arms off
    Windows, and the caller reaches here only from a guard that did.
    """
    for attr in ("_listener_guard", "_secondary_listener_guard"):
        guard = getattr(state, attr, None)
        if guard is not None:
            guard.request_exit(reason)


def _secondary_listener_given_up(
    state: DashboardState, port: int, secondary: SecondaryLoopback, reason: str
) -> None:
    """Terminal state for the second family: uncovered, and the gateway serves on.

    ``on_listener_lost`` has already withdrawn the sidecar by the time a give-up
    is reached, so this is idempotent by construction -- it repeats the
    withdrawal because the guard also gives up on the path where a rebind BOUND
    the address and the listener still answers nothing, and on that path the
    address was re-advertised in between.

    Serving on is right only while the withdrawal LANDED. A sidecar that can be
    neither removed nor blanked keeps advertising a live credential for an address
    this gateway has stopped holding, and no later pass revisits it: the guard is
    done, and ``clear_marker`` uses the same filesystem that just refused. That is
    not the one-explicit-sign-in degradation this terminal action exists for, so
    it escalates to the primary's action -- ending the process, which is what
    makes the readable value stop authenticating anywhere.

    Serving on, the address is one this host has and this gateway cannot get
    back, so it is treated as held by another process, exactly as a refused
    first bind is: the gateway records the literal it still holds and every
    login link names it instead of ``localhost`` (``run_marker.write_login_host``).
    """
    if not _withdraw_listener_sidecar(state, "secondary"):
        logger.critical(
            "The second loopback listener on [%s]:%d is gone (%s) and its sidecar could "
            "not be withdrawn, so a live credential stays readable for an address this "
            "gateway no longer holds; exiting with status %d instead of serving on "
            "behind a claim nothing can retract",
            secondary.address,
            port,
            reason,
            LISTENER_LOST_EXIT_CODE,
        )
        _request_listener_lost_exit(state, reason)
        return
    held = "127.0.0.1" if secondary.address == "::1" else "::1"
    with _login_host_lock(state):
        # The secondary stays down for good, so later primary events keep the warning.
        down: set[str] | None = getattr(state, "_listeners_down", None)
        if down is None:
            down = set()
            setattr(state, "_listeners_down", down)
        down.add("secondary")
        written = run_marker.write_login_host(port, held)
    if not written:
        logger.critical(
            "The second loopback listener on [%s]:%d is gone (%s) and the login-host "
            "record could not be written, so clients would still trust localhost; "
            "exiting with status %d instead of serving on",
            secondary.address,
            port,
            reason,
            LISTENER_LOST_EXIT_CODE,
        )
        _request_listener_lost_exit(state, reason)
        return
    logger.warning(
        "The second loopback listener on [%s]:%d is not coming back (%s). The gateway "
        "keeps serving its primary listener; clients dialling a name that resolves to "
        "[%s] will sign in explicitly, and login links name %s instead of localhost.",
        secondary.address,
        port,
        reason,
        secondary.address,
        held,
    )
