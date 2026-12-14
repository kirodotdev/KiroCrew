"""Finding and stopping this home's gateway: ``kirocrew stop`` and ``kirocrew gateway-pid``.

``_stop`` asks a running gateway for an authenticated shutdown first, and signals a pid
only once it is shown to be this home's gateway (its lock, its loopback listener, its
command line); it then stops the MCP gateway daemon. Before it ends a gateway it asks
whether a worktree removal or a cutover is in progress, and stops nothing while one
is (:func:`_refuse_if_held_off`). The service-alias and lock-holder
refusals live here because ``kirocrew restart`` makes the same checks.

Split out of ``kiro_crew.cli_server``, which stays the import path and the patch target: every
name here is reached as ``kiro_crew.cli_server.<name>``, and a patch through that facade
reaches this module (``kiro_crew._facade_mirror``). Nothing here imports the facade.
New stop work goes here.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import shlex
import signal
import sys
import time
import urllib.error
import urllib.request
from typing import NoReturn

from kiro_crew import _process_group_supervisor, platform_compat
from kiro_crew.cli_server_peer import (
    _GatewayPeerRefused,
    _owner_verified_secret_urlopen,
    _recorded_gateway_pid,
    loopback_dial_host,
    loopback_url_host,
)
from kiro_crew.config.loader import config_dir, read_local_secret
from kiro_crew.gateway_lock import LockHolder, LockProbeError, lock_holder
from kiro_crew.gateway_shutdown_budget import TOTAL_SHUTDOWN_BUDGET_SECS
from kiro_crew.port_resolution import _basename_stem, _is_kirocrew_process, resolve_client_port
from kiro_crew.sel import sel
from kiro_crew.service import controller as service_controller

_SHUTDOWN_RESPONSE_MAX_BYTES = 4096

#: Bound on the Windows ``taskkill /T`` that stops the gateway's tree. The walk
#: grows fast with the tree: 11.9 s for about 1,500 processes and 158.8 s for
#: about 2,300 on a real host, so the bound leaves room past that.
_STOP_TREE_TIMEOUT_SECS = 600.0


def _request_gateway_shutdown(port: int, *, expect_pid: int | None = None) -> bool:
    """Request graceful shutdown through the gateway's self-authenticating API.

    This is the safe fallback when the platform listener lookup returns no pid,
    whether because nothing listens on TCP or because the lookup tool itself is
    unavailable -- the request needs no port tool. The request targets a fixed
    IPv4 loopback URL and presents
    the per-generation local secret; the handler independently requires both
    loopback origin and a constant-time secret match before setting the same
    shutdown event as SIGTERM.

    A stale secret cannot authorize another gateway generation, and no process
    identity is guessed or signaled on this path. Any missing credential,
    refusal, malformed response, or transport failure returns ``False`` so the
    caller retains the existing no-target diagnostic.

    No port-ownership pre-check is applied here: the empty-lookup ``_stop`` arm
    is the path taken precisely when the listener lookup cannot be trusted, so a
    port-lookup gate would delete the fallback rather than protect it.

    The secret is instead bound to the connection that carries it, through
    :func:`_owner_verified_secret_urlopen`. With the gateway's owner-only
    ``AF_UNIX`` socket present it rides that socket and the CONNECTED peer is
    checked (``SO_PEERCRED`` uid plus the recorded gateway pid and start token)
    -- no listener lookup involved. Without one (a TCP-only gateway, native
    Windows) it rides loopback TCP and the far end of THIS 4-tuple must be the
    recorded gateway owned by this account (``/proc`` on Linux,
    ``GetExtendedTcpTable`` on Windows, ``lsof`` on macOS). There is no
    unverified send: a host that cannot prove the peer refuses, and a refused
    peer returns ``False`` like any other failure, so ``_stop`` keeps its
    no-target diagnostic.

    With *expect_pid* the connected peer must also be that pid
    (:func:`_owner_verified_secret_urlopen`), so the request ends only the
    gateway a caller checked.
    """
    secret = read_local_secret(port, dial_host=loopback_dial_host(port))
    if not secret:
        return False
    request = urllib.request.Request(
        f"http://{loopback_url_host(port)}:{port}/api/shutdown",
        method="POST",
        headers={"X-Local-Secret": secret, "Content-Type": "application/json"},
        data=b"{}",
    )
    try:
        # Passed on only when set, so a stand-in for the sender keeps its signature.
        if expect_pid is None:
            opened = _owner_verified_secret_urlopen(
                request, port, timeout=5, operation="gateway_stop"
            )
        else:
            opened = _owner_verified_secret_urlopen(
                request, port, timeout=5, operation="gateway_stop", expect_pid=expect_pid
            )
        with opened as response:
            if int(response.status) != 200:
                return False
            raw = response.read(_SHUTDOWN_RESPONSE_MAX_BYTES + 1)
            if len(raw) > _SHUTDOWN_RESPONSE_MAX_BYTES:
                return False
            payload = json.loads(raw)
    except (
        _GatewayPeerRefused,
        http.client.HTTPException,
        OSError,
        RecursionError,
        UnicodeError,
        ValueError,
        urllib.error.URLError,
    ):
        return False
    return bool(isinstance(payload, dict) and payload.get("ok") and payload.get("shutting_down"))


#: Seconds the held-off ask may take; a gateway that has not answered by then is stopped.
_HELD_OFF_ASK_TIMEOUT_SECS = 5

#: The codes every restart inside the gateway is refused with while a worktree removal
#: or a cutover runs (``kiro_crew.restart_pending.refusal``), each with the work it names.
HELD_OFF_WORK = {"removal_in_progress": "a worktree removal", "cutover_in_progress": "a cutover"}

#: Exit status of a stop or a restart held off that way (``EX_TEMPFAIL``): nothing was
#: stopped, and a later try may succeed.
EXIT_HELD_OFF = 75


def _refuse_if_held_off(port: int) -> None:
    """Exit without stopping anything while the gateway reports a removal or a cutover.

    Ending the gateway cuts that work: an app backend's ``git worktree remove`` half
    way, or a cutover between its live-target pointer and service definition writes.
    Every restart inside the gateway refuses then (``kiro_crew.restart_pending``),
    and the plain ``POST /api/restart/when-idle`` read names the code as
    ``held_off``. Any other outcome returns and the stop goes on as before: no
    secret, no answer, a refused peer, an older gateway without the field. So a
    wedged gateway that does not answer is still stopped, and the refusal names the
    command that stops it anyway, for work that does not finish.
    """
    secret = read_local_secret(port, dial_host=loopback_dial_host(port))
    if not secret:
        return
    request = urllib.request.Request(
        f"http://{loopback_url_host(port)}:{port}/api/restart/when-idle",
        method="POST",
        headers={"X-Internal-Secret": secret, "Content-Type": "application/json"},
        data=b"{}",
    )
    try:
        with _owner_verified_secret_urlopen(
            request, port, timeout=_HELD_OFF_ASK_TIMEOUT_SECS, operation="gateway_stop"
        ) as response:
            answer = json.loads(response.read())
    except (
        _GatewayPeerRefused,
        http.client.HTTPException,
        OSError,
        RecursionError,
        UnicodeError,
        ValueError,
        urllib.error.URLError,
    ):
        return
    code = answer.get("held_off") if isinstance(answer, dict) else None
    work = HELD_OFF_WORK.get(code) if isinstance(code, str) else None
    if work is None:
        return
    sel().log_api_access(
        caller="cli",
        operation="gateway_stop",
        outcome="denied",
        source="cli",
        resources=f"port={port} reason={code}",
    )
    pid = _recorded_gateway_pid(port)
    anyway = "" if pid is None else f"\n   To stop it anyway, run: {_manual_stop_command(pid)}"
    print(
        f"❌ Not stopping the gateway on port {port}: {work} is in progress. "
        f"Try again once it has finished.{anyway}"
    )
    sys.exit(EXIT_HELD_OFF)


def _report_authenticated_shutdown(
    port: int,
    reason: str = "listener_lookup_empty",
    *,
    expect_pid: int | None = None,
    held_off_asked: bool = False,
) -> bool:
    """Request, audit, and report an authenticated graceful shutdown.

    *reason* names the path that asked, since three of them do: the port lookup
    found nobody (the default), it found a listener no argv pattern classifies
    (``argv_declined_listener``), or it found this home's gateway on Windows,
    which has no SIGTERM (``windows_found_listener``). The SEL record separates them.
    A removal or a cutover in progress exits first (:func:`_refuse_if_held_off`),
    unless *held_off_asked* says the caller has already asked.
    *expect_pid* pins the request to that pid (:func:`_request_gateway_shutdown`);
    the pinned stop's arms pass it (:func:`_stop_expected_pid`).
    """
    if not held_off_asked:
        _refuse_if_held_off(port)
    # Passed on only when set, so a stand-in for the request keeps its signature.
    pinned = {} if expect_pid is None else {"expect_pid": expect_pid}
    if not _request_gateway_shutdown(port, **pinned):
        return False
    named = "" if expect_pid is None else f" expect_pid={expect_pid}"
    sel().log_api_access(
        caller="cli",
        operation="gateway_stop",
        outcome="allowed",
        source="cli",
        resources=f"port={port} via=api reason={reason}{named}",
    )
    print(f"✅ Requested graceful shutdown from gateway on port {port}.")
    return True


#: Longest process basename ``_stop`` echoes to the operator's terminal.
_MAX_ECHOED_NAME_LEN = 64


def _terminal_safe_name(name: str) -> str:
    """Reduce an untrusted process name to characters safe to print.

    The name comes from another process's own ``argv[0]``: any local process
    can bind the gateway port and choose it, so it is attacker-producible text
    headed for the operator's terminal. Every non-printable code point is dropped
    -- C0/C1 controls (so ESC and BEL, which start and end ANSI SGR and OSC
    sequences), and Unicode format characters -- and the result is capped, so a
    crafted name can neither drive the terminal nor flood the line.
    ``str.isprintable`` is the filter: it keeps letters, digits, punctuation and
    ordinary spaces of every script and rejects the whole control and format
    classes without enumerating escape grammars.
    """
    return "".join(ch for ch in name if ch.isprintable())[:_MAX_ECHOED_NAME_LEN]


def _verified_loopback_gateway_pids(port: int) -> list[int]:
    """The pids a ``127.0.0.1:<port>`` request reaches, if they are our gateway.

    Empty unless the process that would answer is provably the gateway that
    recorded itself on this port. That proof has to exist before the request is
    made, because the request carries the per-generation local secret and that
    secret mints owner tokens: handing it to whatever answers would let a
    foreign local process act as the operator. Reachability is not identity, and
    argv cannot supply it here -- being argv-declined is the whole situation
    this path serves. So the proof is the one
    ``port_resolution._gateway_owns_port`` documents, minus its argv step (which
    that contract itself keeps as defense in depth rather than proof), plus the
    start identity and the ADDRESS the request will actually reach:

    1. the pid and start token the gateway recorded for this port --
       ``run/gateway-<port>.pid`` and its ``.start`` sidecar, written ``0600``
       inside the ``0700`` ``run/`` dir, which is on the ``is_sensitive_path``
       floor, so another local user cannot nominate a process of theirs;
    2. that start token still matches the live pid's, so a pid left behind by a
       crash and recycled onto an unrelated process cannot inherit the claim;
    3. the pid is one of those a loopback connect actually reaches
       (:func:`platform_compat.loopback_owner_pids` mirrors the kernel's
       most-specific-bind dispatch) -- so a gateway bound to some other specific
       address can never vouch for a process squatting ``127.0.0.1``;
    4. the pid is owned by this account.

    Fails closed at every step. Denies outright off POSIX, where
    ``process_owner_uid`` reports no owner and the file-permission argument the
    recorded identity rests on does not hold -- the same boundary
    ``_gateway_owns_port`` draws, for the same reason. A same-account attacker is
    out of scope by construction: they can already read the secret file itself.
    """
    if not platform_compat.IS_POSIX:
        return []
    pid = _recorded_gateway_pid(port)
    if pid is None:
        return []
    if pid not in platform_compat.loopback_owner_pids(platform_compat.find_port_listeners(port)):
        return []
    owner = platform_compat.process_owner_uid(pid)
    if owner is None or owner != os.getuid():
        return []
    return [pid]


def _gateway_pid(port: int | None = None) -> None:
    """Print this home's gateway-lock holder as one line of JSON, then exit 0.

    Read-only. Resolves the incumbent through :func:`gateway_lock.lock_holder`,
    the same non-destructive oracle ``stop --expect-pid`` and ``restart`` use,
    so the answer is **socket-independent**: it names a draining gateway that
    has already released its listener socket but still holds ``gateway.lock``,
    which the desktop's own ``lsof``/``netstat`` listener snapshot cannot. Left
    unhandled, the desktop cannot name the incumbent, refuses to respawn, and
    sits with no gateway until a human relaunches. The desktop supervisor calls
    this when its listener snapshot comes up empty, so it can wait for the named
    pid to exit (releasing the lock) before spawning.

    Output is a single JSON object on stdout, exit code 0 in every case the
    probe can answer:

    - ``{"holder": "process", "pid": N, "alive": true, "source": "..."}``
      -- a live holder is named; the caller waits for pid N to exit.
    - ``{"holder": "nobody"}`` -- the lock is free (or its recorded holder is
      dead); nothing is holding it, so the caller may spawn at once.

    An indeterminate probe (:class:`gateway_lock.LockProbeError`) splits two
    ways. When the lock is POSITIVELY held by a gateway that hides its own pid
    -- a draining gateway whose stamp is unreadable under a Windows mandatory
    lock -- it prints ``{"holder": "held"}`` and exits 0: a gateway IS alive,
    so the caller waits for the lock to be released (the gateway to finish
    exiting) and then spawns, rather than giving up. Otherwise -- the probe
    could not establish whether the lock is held (an unopenable lock file, an
    unmeasurable filesystem), or a forked inheritor that nothing ends holds it
    -- it prints ``{"holder": "indeterminate", "reason": "..."}`` and exits 2:
    waiting has no end, so the caller must NOT spawn and must not wait
    unbounded -- it surfaces the terminal error.

    Given *port* (``--port``), a positively held lock whose holder is
    unnameable is named from the gateway's own run record for that port
    instead (:func:`_recorded_gateway_pid`: ``run/gateway-<port>.pid`` whose
    start token still matches the live pid), as ``source: "run_record"`` --
    the fallback ``stop`` already takes. No record, or a stale one, still
    prints ``held``.
    """
    try:
        holder = lock_holder(config_dir())
    except LockProbeError as exc:
        if exc.held:
            recorded = _recorded_gateway_pid(port) if port is not None else None
            if recorded is not None:
                # The same fallback _config_dir_owner takes for `stop`: the
                # gateway's own fresh run record for this port names the holder.
                holder = LockHolder(pid=recorded, alive=True, source="run_record")
            else:
                # Positively held, holder unnameable: a live gateway (likely still
                # draining). Name it as held so the caller waits for release.
                print(json.dumps({"holder": "held", "reason": str(exc)}))
                return
        else:
            print(json.dumps({"holder": "indeterminate", "reason": str(exc)}))
            sys.exit(2)
    if holder.pid is None or not holder.alive:
        print(json.dumps({"holder": "nobody"}))
        return
    print(
        json.dumps(
            {
                "holder": "process",
                "pid": holder.pid,
                "alive": holder.alive,
                "source": holder.source,
            }
        )
    )


def _stop_expected_pid(port: int, expect_pid: int, *, shutdown_unpinnable: bool = False) -> None:
    """SIGTERM ``expect_pid`` only while it is provably this home's gateway on ``port``.

    Three facts are read here, immediately before the signal: ``expect_pid`` is
    the sole listener on ``port``, it looks like a Kiro Crew gateway, and it is the
    live holder of this home's ``gateway.lock``. A caller that identified a
    gateway earlier names it by pid, so a listener that replaced it in between
    -- another home's gateway, or a fresh one -- is refused instead of stopped.

    The signal is pinned to the process those checks examined, not to its number:
    a pidfd is opened before the checks and the signal goes through it, so a pid
    recycled after the checks cannot receive it. Where no pidfd exists (macOS,
    Windows) the stop refuses. Every refusal signals nothing and exits 1.

    *shutdown_unpinnable* (the desktop app's ``--expect-pid`` with
    ``--keeps-grants``) does not refuse where no pidfd can be opened or
    signalled through, or the command line is not recognised: after the same
    listener and lock checks it ends ``expect_pid`` through the authenticated
    shutdown, whose peer check on the connection that carries the secret also
    requires that pid. A shutdown the gateway does not accept is a refusal.
    Nothing on this path falls back to the port.
    """

    def refuse(reason: str, message: str) -> NoReturn:
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="denied",
            source="cli",
            resources=f"port={port} expect_pid={expect_pid} reason={reason}",
        )
        print(f"❌ {message} Not signalling anything.")
        sys.exit(1)

    def check_listener() -> None:
        listeners = platform_compat.find_listening_pids(port)
        if listeners != [expect_pid]:
            shown = ", ".join(str(p) for p in listeners) or "nothing"
            refuse(
                "listener_mismatch",
                f"Port {port} is held by {shown}, not by the expected pid {expect_pid}.",
            )

    def check_lock_holder() -> None:
        try:
            holder = lock_holder(config_dir())
        except LockProbeError as exc:
            refuse("lock_probe_indeterminate", f"{exc}.")
        if holder.pid != expect_pid or not holder.alive:
            refuse(
                "lock_holder_mismatch",
                f"Pid {expect_pid} does not hold this home's gateway lock.",
            )

    def shut_down(reason: str) -> None:
        # No pidfd to signal through, so the gateway is asked to stop itself,
        # on a connection whose peer must be expect_pid.
        check_listener()
        check_lock_holder()
        if not _report_authenticated_shutdown(port, reason, expect_pid=expect_pid):
            refuse(
                "shutdown_refused",
                f"Pid {expect_pid} could not be asked to stop through its authenticated shutdown.",
            )
        for _ in range(10):  # up to 1s, so the port is freed
            time.sleep(0.1)
            if _pid_exited(expect_pid):
                break
        _stop_mcp_gateway_daemon()

    # Its pidfd calls also work on a Python built without the os and signal wrappers.
    if not platform_compat.IS_LINUX:
        if not shutdown_unpinnable:
            refuse(
                "unpinnable_platform",
                "--expect-pid needs a pidfd (Linux) to pin the process it stops.",
            )
        if expect_pid <= 0:
            refuse("invalid_pid", f"Pid {expect_pid} is not a process id.")
        shut_down("expect_pid_no_pidfd")
        return
    # A number past a C int is no pid, and the raw syscall would cut it to another one.
    if not 0 < expect_pid <= 0x7FFFFFFF:
        refuse("invalid_pid", f"Pid {expect_pid} is not a process id.")
    try:
        pidfd = _process_group_supervisor._pidfd_open(expect_pid)
    except ProcessLookupError:
        refuse("process_already_exited", f"Pid {expect_pid} has already exited.")
    except OSError as exc:
        if not shutdown_unpinnable:
            refuse("identity_unavailable", f"Cannot pin pid {expect_pid} ({exc}).")
        shut_down("expect_pid_no_pidfd")
        return
    try:
        check_listener()
        if not _is_kirocrew_process(expect_pid):
            if not shutdown_unpinnable:
                refuse("not_kirocrew", f"Pid {expect_pid} does not look like a Kiro Crew gateway.")
            shut_down("expect_pid_not_kirocrew")
            return
        check_lock_holder()
        check_listener()
        try:
            _process_group_supervisor._pidfd_send_signal(pidfd, signal.SIGTERM)
        except ProcessLookupError:
            refuse("process_already_exited", f"Pid {expect_pid} has already exited.")
        except OSError as exc:
            # A syscall filter can allow pidfd_open and refuse the send.
            if not shutdown_unpinnable:
                if isinstance(exc, PermissionError):
                    refuse("permission_denied", f"No permission to stop pid {expect_pid}.")
                refuse("signal_unavailable", f"Cannot signal pid {expect_pid} ({exc}).")
            shut_down("expect_pid_no_pidfd")
            return
    finally:
        os.close(pidfd)

    for _ in range(10):  # up to 1s, so the port is freed
        time.sleep(0.1)
        if _pid_exited(expect_pid):
            break
    sel().log_api_access(
        caller="cli",
        operation="gateway_stop",
        outcome="allowed",
        source="cli",
        resources=f"pids=[{expect_pid}] port={port} via=expect_pid",
    )
    print(f"✅ Sent SIGTERM to gateway (pid {expect_pid}).")
    _stop_mcp_gateway_daemon()


def _refuse_service_alias(operation: str, port: int) -> bool:
    """Refuse ``kirocrew stop`` / ``kirocrew restart`` when ``kirocrew.service``
    is an alias of another unit, before the foreground-gateway fallback.

    Returns True (and prints the refusal, audits it, and the caller must exit 1)
    when a systemd scope holds our name as an alias; False when none does, so the
    caller proceeds unchanged.

    ``service_controller.stop_service()`` / ``restart_service()`` /
    ``is_service_active()`` all fail CLOSED on an alias — the aliased unit is not
    this gateway, so they never select, count, or act on it. That is correct, but
    it reads to the fallback below like "no managed service here", which then
    finds the process the alias target's manager is supervising on the port,
    SIGTERMs it (the manager restarts it at once — the rendered unit carries
    ``Restart=always``) and, for restart, spawns a detached replacement that
    competes for the port and the ``KIROCREW_HOME`` lock. The CLI cannot justify
    mutating a process it does not manage, so it stops here: exit 1, nothing
    signalled, nothing spawned. ``service uninstall`` already refuses an alias
    whole and ``service status`` already names it; this is the same guard for the
    two verbs that otherwise fall through to signalling.
    """
    holder = service_controller.service_alias_holder()
    if holder is None:
        return False
    sel().log_api_access(
        caller="cli",
        operation=operation,
        outcome="denied",
        source="cli",
        resources=f"port={port} reason=service_name_is_alias scope={holder.scope}",
    )
    # Spell the remedy for the ACTUAL scope and verb, not a fixed
    # `sudo systemctl restart`: a user-scope alias is reached with
    # `systemctl --user` (plain `sudo systemctl` hits the system manager and
    # answers "Unit not found" or acts on a different unit), and a user who ran
    # `kirocrew stop` must be told to STOP the holder, not restart it.
    verb = "restart" if operation == "gateway_restart" else "stop"
    systemctl = "systemctl --user" if holder.scope == "user" else "sudo systemctl"
    print(
        f"❌ kirocrew.service is an alias of {holder.unit_id} in the {holder.scope} "
        f"scope; this command does not manage that unit. {verb.capitalize()} it with\n"
        f"   `{systemctl} {verb} {holder.unit_id}`, or remove the alias."
    )
    return True


def _process_path(pid: int) -> str:
    """Where *pid* runs from, with ``/`` separators, or ``""`` when unreadable.

    The executable path where the host reports one (Linux, macOS), else the
    command line (the only source Windows has), without its opening quote.
    """
    where = platform_compat.process_executable_path(pid) or platform_compat.process_command_line(
        pid
    )
    return (where or "").replace("\\", "/").lstrip('"')


def _config_dir_owner(port: int | None = None) -> tuple[int, bool] | None:
    """The live ``gateway.lock`` holder as ``(pid, from_desktop_bundle)``, or ``None``.

    Best effort: a free lock and any probe failure both return ``None``.
    ``from_desktop_bundle`` reads the same ``backend-dist`` path component
    :func:`platform_compat.is_bundled_interpreter` reads for this process, in
    :func:`_process_path` of the holder.

    A Windows mandatory lock hides the pid stamp from every other handle, so
    the probe answers "held, holder unnameable" (``LockProbeError.held``).
    Given *port*, that one answer names the holder from the gateway's own run
    record instead (:func:`_recorded_gateway_pid`: ``run/gateway-<port>.pid``
    whose start token still matches the live pid). No record, a stale one, or
    no *port* returns ``None``.
    """
    try:
        holder = lock_holder(config_dir())
    except LockProbeError as exc:
        if not exc.held or port is None:
            return None
        holder = LockHolder(pid=_recorded_gateway_pid(port), alive=True, source="run_record")
    except OSError:
        return None
    if holder.pid is None or not holder.alive:
        return None
    segments = _process_path(holder.pid).split("/")
    return holder.pid, platform_compat.BUNDLED_BACKEND_DIST_DIRNAME in segments[:-1]


#: How many ancestors of the gateway are read to find the desktop app. The app
#: spawns the bundled interpreter directly; the slack covers a launcher shim
#: inside the bundle.
_SUPERVISOR_SEARCH_DEPTH = 4


def _desktop_supervisor_pid(holder_pid: int) -> int | None:
    """The live desktop app that spawned the gateway *holder_pid*, or ``None``.

    The gateway runs from ``<app>/<resources>/backend-dist/``; the app's own
    executable sits elsewhere under ``<app>``. The first ancestor outside the
    bundle must run from under ``<app>``. A gateway the app left behind (the app
    quit or crashed) has a reaped, reused or re-homed parent, so it is not
    supervised and a stop from here stays down. Paths compare case-folded:
    Windows and macOS paths are case-insensitive, and a false match only
    refuses. Any unreadable step returns ``None``.
    """
    segments = _process_path(holder_pid).split("/")
    try:
        bundle_at = segments[:-1].index(platform_compat.BUNDLED_BACKEND_DIST_DIRNAME)
    except ValueError:
        return None
    if bundle_at < 2:
        return None
    app_root = "/".join(segments[: bundle_at - 1]).casefold() + "/"
    bundle_root = "/".join(segments[: bundle_at + 1]).casefold() + "/"
    pid = holder_pid
    for _ in range(_SUPERVISOR_SEARCH_DEPTH):
        pid = platform_compat.get_ppid(pid)
        if pid <= 1:
            return None
        where = _process_path(pid).casefold()
        if where.startswith(bundle_root):
            continue
        return pid if where.startswith(app_root) else None
    return None


def desktop_app_supervisor(port: int, *, explicit_port: bool) -> tuple[int, int] | None:
    """``(gateway_pid, app_pid)`` when the desktop app supervises this home's gateway.

    The check :func:`_refuse_desktop_supervised` refuses on, without the audit
    record or the message, so a caller that would run ``kirocrew restart`` can
    learn beforehand that it will be refused. ``None`` when the gateway is not
    recognised as the app's, or any probe fails.

    The lock names this home's gateway, but ``--port`` can name another home's
    gateway on another port. With *explicit_port* the answer is the app only
    when this home's gateway is a listener on *port*; an empty or failed
    listener lookup answers ``None``.
    """
    found = _config_dir_owner(port)
    if found is None or not found[1]:
        return None
    gateway_pid = found[0]
    if explicit_port and gateway_pid not in platform_compat.find_listening_pids(port):
        return None
    app_pid = _desktop_supervisor_pid(gateway_pid)
    return None if app_pid is None else (gateway_pid, app_pid)


def _refuse_desktop_supervised(operation: str, port: int, *, explicit_port: bool) -> bool:
    """Refuse *operation* when the desktop app supervises this home's gateway.

    The app restarts a gateway that goes away, so killing it from the CLI is
    undone (``stop``) or raced (``restart``). Like a systemd/launchd unit, the
    gateway's manager owns its lifecycle: nothing is signalled, one SEL
    ``denied`` event is written, and the remedy is printed. Returns ``True``
    after refusing. A gateway that is not recognised as the app's, including any
    probe failure, returns ``False`` and keeps the existing path; see
    :func:`desktop_app_supervisor` for what is recognised.
    """
    found = desktop_app_supervisor(port, explicit_port=explicit_port)
    if found is None:
        return False
    gateway_pid, app_pid = found
    sel().log_api_access(
        caller="cli",
        operation=operation,
        outcome="denied",
        source="cli",
        resources=f"pids=[{gateway_pid}] port={port} reason=desktop_app_supervised app_pid={app_pid}",
    )
    if operation == "gateway_restart":
        print(
            f"❌ The Kiro Crew desktop app (pid {app_pid}) runs this gateway (pid {gateway_pid}), "
            f"so `kirocrew restart` will not kill it.\n"
            f"   Restart it from the app (Settings → About → Restart gateway), "
            f"or quit the app and run `kirocrew restart` again."
        )
    else:
        print(
            f"❌ The Kiro Crew desktop app (pid {app_pid}) runs this gateway (pid {gateway_pid}), "
            f"so `kirocrew stop` will not kill it: the app would start it again.\n"
            f"   Quit the app to stop the gateway."
        )
    return True


def _stop(
    cli_port: int | None = None, *, expect_pid: int | None = None, keeps_grants: bool = False
) -> None:
    """Stop a running Kiro Crew gateway.

    Accepts the raw CLI ``--port`` value (``None`` when not passed).
    Resolution and service-bypass are both derived from this single input:

    - ``cli_port is None``: user didn't pass ``--port``, so we resolve via
      env/config/default AND try the systemd/launchd service first.
    - ``cli_port is not None``: user explicitly targeted a port, so we
      bypass the service short-circuit and SIGTERM the gateway bound to
      that port directly.

    ``expect_pid`` (CLI ``--expect-pid``, only together with ``--port``) narrows
    the stop to that one pid; see :func:`_stop_expected_pid`. With
    ``keeps_grants`` as well (the desktop app's Stop and restart of an older
    gateway on Linux), the stop first makes the refusals the port stop makes --
    a gateway another running desktop app supervises, a removal or a cutover in
    progress -- and ends that pid through the authenticated shutdown where it
    cannot be pinned with a pidfd.

    Without ``--port`` the held-off ask (:func:`_refuse_if_held_off`) runs once,
    before the service manager is handed the stop: ``systemctl stop`` and a
    launchd bootout end the gateway without asking it. The later paths then skip
    their own ask.
    """
    if expect_pid is not None:
        if cli_port is None:
            print("❌ --expect-pid needs --port. Not signalling anything.")
            sys.exit(2)
        port = resolve_client_port(cli_port)
        if keeps_grants:
            if _refuse_desktop_supervised("gateway_stop", port, explicit_port=True):
                sys.exit(1)
            _refuse_if_held_off(port)
        _stop_expected_pid(port, expect_pid, shutdown_unpinnable=keeps_grants)
        return
    port = resolve_client_port(cli_port)
    held_off_asked = cli_port is None
    if held_off_asked:
        _refuse_if_held_off(port)
    try:
        stopped_by_service = cli_port is None and service_controller.stop_service()
    except service_controller.ServiceStopRefused as exc:
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="denied",
            source="cli",
            resources=f"port={port} via=service reason=service_stop_refused",
        )
        print("❌ The service manager refused to stop kirocrew. Run it by hand:")
        for hint in exc.hints:
            print(f"   {hint}")
        sys.exit(1)
    if stopped_by_service:
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="allowed",
            source="cli",
            resources=f"port={port} via=service",
        )
        _refuse_if_gateway_outlived_service_stop()
        print("✅ Stopped kirocrew service.")
        print("   An enabled service starts again at the next boot or login.")
        print("   To keep it stopped, remove it: kirocrew service uninstall")
        _stop_mcp_gateway_daemon()
        return

    # Before the foreground-gateway fallback: refuse when our name is an alias of
    # another unit. ``stop_service()`` returned False for it (it fails closed on
    # an alias), but the fallback below would then SIGTERM the alias target's
    # managed process on the port — exactly what this CLI must not do.
    if cli_port is None and _refuse_service_alias("gateway_stop", port):
        sys.exit(1)

    # Same rule for the desktop app, which starts its gateway again after a
    # stop from here. ``--expect-pid`` alone (above) is the app's stop of its
    # own gateway and is not refused.
    if _refuse_desktop_supervised("gateway_stop", port, explicit_port=cli_port is not None):
        sys.exit(1)

    # Cross-platform port -> listening PID lookup (lsof on POSIX, netstat -ano
    # on Windows — there is no lsof there, so an lsof-only lookup makes
    # `kirocrew stop` a no-op on Windows).
    pids = platform_compat.find_listening_pids(port)

    if not pids:
        # Neither fallback below needs the port tool, so both run BEFORE the
        # tool-absent exit: a live gateway is stopped through its API or its
        # lock file whether or not `lsof`/`netstat` can be trusted, and the
        # tool diagnostic is reserved for the case where nothing else found a
        # gateway either. Graceful API first -- it signals no guessed pid.
        # Read before the request: a gateway removes its pid file as it exits. The
        # request is pinned to it, so the gateway waited for is the one that answered.
        recorded = _recorded_gateway_pid(port)
        if _report_authenticated_shutdown(
            port, expect_pid=recorded, held_off_asked=held_off_asked
        ):
            _wait_for_stopping_gateway([] if recorded is None else [recorded])
            return
        # The port probe found nothing, but the port probe is not how a gateway
        # is actually kept single-instance — the gateway.lock flock is (see
        # gateway_lock.py). A gateway bound to a unix socket only, or one whose
        # listener the port probe missed, still holds that lock; refusing here
        # would tell the operator "nothing running" the same turn `kirocrew
        # gateway` refuses to start because the lock IS held. Fall back to the
        # lock-owner oracle before giving up.
        try:
            holder = lock_holder(config_dir())
        except LockProbeError as exc:
            # Indeterminate is neither "free" nor "held": signalling the pid the
            # file records could hit an unrelated process that reused the number.
            sel().log_api_access(
                caller="cli",
                operation="gateway_stop",
                outcome="denied",
                source="cli",
                resources=f"port={port} reason=lock_probe_indeterminate",
            )
            print(f"❌ {exc}. Not signalling anything; check the file and retry.")
            sys.exit(1)
        if holder.pid is not None and holder.alive:
            # A live holder is never signalled from here, whoever it is: the
            # lock proves a gateway is up, not that the pid it names is one
            # this command may stop or has confirmed the state of. Name the
            # holder and the manual step instead.
            _refuse_lock_holder("gateway_stop", port, holder.pid)
        # Distinguish "lookup tool absent" from "genuinely no listener":
        # find_listening_pids folds a missing lsof into an empty list, so without
        # this a running gateway would be mis-reported as stopped (and _restart
        # would then double-spawn).
        if not platform_compat.listening_pid_tool_available():
            _tool = platform_compat.listening_pid_tool()
            # A host that keeps its binaries outside the system directories
            # (NixOS, a Homebrew or conda prefix) has the tool and still lands
            # here, because the lookup is pinned to those directories. Telling
            # that operator to install what they already have sends them in
            # circles, so name where it actually is instead.
            _unpinned = platform_compat.tool_outside_trusted_dirs(_tool)
            _reason = f"{_tool}_outside_trusted_dirs" if _unpinned else f"{_tool}_not_found"
            sel().log_api_access(
                caller="cli",
                operation="gateway_stop",
                outcome="no_target",
                source="cli",
                resources=f"port={port} reason={_reason}",
            )
            if _unpinned:
                print(
                    f"`{_tool}` is installed at {_unpinned}, outside the system directories "
                    f"Kiro Crew resolves it from, so it cannot look up the gateway process "
                    f"on port {port}. Falling back to PATH is deliberately refused: a "
                    f"gateway's PATH can lead with writable directories."
                )
            else:
                print(
                    f"`{_tool}` not found — cannot look up the gateway process on "
                    f"port {port}. Install {_tool} and retry."
                )
            sys.exit(1)
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="no_target",
            source="cli",
            resources=f"port={port}",
        )
        # The lookup above lists nothing of another account, so its empty answer can
        # hide a listener. Linux names its socket to everybody; elsewhere this is None.
        from pathlib import Path

        if platform_compat._linux_loopback_listener_inodes(port, Path("/proc"), any_address=True):
            print(
                f"Port {port} is held by a program that this command cannot see, such as "
                f"one of another account. Nothing was stopped."
            )
        else:
            print(f"No Kiro Crew gateway currently running on port {port}.")
        sys.exit(1)

    # Only kill processes that are actually Kiro Crew gateways.
    # Note: TOCTOU race exists between this check and the kill — the PID could be
    # recycled. Acceptable risk for an interactive CLI tool with low blast radius.
    unrecognized = [p for p in pids if not _is_kirocrew_process(p)]
    pids = [p for p in pids if _is_kirocrew_process(p)]
    verified = [] if pids else _verified_loopback_gateway_pids(port)
    if verified and _report_authenticated_shutdown(
        port, "argv_declined_listener", expect_pid=verified[0], held_off_asked=held_off_asked
    ):
        # argv is not the only identity a gateway has, and it is the weakest:
        # every spawn shape has to be taught to the patterns, and the desktop
        # app's is not among them. So before refusing, ask the gateway to stop
        # ITSELF -- one loopback request carrying this generation's secret, which
        # it published at startup whatever its command line reads. Answering
        # shuts down the answerer, so no pid is guessed and nothing here signals
        # a process it has not identified. The request is only made once the
        # process that will receive that secret is proven to be our gateway
        # (_verified_loopback_gateway_pids); unproven keeps the refusal below.
        _wait_for_stopping_gateway(verified)
        return
    if not pids:
        # Something holds the port, but nothing on it classifies as a Kiro Crew
        # gateway. Reporting "no gateway running" here is misleading — the port
        # is occupied — and it sends ``kirocrew restart`` on to spawn a
        # replacement the KIROCREW_HOME lock then refuses. Name the pids and, when
        # a cmdline is cheap to read, its basename, so the operator can see what
        # actually holds the port (an unregistered wrapper module is the common
        # case). Exit 1 with a distinct audit reason.
        basenames: list[str] = []
        for p in unrecognized:
            cmdline = platform_compat.process_command_line(p)
            if not cmdline:
                continue
            # A quoted executable path ("C:\Program Files\...\python.exe") is one
            # token, so its basename is reported rather than the fragment before the
            # first space. This only names the holder; the gateway check splits a
            # Windows command line by the C runtime's rules.
            try:
                tokens = shlex.split(cmdline, posix=not platform_compat.IS_WINDOWS)
            except ValueError:
                tokens = cmdline.split()
            if tokens:
                safe = _terminal_safe_name(_basename_stem(tokens[0]))
                if safe:
                    basenames.append(safe)
        pid_list = ", ".join(str(p) for p in unrecognized)
        detail = f" ({', '.join(basenames)})" if basenames else ""
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="no_target",
            source="cli",
            resources=f"port={port} reason=unrecognized_listener pids={unrecognized}",
        )
        print(
            f"Port {port} is held by pid {pid_list}{detail}, not recognised as a "
            f"Kiro Crew gateway. Not stopping it."
        )
        sys.exit(1)

    # Windows has no SIGTERM, and the tree kill below ends the gateway before its
    # own shutdown sequence (state flush, child reaping) runs. So ask it to stop
    # itself first, as the desktop app's stop does, and wait as long as a service
    # manager waits before its hard kill. Only a gateway that refused the request
    # or outlived the wait is tree-killed.
    graceful = platform_compat.IS_WINDOWS and _report_authenticated_shutdown(
        port, "windows_found_listener", held_off_asked=held_off_asked
    )
    if not platform_compat.IS_WINDOWS and not held_off_asked:
        # SIGTERM ends the gateway without asking it, so ask first.
        _refuse_if_held_off(port)
    if graceful:
        # Classify each survivor again: once the gateway exits, an unrelated
        # process may get its pid before the wait looks again.
        alive = _wait_for_pids_exit(pids, TOTAL_SHUTDOWN_BUDGET_SECS)
        pids = [p for p in alive if _is_kirocrew_process(p)]

    sent: set[int] = set()
    denied: list[int] = []
    # taskkill's exit code for each denied pid, in ``denied`` order (Windows).
    denied_taskkill_exits: list[int | None] = []
    timed_out: list[int] = []
    for pid in pids:
        if platform_compat.IS_WINDOWS:
            # A gateway that refused the request above or outlived its wait:
            # kill_process_tree uses `taskkill /T /F` so the gateway's
            # detached kiro-cli / MCP-server children are reaped too (a single-PID
            # kill_pid would orphan them). kill_process_tree raises
            # ProcessLookupError / PermissionError / OSError on non-zero
            # taskkill exit — same shape POSIX uses.
            alive_before = platform_compat.pid_exists(pid)
            try:
                platform_compat.kill_process_tree(
                    pid, platform_compat.SIGTERM, timeout=_STOP_TREE_TIMEOUT_SECS
                )
                sent.add(pid)
            except ProcessLookupError:
                # taskkill /T exits 128 when any process of the tree is gone by
                # the time it reaches it, the gateway included, so a gateway it
                # just ended also lands here. Alive a moment ago means stopped.
                if alive_before:
                    sent.add(pid)
            except TimeoutError as exc:
                timed_out.append(pid)
                print(f"⚠️  {exc}")
            except PermissionError as exc:
                denied.append(pid)
                denied_taskkill_exits.append(getattr(exc, "taskkill_exit", None))
            except OSError as exc:
                # Generic taskkill failure — re-check liveness rather than
                # guessing whether the pid is denied vs really gone.
                if platform_compat.pid_exists(pid):
                    denied.append(pid)
                    denied_taskkill_exits.append(getattr(exc, "taskkill_exit", None))
                else:
                    # The gateway is gone; the error may name what outlived it.
                    if alive_before:
                        sent.add(pid)
                    print(f"⚠️  {exc}")
            continue
        start_id = platform_compat.get_process_start_id(pid)
        try:
            os.kill(pid, signal.SIGTERM)
            sent.add(pid)
            # A gateway suspended with Ctrl+Z acts on the SIGTERM only once it runs again. After
            # a long pause its own watchdog may end it instead. A running one ignores this.
            # Under `stty tostop` its shutdown output can suspend it again. That is left so on
            # purpose: this command only sends signals, it does not change how a gateway ends.
            if platform_compat.IS_POSIX and start_id:
                # A pidfd holds the process across the check and the signal. None: the gateway is
                # gone and another process may have its number, so nothing is sent by number.
                # False: no pidfd (every host but Linux), or refused. Only then by number.
                resumed = platform_compat.signal_pid_pinned(pid, start_id, signal.SIGCONT)
                if resumed is False:
                    platform_compat._signal_pinned_pid(pid, start_id, signal.SIGCONT)
        except ProcessLookupError:
            pass
        except PermissionError:
            denied.append(pid)

    if sent:
        _via = " via=tree_kill" if platform_compat.IS_WINDOWS else ""
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="allowed",
            source="cli",
            resources=f"pids={sorted(sent)} port={port}{_via}",
        )
        _verb = "Terminated" if platform_compat.IS_WINDOWS else "Sent SIGTERM to"
        print(f"✅ {_verb} gateway (pid {', '.join(str(p) for p in sorted(sent))}).", flush=True)
        _wait_for_stopping_gateway(sorted(sent))
    if sent or graceful:
        _stop_mcp_gateway_daemon()
    if denied:
        resources = f"pids={denied} port={port}"
        if platform_compat.IS_WINDOWS:
            resources += f" taskkill_exit={denied_taskkill_exits}"
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="denied",
            source="cli",
            resources=resources,
        )
        # Windows has no sudo: taskkill is denied across an elevation
        # boundary, so the remedy is an elevated terminal.
        remedy = (
            "run it again from an Administrator terminal"
            if platform_compat.IS_WINDOWS
            else "try: sudo kirocrew stop"
        )
        print(f"❌ No permission to stop pid {', '.join(str(p) for p in denied)} — {remedy}")
        sys.exit(1)
    if timed_out:
        # Not a refusal: taskkill, or the drain after it, was still ending the tree
        # when its bound ran out, so the gateway may be half stopped. Saying "No permission" here
        # sent operators to an Administrator terminal for nothing.
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="denied",
            source="cli",
            resources=f"pids={timed_out} port={port} reason=taskkill_timeout",
        )
        print(
            f"❌ Stopping pid {', '.join(str(p) for p in timed_out)} did not finish within "
            "its time limit; its processes were still ending. Run kirocrew stop again."
        )
        sys.exit(1)
    if not sent and not graceful:
        sel().log_api_access(
            caller="cli",
            operation="gateway_stop",
            outcome="no_target",
            source="cli",
            resources=f"port={port} reason=process_already_exited",
        )
        print(f"No Kiro Crew gateway currently running on port {port} (process already exited).")
        sys.exit(1)


def _manual_stop_command(pid: int) -> str:
    """The command an operator runs to stop *pid* by hand on this platform."""
    if platform_compat.IS_WINDOWS:
        return f"taskkill /PID {pid} /T"
    return f"kill -TERM {pid}"


def _force_stop_command(pids: list[int], *, posix_sep: str = " ") -> str:
    """The command an operator runs to force-kill *pids* on this platform.

    POSIX keeps each caller's existing ``kill -9`` text, pid separator
    included, so only the Windows wording differs.
    """
    if platform_compat.IS_WINDOWS:
        return "taskkill " + " ".join(f"/PID {pid}" for pid in pids) + " /T /F"
    return "kill -9 " + posix_sep.join(str(pid) for pid in pids)


def _refuse_if_lock_held(operation: str, port: int) -> None:
    """Refuse *operation* unless ``gateway.lock`` is positively free.

    A live holder is refused and named (:func:`_refuse_lock_holder`); an
    indeterminate probe is refused too, since "free" is the one answer that
    would let a second writer spawn. Returns only when the lock is free.
    """
    try:
        holder = lock_holder(config_dir())
    except LockProbeError as exc:
        sel().log_api_access(
            caller="cli",
            operation=operation,
            outcome="denied",
            source="cli",
            resources=f"port={port} reason=lock_probe_indeterminate",
        )
        print(f"❌ {exc}. Not signalling anything and not starting a replacement.")
        sys.exit(1)
    if holder.pid is not None and holder.alive:
        _refuse_lock_holder(operation, port, holder.pid)


def _refuse_if_gateway_outlived_service_stop() -> None:
    """Exit 1 when a live process still holds ``gateway.lock`` after the service
    stop, leaving it and the MCP gateway daemon running.

    The lock, not the unit, keeps a home to one gateway, so a gateway started by
    hand can hold it while the unit crash-loops in its restart backoff, and the
    daemon is that gateway's. Checked on systemd, where ``systemctl stop``
    returns once the unit's processes are gone; ``launchctl bootout`` returns
    before its job exits, so a holder read then may be the agent's own gateway.
    An indeterminate probe makes no claim.
    """
    if service_controller.current_platform() == service_controller.Platform.SYSTEMD:
        try:
            holder = lock_holder(config_dir())
        except LockProbeError:
            return
        if holder.pid is not None and holder.alive:
            print(
                f"⚠️  Stopped kirocrew service, but pid {holder.pid} still holds "
                f"{config_dir() / 'gateway.lock'}: the service stop did not end it, so it "
                f"and the MCP gateway daemon were left running.\n"
                f"   To stop it, run `kirocrew stop` again, or: "
                f"{_manual_stop_command(holder.pid)}"
            )
            sys.exit(1)


def _refuse_lock_holder(operation: str, port: int, pid: int) -> NoReturn:
    """Refuse *operation* because ``gateway.lock`` is held by the live *pid*.

    Reached when the port lookup found nothing and the authenticated shutdown
    got no answer, yet the lock says a gateway is up. The lock is the oracle
    for "is something running" -- without it ``kirocrew stop`` and ``kirocrew
    restart`` report "nothing running" the same moment ``kirocrew gateway``
    refuses to start for a live pid. It is NOT a path to signal through: a
    Kiro Crew holder that neither the port nor the API could reach is in a
    state this command cannot verify, and a foreign holder is not this
    command's to stop. Both are refused the same way -- one SEL ``denied``
    event whose reason names the kind of holder, a refusal that names the
    lock path, the pid and the exact manual command, exit 1 -- and nothing is
    signalled.
    """
    kirocrew = _is_kirocrew_process(pid)
    kind = "kirocrew" if kirocrew else "foreign"
    sel().log_api_access(
        caller="cli",
        operation=operation,
        outcome="denied",
        source="cli",
        resources=f"pids=[{pid}] port={port} reason=lock_holder_{kind}",
    )
    lock_path = config_dir() / "gateway.lock"
    manual = _manual_stop_command(pid)
    tail = "\n   Not starting a replacement." if operation == "gateway_restart" else ""
    if kirocrew:
        print(
            f"❌ {lock_path} is held by pid {pid}: a Kiro Crew gateway is running, but "
            f"the port lookup and the authenticated shutdown could not reach it, so it is "
            f"not signalled from here.\n"
            f"   To stop it manually, run: {manual}{tail}"
        )
    else:
        print(
            f"❌ {lock_path} is held by pid {pid}, but it does not look like a Kiro Crew "
            f"gateway process — refusing to stop it. If this is wrong, stop it manually: "
            f"{manual}{tail}"
        )
    sys.exit(1)


def _stop_mcp_gateway_daemon() -> None:
    """Take the MCP gateway daemon down with the gateway it served.

    The daemon is a separate session leader, so the gateway's own SIGTERM never
    reaches it; it exits on its own once its owner is gone (``--owner-pid``), but
    that probe runs on an interval, and a ``kirocrew restart`` spawns the next
    gateway inside that window -- which then finds a healthy daemon on the socket
    and adopts it. A daemon adopted across a code change is how pooled MCP
    backends kept speaking a wire shape the new gateway did not read. Stopping
    it here, synchronously, means the replacement always spawns its own.

    Best-effort: every outcome but ``absent`` prints one line, and none fails
    the command that called it.
    """
    try:
        from kiro_crew.mcp_gateway.daemon_control import stop_daemon

        outcome = stop_daemon()
    except Exception:  # pragma: no cover - defensive; the stop already succeeded
        logging.getLogger("kiro_crew.cli_server").debug(
            "mcp gateway daemon stop failed", exc_info=True
        )
        return
    if outcome == "stopped":
        print("✅ Stopped the MCP gateway daemon and its pooled MCP servers.")
    elif outcome == "draining":
        print("⏳ MCP gateway daemon is draining its pooled MCP servers; it exits on its own.")
    elif outcome == "denied":
        print(
            "⚠️  No permission to stop the MCP gateway daemon; it exits once it sees its gateway is gone."
        )
    elif outcome == "unverified":
        print("⚠️  Something other than gatewayd answers the MCP gateway socket; left it alone.")
    elif outcome == "unreachable":
        print("⚠️  Could not reach the MCP gateway daemon to stop it; nothing was signalled.")


def _pid_exited(pid: int) -> bool:
    """Return True if *pid* does not exist, or has exited and only waits to be reaped.

    Routes through ``platform_compat.pid_exists`` — a raw ``os.kill(pid, 0)``
    would TERMINATE the process on Windows instead of probing it. A container
    whose pid 1 reaps nothing keeps an exited gateway as a zombie for good, so a
    zombie counts as exited, but only once its last thread is gone: Linux shows a
    process as a zombie from the moment its main thread ends, while the last thread
    first frees the memory (about 0.1 s for 1.3 GB) and only then closes the
    descriptors, ``gateway.lock`` among them.
    """
    if not platform_compat.pid_exists(pid):
        return True
    if platform_compat.pid_is_zombie(pid) is not True:
        return False
    # None: the pid was reaped since, or macOS, whose zombies hold no descriptor.
    threads = platform_compat.process_thread_count(pid)
    return threads is None or threads <= 1


def _wait_for_stopping_gateway(pids: list[int]) -> None:
    """Return once the gateway told to stop is gone; name one that outlives the wait.

    A stopping gateway holds ``gateway.lock`` until it exits, and a gateway started
    before then refuses and exits. The wait is as long as a service manager's before
    its hard kill.
    """
    still = _wait_for_pids_exit(pids, TOTAL_SHUTDOWN_BUDGET_SECS) if pids else []
    if still:
        print(
            f"⏳ Gateway (pid {', '.join(str(p) for p in still)}) is still shutting down; "
            "a new gateway cannot start until it exits."
        )


def _wait_for_pids_exit(pids: list[int], timeout: float) -> list[int]:
    """Block until every pid in *pids* is gone. Return the ones still alive.

    An empty return means they all exited. :func:`_restart` uses this to keep a
    replacement gateway from starting while the incumbent is still shutting down.

    The incumbent holds an exclusive ``flock`` on ``<KIROCREW_HOME>/gateway.lock``
    (see :mod:`kiro_crew.gateway_lock`) for its whole lifetime, and the release
    happens only after ``asyncio.run(_gateway(...))`` returns — so the lock
    outlives dashboard teardown, cron-scheduler stop, conversation-log flushes,
    and MCP child reaping. The replacement's acquire is a single non-blocking
    attempt that prints a refusal and exits 1, so spawning it too early leaves NO
    gateway running at all. ``_stop`` reports nothing back, which is why restart
    does its own bounded wait; ``_stop`` itself waits here too, so a start typed
    right after a stop finds the lock free.

    Pid reuse is possible but fails SAFE: the caller classifies the pids as
    Kiro Crew gateways once, before the stop, and a pid recycled onto an unrelated
    process only makes this wait time out. That produces a loud refusal, never a
    premature "the incumbent is gone" all-clear. Re-classifying inside the loop
    would invert that -- a recycled pid would read as "not a gateway" and let the
    replacement spawn while the real incumbent still holds the lock. ``_stop``
    tree-kills what this returns, so it classifies the survivors again first.
    """
    if not pids:
        return []
    deadline = time.monotonic() + timeout
    while True:
        alive = [p for p in pids if not _pid_exited(p)]
        if not alive or time.monotonic() >= deadline:
            return alive
        time.sleep(0.1)
