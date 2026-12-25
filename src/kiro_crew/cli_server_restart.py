"""``kirocrew restart``: stop the running gateway, then start and wait for its replacement.

Holds the wait for the incumbent's pids to exit, the detached spawn of ``kirocrew
gateway`` from this install's own console script, the readiness probe with its
deadline and checkpoints, the ``gateway.log`` lines relayed when the replacement dies,
and the sign-in URL printed once it serves. The checks it shares with ``kirocrew
stop`` come from ``cli_server_stop``.

Split out of ``kiro_crew.cli_server``, which stays the import path and the patch target: every
name here is reached as ``kiro_crew.cli_server.<name>``, and a patch through that facade
reaches this module (``kiro_crew._facade_mirror``). Nothing here imports the facade.
New restart work goes here.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import platform_compat, update_next_start
from kiro_crew.cli_server_peer import (
    _GatewayPeerRefused,
    _owner_verified_secret_urlopen,
    loopback_dial_host,
    loopback_url_host,
)
from kiro_crew.cli_server_stop import (
    EXIT_HELD_OFF,
    _config_dir_owner,
    _force_stop_command,
    _refuse_desktop_supervised,
    _refuse_if_lock_held,
    _refuse_lock_holder,
    _refuse_service_alias,
    _report_authenticated_shutdown,
    _stop,
    _terminal_safe_name,
    _verified_loopback_gateway_pids,
    _wait_for_pids_exit,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader import config_dir, read_local_secret
from kiro_crew.dashboard.origin import dashboard_origin, resolve_dashboard_host
from kiro_crew.env import resolved_command_casing
from kiro_crew.gateway_lock import LockProbeError, lock_holder
from kiro_crew.instances import run_marker
from kiro_crew.loopback_http import loopback_urlopen
from kiro_crew.owner_only_files import owner_only_opener
from kiro_crew.port_resolution import (
    _basename_stem,
    _gateway_owns_port,
    _is_kirocrew_process,
    resolve_client_port,
)
from kiro_crew.sel import sel
from kiro_crew.service import controller as service_controller
from kiro_crew.service import linux as svc_linux
from kiro_crew.service.common import RESTART_NOT_UP, RESTART_REFUSED, RESTART_UNCONFIRMED

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

#: What :func:`_poll_until_serving` saw: the outcome, the child's exit status (for
#: :data:`_POLL_EXITED`, and for :data:`_POLL_EXPIRED` after a Windows zero exit) and
#: the whole seconds it waited (for :data:`_POLL_EXPIRED`; longer than the budget
#: while a boot-time update apply ran).
_PollResult = tuple[str, "int | None", int]


def _incumbent_from_lock_holder(port: int, *, shutdown_acknowledged: bool) -> list[int]:
    """Name the gateway :func:`_restart` must outwait when the port lookup cannot.

    ``_stop`` has just run without naming a pid: with ``lsof``/``netstat``
    unavailable the port lookup is blind, so ``_stop`` requests a graceful
    shutdown over the authenticated API and returns. The incumbent is now
    exiting but still owns ``gateway.lock`` until its teardown finishes.
    Waiting on an empty pid list returns at once, and a replacement spawned at
    that moment loses the lock race to the exiting incumbent, exits, and
    leaves NO gateway once the incumbent is gone. The lock itself knows who
    the incumbent is, so ask it and wait on that pid with the same timeout
    ladder as the port-lookup path.

    *shutdown_acknowledged* says whether ``_stop`` returned, i.e. a gateway
    accepted the authenticated shutdown. Only then is the live holder the
    exiting incumbent, and only then is it returned as ``[holder_pid]`` to be
    waited on, whatever its argv reads. Returns ``[]`` when the lock is free or its recorded holder
    is dead (nothing left to outwait). Every other live holder -- a foreign
    process, or a Kiro Crew gateway that did not acknowledge the shutdown
    (``_stop`` has already refused it) -- is refused through
    :func:`_refuse_lock_holder` with a ``denied`` event: the lock names the
    pid but never makes it safe to signal or to spawn against. An
    indeterminate probe (:class:`LockProbeError`) refuses to spawn with the
    existing indeterminate message: spawning against a lock whose holder
    cannot be established is the exact no-gateway outcome this guard exists
    to prevent.
    """
    try:
        holder = lock_holder(config_dir())
    except LockProbeError as exc:
        sel().log_api_access(
            caller="cli",
            operation="gateway_restart",
            outcome="denied",
            source="cli",
            resources=f"port={port} reason=lock_probe_indeterminate",
        )
        print(f"❌ {exc}. Not signalling anything and not starting a replacement.")
        sys.exit(1)
    if holder.pid is None or not holder.alive:
        return []
    # No argv check here. The holder is already named twice without it: a gateway answered the shutdown that carries this home's generation
    # secret, and the kernel says this pid holds this home's lock. argv would
    # only refuse a gateway whose spawn shape the patterns miss, and strand
    # the user with no gateway. The pid is only WAITED on, never signalled,
    # so dropping the check cannot widen what gets stopped. A holder that is
    # not really exiting just makes the wait time out and restart refuse.
    if shutdown_acknowledged:
        return [holder.pid]
    _refuse_lock_holder("gateway_restart", port, holder.pid)


def _parent_pid() -> int:
    """This process's parent pid; named so a test stands in for the real parent."""
    return os.getppid()


def _own_console_script() -> str | None:
    """Absolute path of the console script *this* CLI process was invoked as.

    Returns ``None`` unless ``sys.argv[0]`` is an existing executable file
    basenamed ``kirocrew``, or on Windows names one once ``.exe`` or, failing
    that, a ``PATHEXT`` extension is added.

    :func:`_spawn_detached_gateway` prefers this over ``shutil.which("kirocrew")``
    so a restart replaces the gateway with the *same* entry point that asked for
    the restart. ``which`` returns whatever ``kirocrew`` sits earliest on
    ``PATH``, which is not necessarily this one: a downstream edition composes
    this core behind its own ``[project.scripts]`` entry point of the same name,
    so an editable install of the stock core in another interpreter (mise, a
    stray venv) shadows it. Respawning that one starts a gateway with different
    composed providers than the one just stopped — a silent edition downgrade,
    from a command whose only job was to restart what was already running.

    A ``python -m kiro_crew restart`` has no such script and is started again as
    itself (:func:`_ran_as_module`). ``which`` remains the fallback for any other
    argv[0] (a frozen bundle, a launcher that rewrites argv).
    """
    argv0 = sys.argv[0] if sys.argv else ""
    if not argv0 or _basename_stem(argv0) != "kirocrew":
        return None
    path = Path(argv0)
    if platform_compat.IS_WINDOWS and path.is_absolute() and not path.is_file():
        exe = Path(resolved_command_casing(str(path.with_suffix(".exe"))))
        if exe.is_file():
            path = exe
    if not path.is_absolute() or (platform_compat.IS_WINDOWS and not path.is_file()):
        # argv[0] may be a bare name found on PATH ("kirocrew"), a relative
        # path, or on Windows an absolute path with no ``.exe`` beside it;
        # resolve it the way the shell did.
        # ``resolved_command_casing``: on Windows ``which`` spells the appended
        # extension as PATHEXT does (``kirocrew.EXE``), and a launcher shim that
        # dispatches on its own basename refuses that spelling.
        resolved = resolved_command_casing(shutil.which(argv0))
        if not resolved:
            return None
        # MUST be absolutized. ``shutil.which`` returns an argument that already
        # has a directory component *unchanged*, so ``.venv/bin/kirocrew``
        # (a `cd ~/checkout && .venv/bin/kirocrew restart` invocation) comes back
        # still relative. :func:`_spawn_detached_gateway` passes ``cwd=$HOME`` to
        # ``Popen``, which chdirs the child BEFORE exec, so a relative program
        # path would resolve under ``$HOME`` and raise ``FileNotFoundError`` —
        # after ``_stop()`` has already SIGTERMed the gateway, leaving nothing
        # running. ``absolute()`` and not ``resolve()``: prepending the cwd is the
        # whole fix, while following symlinks could exec under a different
        # basename than the one the user invoked.
        path = Path(resolved).absolute()
    if not path.is_file() or not os.access(path, os.X_OK):
        return None
    return str(path)


def _ran_as_module() -> bool:
    """Whether this CLI is ``python -m kiro_crew``, as the desktop app's own command is.

    Its interpreter names the install, so a restart needs no lookup on ``PATH``, where
    another Kiro Crew may come first.
    """
    import kiro_crew

    argv0 = sys.argv[0] if sys.argv else ""
    main = os.path.join(os.path.dirname(os.path.abspath(kiro_crew.__file__)), "__main__.py")
    return bool(argv0) and os.path.realpath(argv0) == os.path.realpath(main)


def _launcher_in_current_tree(bin_path: str) -> str:
    """*bin_path*, or the same-named launcher in the tree a restart now runs.

    The replacement gateway outlives this CLI, and an agent's ``kirocrew`` (the crew
    home's link, a run marker's launcher) names the tree its gateway runs, which an
    update has since superseded: the installer's fixed ``crew-venv`` on a first update,
    a versioned tree on later ones. Asks what the dashboard restart asks
    (:func:`~kiro_crew.platform.wheel_engine.respawn_executable`). Unchanged for any
    launcher outside the managed layout's trees and for a process those trees do not
    serve, the retired in-data-home venv included.
    """
    if not platform_compat.IS_POSIX or not os.path.isabs(bin_path):
        return bin_path
    # deferred: only a restart needs the update engine, so every other CLI
    # command keeps its import cost off its startup.
    from kiro_crew.platform import wheel_engine

    layout = wheel_engine.managed_venv_layout()
    if not (
        layout.is_managed_tree(Path(os.path.realpath(bin_path)).parent)
        and layout.is_managed_tree(Path(sys.executable).parent)
    ):
        return bin_path
    current = Path(wheel_engine.respawn_executable()).parent / Path(bin_path).name
    return str(current) if current.is_file() and os.access(current, os.X_OK) else bin_path


#: How much of a dead replacement's gateway.log a restart relays to the terminal.
#: A boot refusal (persistence preflight, signing-key preflight or its deadline, no
#: worker thread, a truncated key) writes its reason and repair steps in a handful of
#: lines just before the exit, so the tail is what carries the diagnosis.
_RESTART_LOG_RELAY_LINES = 20


_RESTART_LOG_RELAY_BYTES = 16 * 1024


_RESTART_LOG_RELAY_LINE_CHARS = 400


#: Where gateway.log stood before a spawn: ``(st_dev, st_ino, size)``, with
#: ``st_dev``/``st_ino`` ``None`` when there was no file yet.
_GatewayLogMark = tuple[int | None, int | None, int]


def _gateway_log_mark() -> _GatewayLogMark | None:
    """Record which file gateway.log is and how long it is, before a replacement spawns.

    The replacement rotates a non-empty gateway.log to gateway.log.prev once it holds
    the gateway lock (``cli_logging._start_gateway_log_after_lock``) and writes
    everything after that into a fresh file, so
    a size alone cannot say where its output starts: the identity says whether the file
    read later is still the one measured here. ``None`` when gateway.log cannot be
    stat'ed, which makes the relay print nothing rather than an older gateway's lines
    passed off as the replacement's.
    """
    try:
        st = (config_dir() / "gateway.log").stat()
    except FileNotFoundError:
        return (None, None, 0)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size)


def _read_log_tail(path: Path, start: int) -> tuple[bytes, bool]:
    """Return *path*'s bytes from *start*, at most the final relay cap, and whether cut."""
    with open(path, "rb") as fh:
        end = fh.seek(0, os.SEEK_END)
        if end <= start:
            return b"", False
        begin = max(start, end - _RESTART_LOG_RELAY_BYTES)
        fh.seek(begin)
        return fh.read(end - begin), begin > start


def _gateway_log_lines_since(mark: _GatewayLogMark | None) -> list[str]:
    """Return the last lines a dead replacement wrote to gateway.log after *mark*.

    When gateway.log is still the file *mark* measured, only the bytes past its size
    are read. When the replacement rotated it, its output is whatever it wrote to the
    old file before the rotation (now gateway.log.prev, read past the mark's size when
    that file is the one measured) followed by the whole fresh gateway.log. Nothing from
    an earlier gateway is shown. At most the final ``_RESTART_LOG_RELAY_BYTES`` are kept
    and the final ``_RESTART_LOG_RELAY_LINES`` non-blank lines returned. Each line is
    reduced to printable characters and capped, because log text can quote values
    another process chose and must not drive the operator's terminal. Any read error
    yields an empty list: the caller already points at ``kirocrew logs -f``.
    """
    if mark is None:
        return []
    dev, ino, size = mark
    log_file = config_dir() / "gateway.log"
    prev_log = log_file.with_suffix(".log.prev")

    def _same(path: Path) -> bool:
        if ino is None:
            return False
        try:
            st = path.stat()
        except OSError:
            return False
        return (st.st_dev, st.st_ino) == (dev, ino)

    segments: list[tuple[Path, int]]
    if _same(log_file):
        segments = [(log_file, size)]
    else:
        segments = [(prev_log, size)] if _same(prev_log) else []
        segments.append((log_file, 0))
    data = b""
    cut = False
    try:
        for path, start in segments:
            try:
                chunk, chunk_cut = _read_log_tail(path, start)
            except FileNotFoundError:
                continue
            if chunk_cut:
                data, cut = chunk, True
            else:
                data += chunk
    except OSError:
        return []
    if len(data) > _RESTART_LOG_RELAY_BYTES:
        data, cut = data[-_RESTART_LOG_RELAY_BYTES:], True
    lines = data.decode("utf-8", errors="replace").splitlines()
    if cut and lines:
        lines = lines[1:]  # the first line was cut mid-way by the byte cap
    safe = [
        "".join(ch for ch in line if ch.isprintable())[:_RESTART_LOG_RELAY_LINE_CHARS]
        for line in lines
    ]
    return [line for line in safe if line.strip()][-_RESTART_LOG_RELAY_LINES:]


def _spawn_detached_gateway(
    port: int | None = None, *, flags: Sequence[str] = ()
) -> subprocess.Popen[bytes]:
    """Spawn a detached ``kirocrew gateway`` so the calling shell returns.

    Used by :func:`_restart` when no platform service is active. The
    new process:

    - Detaches via ``start_new_session=True`` (own session + process
      group), so closing the calling terminal does not SIGHUP it.
    - Drops stdin to ``/dev/null`` and redirects stdout/stderr to
      ``~/.kiro/crew/gateway.log`` (same file the existing ``logs``
      command tails for foreground gateways), so the user has one
      place to look regardless of how the gateway was started.
    - Resolves the console script this CLI was invoked as
      (:func:`_own_console_script`) first, so a restart respawns the
      *same* ``kirocrew`` rather than whichever one happens to sit
      earliest on ``PATH``. A CLI run as ``python -m kiro_crew`` (the
      desktop app's own command) is started again the same way. Then
      ``shutil.which("kirocrew")``, falling back to
      ``sys.executable -m kiro_crew``.
    - Closes all inherited file descriptors so it does not pin sockets
      or pipes from the parent CLI process.
    - Binds *port* when given (``--port N``) and repeats *flags*, the ones the
      old gateway was started with (``cli_restart_headless.live_gateway_flags``).

    Passing *port* is what keeps a restart coherent. The caller has already
    resolved a port, stopped the gateway on it, and will poll *that* port for
    readiness — but the child re-resolves independently, and its resolution
    order has no access to the parent's. Once ``resolve_client_port`` can
    discover a port from a run-marker (or once the marker is cleared by the
    stop we just performed), parent and child can disagree: the replacement
    would bind 5476 while the parent polls 6776 and prints a 6776 URL. Naming
    the port explicitly removes the disagreement by construction.

    Returns the ``Popen`` handle, not just the pid: the caller must be able to
    ask whether the replacement is still alive before it reports success, and
    only the handle yields the child's **exit status** when it is not. A
    replacement refused by the ``KIROCREW_HOME`` ownership guard exits 1 within
    milliseconds, and that status is the whole diagnosis.
    """
    # Function-local: a module-level name here would be served by the cli_server facade.
    from kiro_crew.config.loader import env_without_workspace_fallback

    log_path = config_dir() / "gateway.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # Open in append mode so successive restarts accumulate history in
    # one log file. The fd is owned by the child after Popen returns.
    # Created 0600, like every file in the data home (owner_only_files). On
    # Windows the child's stdout/stderr is an append-only handle, so its writes
    # and the other processes' records on gateway.log never land on each other.
    # It shares delete too: the child holds it as fds 1 and 2 for its whole run,
    # and without that Windows refuses every rename of the gateway's own rollover.
    from kiro_crew.owner_only_files import open_append_only

    log_fh = open_append_only(log_path, "a", encoding="utf-8", share_delete=True)
    if log_fh is None:
        log_fh = open(log_path, "a", encoding="utf-8", opener=owner_only_opener)  # noqa: SIM115

    # The PATH fallback goes through ``resolved_command_casing`` for the same
    # reason as in ``_own_console_script``: a ``kirocrew.EXE`` spelling makes a
    # Windows launcher shim exit at once, after the old gateway was stopped.
    bin_path = _own_console_script()
    python: str | None = None
    if bin_path is None and _ran_as_module():
        # deferred: only a restart needs the update engine (_launcher_in_current_tree).
        from kiro_crew.platform import wheel_engine

        python = wheel_engine.respawn_executable()
    elif bin_path is None:
        bin_path = resolved_command_casing(shutil.which("kirocrew"))
    if bin_path:
        bin_path = _launcher_in_current_tree(bin_path)
    if bin_path:
        argv: list[str] = [bin_path, "gateway"]
    else:
        # Run the module directly: this CLI ran that way, or no script is on
        # PATH (e.g. running from an unactivated checkout). ``-P`` because this
        # child is spawned with ``cwd=Path.home()`` below and ``-m`` would put
        # that directory first on sys.path, ahead of the standard library --
        # the launch shape under which a stray ``~/concurrent/`` replaced the
        # stdlib package in the field.
        argv = platform_compat.isolated_python_argv(
            "-P", "-m", "kiro_crew", "gateway", executable=python
        )
    if port is not None:
        argv += ["--port", str(int(port))]
    argv += flags

    # Detach so closing the calling terminal doesn't take the gateway with it.
    # Pass both flags explicitly (NOT **dict unpack — that breaks mypy's Popen
    # overload resolution on the build fleet). POSIX: start_new_session=True (own
    # session/group, immune to SIGHUP); creationflags resolves to 0 (no-op).
    # Windows: there is no setsid (start_new_session is silently ignored), so
    # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP gives the child its own process
    # group that survives the parent and a hidden console of its own, which its
    # console children inherit instead of each opening a visible window. The
    # flags come from platform_compat (getattr) so referencing them doesn't fail
    # mypy's [attr-defined] check on Linux where subprocess.* lacks them.
    proc = subprocess.Popen(  # noqa: S603 — argv from trusted sources
        argv,
        stdin=subprocess.DEVNULL,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        close_fds=True,
        cwd=str(Path.home()),
        env=env_without_workspace_fallback(os.environ),
        start_new_session=platform_compat.IS_POSIX,
        creationflags=(
            platform_compat._SUBPROCESS_NO_WINDOW | platform_compat.CREATE_NEW_PROCESS_GROUP
        ),
    )
    return proc


_RESTART_TOKEN_TTL = "20h"


_RESTART_TOKEN_WAIT = 15  # seconds to wait for a token after restart


# Seconds the fork path waits for the replacement gateway to become ready. A
# loaded install (many agent files and MCP servers to wrap at boot) routinely
# needs 25-35s, so the default carries margin; KIROCREW_RESTART_READY_TIMEOUT
# overrides it within the clamp. An early death still returns at once, so the
# margin costs nothing on a refused startup.
_RESTART_READY_TIMEOUT_DEFAULT = 60


_RESTART_READY_TIMEOUT_MIN = 15


_RESTART_READY_TIMEOUT_MAX = 180


# Elapsed seconds after which the readiness wait prints one "still starting"
# line on its next check.
_RESTART_READY_SOFT_CHECKPOINT = 15


def _resolve_restart_ready_timeout() -> int:
    """Readiness deadline from ``KIROCREW_RESTART_READY_TIMEOUT``, clamped.

    Read each time the fork path runs, not at import. Unset, non-numeric, non-finite,
    zero or negative values fall back to :data:`_RESTART_READY_TIMEOUT_DEFAULT`;
    fractional values are rounded UP to whole seconds (so the wait is never
    shorter than what was asked for), and the result is clamped to
    ``[_RESTART_READY_TIMEOUT_MIN, _RESTART_READY_TIMEOUT_MAX]`` so a typo
    cannot make restart fail instantly or hang for an unbounded time.
    """
    raw = os.environ.get("KIROCREW_RESTART_READY_TIMEOUT", "")
    if not raw.strip():
        return _RESTART_READY_TIMEOUT_DEFAULT
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0:
        _warn_restart_ready_override(
            raw, _RESTART_READY_TIMEOUT_DEFAULT, "is not a positive number"
        )
        return _RESTART_READY_TIMEOUT_DEFAULT
    requested = math.ceil(value)
    resolved = max(_RESTART_READY_TIMEOUT_MIN, min(_RESTART_READY_TIMEOUT_MAX, requested))
    if resolved != requested:
        _warn_restart_ready_override(
            raw,
            resolved,
            f"is outside {_RESTART_READY_TIMEOUT_MIN}..{_RESTART_READY_TIMEOUT_MAX}s",
        )
    return resolved


def _warn_restart_ready_override(raw: str, used: int, problem: str) -> None:
    print(
        f"⚠️  KIROCREW_RESTART_READY_TIMEOUT={raw!r} {problem}; using {used}s.",
        file=sys.stderr,
        flush=True,
    )


def _print_applying_update(wait_secs: float) -> None:
    print(
        "⏳ The new gateway is applying an update before it serves; "
        f"waiting up to {int(wait_secs // 60)} minutes.",
        flush=True,
    )


def _print_still_starting(elapsed: float) -> None:
    print(f"⏳ Still starting ({int(elapsed)}s elapsed), continuing to wait...", flush=True)


# Gap between readiness probes while waiting for the replacement gateway. Short
# enough that a fast boot is reported promptly, long enough not to hammer the
# starting gateway's event loop while it restores sessions.
_RESTART_READY_POLL_INTERVAL = 0.5


# Seconds to wait for the incumbent gateway to exit before spawning its
# replacement. Generous because a graceful shutdown reaps MCP servers and
# kiro-cli children; the wait ends as soon as the pids are gone, so the common
# case costs a fraction of a second.
_RESTART_STOP_TIMEOUT = 30.0

# Verdicts returned by :func:`_wait_gateway_ready`. The failure modes are kept
# apart because they need different operator action: a replacement that DIED is
# a refused/broken startup (read the log), one that never became READY is still
# running and may simply be slow, and an UNCONFIRMED one leaves a port answering
# ``/api/ready`` that the run marker does not tie to the replacement, where a
# re-run would stop a gateway that may be serving.
_READY_OK = "ready"


_READY_DIED = "died"

#: The replacement handed a verified desktop update to the installer helper.
_READY_HANDED_OFF = "handed_off"


_READY_TIMEOUT = "timeout"


_READY_UNCONFIRMED = "unconfirmed"


def _probe_gateway_ready(port: int, timeout: int = 3, *, timed_out: int = 0) -> int:
    """HTTP status of ``GET /api/ready`` on the loopback gateway, ``0`` if unreachable.

    Same contract as :func:`kiro_crew.pod.runtime.health` (the status code, or
    ``0`` when the connection itself fails) but pointed at ``/api/ready`` rather
    than ``/api/health``. That choice is the point of the probe: liveness only
    proves a socket is bound, whereas readiness returns 503 until
    ``DashboardState.ready`` is published *and* 503 again the moment shutdown is
    requested — exactly the difference between "something answers this port" and
    "the new gateway is serving". Both paths are in ``origin.PROBE_PATHS`` and
    need no auth, so this hands no secret to whatever answers.

    Every failure mode collapses to ``0`` (unreachable), including a listener
    that answers the TCP handshake but does not speak HTTP. That case raises
    ``http.client.HTTPException`` (``BadStatusLine`` and friends), which is NOT
    an ``OSError`` or a ``URLError``, so it has to be caught explicitly -- and it
    is exactly the case this probe exists to survive: a wedged fork holding the
    port is the reason restart is being run at all, and it must produce a
    "not ready" verdict, never an uncaught traceback out of the CLI.

    A probe that ran out of *timeout* returns *timed_out*: by
    ``loopback_http.deadline_expired`` (a read timeout, or a connect timeout
    inside ``URLError``) a gateway is listening and has not answered yet. The
    default ``0`` keeps the restart callers reading it as unreachable;
    ``kirocrew resume`` passes its own value, since ``0`` ends its wait at once.
    """
    url = f"http://{loopback_url_host(port)}:{port}/api/ready"
    try:
        # Loopback-only probe to our own gateway; the URL is
        # internally derived (never attacker-supplied), so the dynamic-URL SSRF
        # audit rule is a false positive here.
        with loopback_urlopen(url, timeout=timeout) as resp:  # nosemgrep
            return int(resp.status)
    except urllib.error.HTTPError as e:
        return int(e.code)
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        # Imported in-function: a module-scope import would surface on the
        # ``cli_server`` star-import facade.
        from kiro_crew.loopback_http import deadline_expired

        return timed_out if deadline_expired(e) else 0


def _replacement_is_serving(port: int, prior_pid: int | None) -> bool:
    """True when the gateway now answering *port* is NOT the pre-restart one.

    A bare port probe cannot tell a replacement from the incumbent — the old
    gateway keeps answering until its socket closes, so a 200 taken during the
    handover would report success for the process we just asked to die. The
    discriminator is the run-marker pid: every dashboard-serving gateway records
    its own pid in ``run/gateway-<port>.pid`` while wiring the dashboard, i.e.
    *before* it publishes readiness, so a ready gateway's marker always names the
    process that is serving. Waiting for that identity to CHANGE (rather than for
    any 200) mirrors the ``_gateway_start_id`` handshake in the dev-fleet app.

    On POSIX with a working listener lookup the marker claim is additionally
    checked against reality via :func:`_gateway_owns_port` (recorded pid holds
    the port, owned by us, looks like a gateway). That check denies outright on
    Windows — and on any POSIX host without ``lsof``/``netstat`` it cannot
    succeed either — so it is only applied where it can pass; elsewhere the
    marker comparison alone stands, which keeps restart from reporting a false
    failure on those hosts.

    **No marker means not proven, never proven.** An absent marker is the state
    the handover itself produces: ``clear_marker`` runs on graceful shutdown
    BEFORE the outgoing gateway's ``_shutdown()``, so there is a window in which
    the old gateway has erased its marker and its socket still answers. Treating
    that as "the replacement is serving" would report the outgoing gateway's 200
    as the new one's — precisely the confusion this function exists to prevent —
    and on a host without a listener lookup nothing downstream would catch it.
    So an unreadable marker returns ``False``: the caller keeps polling until a
    marker appears or the deadline passes. The cost is a gateway whose marker
    write failed (the write is best-effort, wrapped in ``except Exception``)
    being reported as unconfirmed while it is in fact serving. That is the right
    way to be wrong here — an unconfirmed report leaves a working gateway and an
    accurate ``kirocrew token``, whereas a false success leaves the operator
    believing a dead replacement is up.
    """
    recorded = run_marker.read_pid(port)
    if recorded is None:
        return False
    if prior_pid is not None and recorded == prior_pid:
        return False
    if platform_compat.IS_POSIX and platform_compat.listening_pid_tool_available():
        return _gateway_owns_port(port)
    return True


def _wait_gateway_ready(
    proc: subprocess.Popen[bytes],
    port: int,
    prior_pid: int | None,
    timeout: float,
) -> tuple[str, int | None]:
    """Poll until the spawned gateway actually serves *port*, or fail.

    Returns ``(_READY_OK, None)`` once the replacement answers ``/api/ready``,
    ``(_READY_DIED, exit_status)`` as soon as the child has exited, or, when the
    deadline passes with it still up, ``(_READY_UNCONFIRMED, None)`` if the last
    probe got a 200 that :func:`_replacement_is_serving` could not attribute to
    the replacement and ``(_READY_TIMEOUT, None)`` otherwise. After a Windows zero
    exit (below) those two carry ``0`` instead of ``None``.

    Two details earn their keep:

    * **Early death short-circuits the wait.** A replacement refused by the
      ``KIROCREW_HOME`` ownership guard exits within milliseconds; polling the
      port for the full timeout would turn a instantly-knowable failure into a
      full-deadline stall with a worse message. ``proc.poll()`` is used rather than a pid
      liveness probe because we are the child's parent, so it both detects the
      exit and yields the status the operator needs. (Same shape as ``pod``'s
      ``_wait_healthy`` bailing out on a dead unit instead of burning the wait.)
      On Windows a zero status is not a death: a boot-time update apply re-execs,
      and Windows ``os.execv`` ends the waited process with 0 while a successor
      starts, so the wait keeps probing the port (:func:`_poll_until_serving`).
    * **A zero timeout still probes once.** The deadline is checked *after* the
      probe, so a collapsed timeout reports what is actually there instead of a
      reflexive failure.
    * **The child is re-polled before the timeout verdict.** A replacement that
      exits DURING the last probe would otherwise be reported as "still running
      but not ready", sending the operator to look for a live process that no
      longer exists. The extra poll costs nothing and makes the two verdicts
      mutually exclusive in fact, not just by intention.

    One "still starting" line is printed on the first check after
    :data:`_RESTART_READY_SOFT_CHECKPOINT` seconds, if the deadline is still
    ahead, so a slow boot does not look hung. The loop itself, the checkpoint
    line and the boot-time update-apply extension are :func:`_poll_until_serving`,
    which the in-place restart waits on too; this waiter adds the probe and the
    child's exit status.
    """
    # The verdict between UNCONFIRMED and TIMEOUT is the last probe's answer.
    answered = False

    def serving() -> bool:
        nonlocal answered
        answered = _probe_gateway_ready(port) == 200
        return answered and _replacement_is_serving(port, prior_pid)

    outcome, exit_status, _waited = _poll_until_serving(
        serving,
        budget=timeout,
        extension=timeout,
        apply_pid=lambda: proc.pid,
        exited=proc.poll,
    )
    if outcome == _POLL_EXITED:
        return _READY_DIED, exit_status
    if outcome == _POLL_HANDED_OFF:
        return _READY_HANDED_OFF, None
    if outcome == _POLL_SERVED:
        return _READY_OK, None
    return (_READY_UNCONFIRMED if answered else _READY_TIMEOUT), exit_status


#: Outcomes of :func:`_poll_until_serving`.
_POLL_SERVED = "served"
_POLL_EXITED = "exited"
#: The replacement verified an update and handed its install to a helper.
_POLL_HANDED_OFF = "handed_off"
_POLL_EXPIRED = "expired"


def _poll_until_serving(
    serving: Callable[[], bool],
    *,
    budget: float,
    extension: float,
    apply_pid: Callable[[], int | None],
    exited: Callable[[], int | None] | None = None,
) -> _PollResult:
    """The one readiness poll both restart paths wait on.

    Each pass asks *exited* first (a status ends the wait as :data:`_POLL_EXITED`),
    then *serving* (``True`` ends it as :data:`_POLL_SERVED`). The deadline is
    checked only after that, so a zero *budget* still asks once. At the deadline
    *exited* is asked again, so a child that died during the last probe is not
    reported as still running. On Windows a zero status is not an exit: Windows
    implements ``os.execv`` by starting a successor and ending the caller with 0,
    which is what a boot-time update apply's re-exec looks like, so the wait stops
    asking *exited* and keeps probing until the deadline. POSIX ``execv`` keeps the
    pid, and a non-zero status is a death on every platform. The cost: a Windows
    replacement that exits 0 with no successor is reported at the deadline as not
    ready rather than at once. One "still starting" line is printed on the first
    pass after :data:`_RESTART_READY_SOFT_CHECKPOINT` seconds while the deadline
    is still ahead.

    A boot-time update apply binds nothing, so a long one reads as a hang. While
    the process *apply_pid* names reports applying, the deadline moves to the end
    of the apply bound plus *extension* (the readiness window that follows it),
    with one line saying so. An apply seen earlier in this wait that has ended keeps
    that window, counted from when it was last seen. The clock and the sleep are this
    module's ``time``, read at call time, so a test that drives it through the facade
    drives both waiters.
    """
    start = time.monotonic()
    started_wall = update_next_start.wall_clock()
    deadline = start + budget
    checkpoint = start + _RESTART_READY_SOFT_CHECKPOINT
    checkpoint_printed = False
    applying_printed = False
    applied_at: float | None = None
    exec_hands_off = platform_compat.IS_WINDOWS
    exec_status: int | None = None
    while True:
        if exited is not None:
            status = exited()
            if status is not None:
                if update_next_start.handed_off(apply_pid(), since=started_wall):
                    # A Windows desktop install: the replacement handed the
                    # installer to a helper and exited. The helper waits for
                    # every process running from the install, this one included,
                    # so this waiter must end rather than wait for the port.
                    return _POLL_HANDED_OFF, None, 0
                if status != 0 or not exec_hands_off:
                    return _POLL_EXITED, status, 0
                exited, exec_status = None, status
        if serving():
            return _POLL_SERVED, None, 0
        now = time.monotonic()
        if not checkpoint_printed and checkpoint <= now < deadline:
            _print_still_starting(now - start)
            checkpoint_printed = True
        # By pid, or by a record written since this wait began: a replacement
        # started through a launcher shim has a pid of its own.
        pid = apply_pid()
        applying = update_next_start.applying_started(pid) if pid is not None else None
        if applying is None:
            applying = update_next_start.applying_started(None, since=started_wall)
        if applying is not None:
            applied_at = now
        if now >= deadline:
            if exited is not None:
                status = exited()
                if status is not None:
                    if update_next_start.handed_off(apply_pid(), since=started_wall):
                        return _POLL_HANDED_OFF, None, 0
                    if status != 0 or not exec_hands_off:
                        return _POLL_EXITED, status, 0
                    exited, exec_status = None, status
            if applying is not None:
                left = max(0.0, update_next_start.APPLY_BOUND_SECS - (time.time() - applying))
                extended = now + left + extension
                if extended > deadline:
                    if not applying_printed:
                        _print_applying_update(extended - now)
                        applying_printed = True
                    deadline = extended
                    time.sleep(_RESTART_READY_POLL_INTERVAL)
                    continue
            elif applied_at is not None and now < applied_at + extension:
                deadline = applied_at + extension
                time.sleep(_RESTART_READY_POLL_INTERVAL)
                continue
            # The seconds waited: a slow last pass ends the wait past the deadline.
            return _POLL_EXPIRED, exec_status, int(now - start)
        time.sleep(_RESTART_READY_POLL_INTERVAL)


def _desktop_update_log() -> str:
    from kiro_crew.platform.desktop_installer_update import helper_log_path

    return helper_log_path()


def _died_replacement_message(pid: int, exit_status: int | None, port: int) -> str:
    """What ``restart`` prints when the replacement gateway exited at once.

    It claims nothing is serving *port* only after a probe gets no HTTP answer.
    An HTTP answer does not identify the listener as a gateway, so the message
    names only the answering port. A replacement refused because another process
    still owns the config dir can leave that owner's gateway answering; "nothing
    is serving" would send the operator to debug a dashboard that is up.
    The owner is named only when the lock names one.
    """
    logs = "   To see why it exited, run: kirocrew logs -f"
    if _probe_gateway_ready(port) == 0:
        return (
            f"❌ Replacement gateway (pid {pid}) died immediately "
            f"(exit status {exit_status}). Nothing is serving port {port}.\n"
            f"   A replacement that exits at once is usually refused startup — "
            f"another process still owning {config_dir()}, or a broken config.\n"
            f"{logs}"
        )
    owner = ""
    found = _config_dir_owner(port)
    if found is not None:
        holder_pid, from_desktop = found
        if from_desktop:
            owner = (
                f"   The Kiro Crew desktop app (pid {holder_pid}) owns {config_dir()}, "
                f"so the replacement was refused. Restart it from the app.\n"
            )
        else:
            owner = (
                f"   pid {holder_pid} still owns {config_dir()}, "
                f"so the replacement was refused.\n"
            )
    return (
        f"❌ Replacement gateway (pid {pid}) exited at once "
        f"(exit status {exit_status}). Port {port} still answers HTTP.\n"
        f"{owner}{logs}"
    )


def _signing_key_refusal_lines() -> list[str]:
    """Repair steps to print when a gateway that just failed to start sits on a truncated key.

    The gateway's own refusal (``kiro_crew.signing_key_preflight``) prints these
    steps to its stderr, which a detached or service-managed gateway sends to a log
    the person running ``kirocrew restart`` has not opened. Repeating them here puts
    the fix in the terminal that asked for the restart.

    Same read-only ``lstat`` look ``kirocrew doctor`` takes, with the same sandbox
    evidence and the same ``open_is_denied`` guard, so a sandbox mask over a
    healthy key never gets the file-removing steps. Any
    error answers ``[]``: this only adds a hint to a failure already reported.
    """
    try:
        from kiro_crew import sandbox
        from kiro_crew.dashboard import token_secret
        from kiro_crew.service.common import restart_command_hint

        # Same two bits doctor and the boot preflight pass: a foreign macOS
        # Seatbelt sandbox can leave the real key readable, so the open-refusal
        # cross-check applies only when that verdict is the sole signal.
        confined = sandbox.agent_confinement_evidence() is not None
        state, key_path = token_secret.signing_key_health(
            confined=confined,
            require_denied_open=confined and not sandbox.agent_confinement_is_kirocrew_own(),
        )
        # A short key this process cannot open may be the sandbox's mode-0 mask
        # over a healthy key; doctor withholds the removal steps there too.
        if state != "short" or token_secret.open_is_denied(key_path):
            return []
        steps = token_secret.signing_key_remedy(key_path, restart_command_hint())
    except Exception:  # noqa: BLE001 - a hint on an already-reported failure
        return []
    return [
        f"   The token signing key at {key_path} is shorter than 32 bytes, so the "
        "gateway refuses to start. Repair it by hand:",
        *(f"     {step}" for step in steps),
    ]


def _print_token_url(port: int) -> None:
    """Wait for the gateway to come up, then print a fresh token URL.

    Only to a terminal (``dashboard.urls.login_link_may_print``). Any other stdout is
    a log something keeps: Dev Fleet's detached restart appends this command's output
    to ``gateway.log``, where a reader could redeem the link for a dashboard session.
    That run mints nothing and names ``kirocrew token`` instead.
    """
    from kiro_crew.dashboard.urls import login_link_may_print, printed_link_host

    if not login_link_may_print():
        print("\n🔑 Sign in: run kirocrew token for a sign-in link")
        return
    deadline = time.monotonic() + _RESTART_TOKEN_WAIT
    while time.monotonic() < deadline:
        try:
            secret = read_local_secret(port, dial_host=loopback_dial_host(port))
            if not secret:
                time.sleep(_RESTART_READY_POLL_INTERVAL)
                continue
            # /api/token/local MINTS owner tokens, so the request below goes out
            # over a transport that authenticates the CONNECTED PEER of the
            # actual send connection (see _owner_verified_secret_urlopen): the
            # unix socket kernel-verifies the peer at connect time (SO_PEERCRED +
            # recorded gateway), and where there is no unix socket -- native
            # Windows or a socket-degraded POSIX host -- the send goes over
            # loopback TCP whose connected-peer verdict proves the far end is
            # this install's recorded gateway. A TCP-only gateway whose
            # run-marker write has not landed yet while the port already serves
            # yields a transient MISMATCH during the restart window -- exactly
            # the transient this loop absorbs -- so a peer refusal (not an
            # OSError) is caught by the loop's except below and falls into the
            # non-fatal fallback. No pre-send gate is needed here; the live
            # connected-peer verdict is the single authority.
            url = (
                f"http://{loopback_url_host(port)}:{port}/api/token/local?ttl={_RESTART_TOKEN_TTL}"
            )
            req = urllib.request.Request(url, headers={"X-Local-Secret": secret})
            with _owner_verified_secret_urlopen(
                req, port, timeout=3, operation="gateway_token"
            ) as resp:
                data = json.loads(resp.read())
                token = data.get("token", "")
            if token:
                # Print the canonical loopback host (kirocrew.localhost when it
                # resolves, else localhost) — same host the gateway auto-opens —
                # so the post-restart URL doesn't land the browser on a different
                # origin and split the SPA's per-origin localStorage settings.
                # (The /api/token/local call above stays localhost: it's a loopback
                # API request, not a browser URL.) While the gateway cannot hold
                # the other loopback family, the link names the literal it holds
                # (printed_link_host).
                host = printed_link_host(resolve_dashboard_host(local_only=True), port)
                print(f"\n🔑 http://{host}:{port}?token={token}")
                origin = dashboard_origin(KiroCrewConfig.load().dashboard.url)
                if origin and "localhost" not in origin:
                    print(f"   {origin}/?token={token}")
                return
        except (_GatewayPeerRefused, OSError, urllib.error.URLError, FileNotFoundError, ValueError):
            # _GatewayPeerRefused is not an OSError, so it must be named here or
            # it escapes this retry loop. A TCP-only gateway whose best-effort
            # run-marker write has not landed yet while the port already serves
            # yields a MISMATCH verdict during the restart window -- exactly the
            # transient this loop exists to absorb -- so a peer refusal falls into
            # the non-fatal fallback below like any other transport failure.
            pass
        time.sleep(1)
    # Non-fatal — gateway might just be slow to start
    print("\n⚠️  Could not generate token (gateway still starting?). Run: kirocrew token")


def _print_running_cron_runs() -> None:
    """Name each cron run in flight, which a restart cuts short, and whether its job runs again.

    The gateway's stop cancels every cron run and files it ``cancelled``, and
    nothing retries that run. Whether the JOB runs again is its stored schedule's
    answer (``job_schedules_from_disk``), so each job gets its own line:

    * a ``delete_after_run`` job (what ``cron add --at`` makes) may be removed or
      kept, depending on how far its run got: consumed by the result merge when the
      run had started, auto-paused when it had already failed, kept when the stop
      cut it before ``_execute``; the marker alone does not say which, so the line
      sends the operator to Schedule and the run history before scheduling it again;
    * a one-shot that keeps its row is left enabled (the stop never reaches the
      one-shot park), so it runs at its set time, at once when the gateway is back
      if that time has passed;
    * a recurring job runs again at its next scheduled time, and on a cron
      expression at once when the gateway is back within the minute that run was
      due (its ``last_run_ts`` stays the previous run's);
    * a paused job, and one the read cannot classify (no row, an unreadable
      store), is named with no promise about a next run.

    So the operator is told which runs a restart interrupts before anything is
    signalled. The line says what a restart does, never that this one goes ahead:
    a refusal can still follow it (the service manager's, a service alias, the
    desktop app's), and then nothing was signalled. The source is the in-flight
    marker a run writes before ``_execute`` (``cron_inflight``), kept to
    markers whose writer is alive here: one a crashed gateway left names no run
    that is still going. A run still in its jitter wait has started nothing, and
    ``read_markers`` leaves its marker out. Best-effort: nothing readable prints nothing.
    """
    from kiro_crew import cron_inflight

    try:
        live = [m for m in cron_inflight.read_markers(config_dir()) if m.owner_alive() is True]
        if not live:
            return
        try:
            from kiro_crew.cron_service.readers import job_schedules_from_disk

            schedules = job_schedules_from_disk()
        except Exception:  # noqa: BLE001 - an unread store names each run with no promise
            schedules = {}
        runs: list[str] = []
        after: dict[str, str] = {}
        for m in live:
            label = _terminal_safe_name(m.name) or _terminal_safe_name(m.job_id)
            since = time.strftime("%H:%M UTC", time.gmtime(m.started_at))
            runs.append(f"{label} (since {since})")
            stored = schedules.get(m.job_id)
            if stored is None or m.job_id in after:
                continue
            if stored.delete_after_run:
                outlook = (
                    "may be removed or kept, depending on how far its run got; check Schedule "
                    "and its run history before scheduling it again."
                )
            elif not stored.enabled:
                continue
            elif stored.kind == "at":
                outlook = (
                    "runs again at its set time, or at once when the gateway is back if that "
                    "time has passed."
                )
            elif stored.kind == "every":
                outlook = "runs again at its next scheduled time."
            elif stored.kind == "cron":
                outlook = (
                    "runs again at its next scheduled time, or at once if the gateway is back "
                    "within the minute that run was due."
                )
            else:
                continue
            after[m.job_id] = f"   - {label} {outlook}"
    except Exception:  # noqa: BLE001 - a notice ahead of the restart must not stop it
        return
    lines = [f"⚠️  A restart interrupts the cron job(s) running now: {', '.join(runs)}."]
    if after:
        lines.append("   An interrupted run is recorded as cancelled, and after the restart:")
        lines.extend(after.values())
    else:
        lines.append("   An interrupted run is recorded as cancelled.")
    print("\n".join(lines))


# How `kirocrew restart` labels the remedy for each kind of failed scope restart
# (the command itself comes from the report), and the word the SEL audit row
# carries for it: `reason=service_restart_denied` is the refusal the privileged
# path has always recorded; the other two are new kinds, not new spellings.
_RESTART_REMEDY_LABEL = {
    RESTART_REFUSED: "Run the restart yourself",
    RESTART_NOT_UP: "Read why it exits",
    RESTART_UNCONFIRMED: "Check its state",
}


_RESTART_AUDIT_KIND = {
    RESTART_REFUSED: "denied",
    RESTART_NOT_UP: "not_up",
    RESTART_UNCONFIRMED: "unconfirmed",
}


_now = time.time


def _print_resume_hint(started: float, cli_port: int | None, port: int) -> None:
    """Say what happens to the chats this restart's stop cut. Never resumes them.

    After an update the new gateway resumes them by itself, and this says so; on the
    same build nothing does, and this names ``kirocrew resume``.

    Only a record written at or after *started* is this restart's: a crash, or a
    restart with no gateway running, runs no graceful stop, and an older record
    names another stop's chats. On a coarse-mtime filesystem that can drop a
    real hint; on a local filesystem it cannot print a wrong one.
    """
    from kiro_crew.dashboard.restart_resume import last_stop_record, last_stop_was_another_build

    try:
        record = last_stop_record()
        updated = record is not None and last_stop_was_another_build()
    except OSError:
        return
    if record is None or record[0] < started or not record[1]:
        return
    command = "kirocrew resume" if cli_port is None else f"kirocrew resume --port {port}"
    cut = f"   {len(record[1])} chat(s) were cut by the stop."
    if updated:
        print(f"{cut} After an update they resume by themselves.")
        print(f"   If one does not, run: {command}")
        return
    print(f"{cut} To resume them, run: {command}")


def _restart(cli_port: int | None = None) -> None:
    """Restart a running Kiro Crew gateway.

    Service-aware, mirroring :func:`_stop`:

    1. If a systemd/launchd service is active AND the caller did not
       explicitly request a specific port, ask the platform to restart
       it (``systemctl restart`` / ``launchctl kickstart -k``). When that
       restart was attempted and did not take everywhere, fail loudly with one
       line per scope: a scope that restarted reads ``restarted``, and a scope
       that did not names the remedy for its kind: the manager REFUSED the verb
       (system-scope unit, unprivileged caller / polkit denial) → the restart
       command for THAT scope to run by hand; the manager ran it and the unit
       is NOT UP (``activating (auto-restart)``, ``failed``) → that scope's
       journal; the manager stopped answering → ``kirocrew service status``.
       The headline never says the gateway was not restarted when a scope's
       was — with a unit in both scopes, the working per-user gateway restarts
       while the stale system unit beside it does not.
       An attempted restart never falls through to the listener path, which
       cannot see a service gateway bound to a unix socket, would misreport the
       outcome, and would spawn an unmanaged gateway beside an installed unit.
       An installed service that is stopped, with no gateway running, is refused.
    2. Otherwise, on POSIX, ask the foreground gateway to restart itself in
       place (:mod:`kiro_crew.cli_restart_in_place`). The gateway decides: a
       supervised one re-execs with the same pid, so its supervisor keeps its
       child, and this waits for the new generation to serve. Every other
       gateway refuses, and a gateway that refuses or cannot answer falls
       through to the next step without a word (a 409 prints its reason); one
       that accepted and does not come back is reported, never replaced.
    3. Otherwise, SIGTERM the foreground gateway via the existing
       lsof+SIGTERM path used by ``kirocrew stop``, then spawn a
       detached replacement and **verify it is serving** before reporting
       success: a spawn only proves a pid was created, so the replacement is
       polled on ``/api/ready`` until it answers. If it dies or never becomes
       ready the command prints why and exits non-zero rather than claiming a
       gateway that is not there.

    When ``cli_port is not None`` (user passed ``--port N``), branch (1) is
    bypassed: the systemd unit name is not bound to a specific port, so
    short-circuiting through it would target the wrong gateway.

    After either path succeeds it names ``kirocrew resume`` when the
    gateway's stop during this restart recorded cut chats (:func:`_print_resume_hint`).
    It resumes nothing itself: a stop may have been the way to end those
    turns, so resuming them is the operator's call.
    """
    # The start this waits for may install an armed update, which can remove the folder
    # this command runs from. So what it needs from that folder afterwards is read here.
    from kiro_crew import port_resolution, sock_diag  # noqa: F401
    from kiro_crew.cli_restart_headless import live_gateway_flags
    from kiro_crew.cli_restart_in_place import restart_in_place
    from kiro_crew.dashboard import restart_resume, urls  # noqa: F401
    from kiro_crew.dashboard.headless import print_client_access

    port_resolution._gateway_module_roots()  # kept for the life of this process

    port = resolve_client_port(cli_port)
    started = _now()
    # Before either path signals or refuses anything: both stop the gateway's cron
    # runs, and the line stays true when a refusal below follows it.
    _print_running_cron_runs()
    if cli_port is None:
        report = service_controller.restart_service()
        if report:
            sel().log_api_access(
                caller="cli",
                operation="gateway_restart",
                outcome="allowed",
                source="cli",
                resources=f"port={port} via=service",
            )
            print("✅ Restarted kirocrew service.")
            # The line printed follows the start command the manager has
            # loaded. One that cannot be read is said to be unknown.
            headless = service_controller.restarted_headless(report)
            if headless is None:
                print(f"   mode: {service_controller.MODE_UNKNOWN}")
            if headless:
                print_client_access(port)
            else:
                _print_token_url(port)
            _print_resume_hint(started, cli_port, port)
            return
        if report.attempted or service_controller.is_service_active():
            # A managed unit was there and the restart did not take. An ATTEMPTED
            # restart never falls through, whatever the unit reads now: a unit
            # that landed `failed` (start limit hit) or `inactive` is still an
            # installed, enabled unit, and the listener path below would spawn an
            # unmanaged gateway beside it. Falling through is worse than failing
            # in every shape: on a unix-socket deployment nothing listens on TCP,
            # so the fallback finds nothing to stop, spawns a competitor the
            # KIROCREW_HOME lock refuses, and the original unit keeps running (or
            # flapping) while the command's outcome reads like a restart. The
            # report tells the shapes apart per scope and each gets ITS remedy:
            # the manager REFUSED the verb (a system-scope unit needs root/polkit
            # this process lacks — "Interactive authentication required") → the
            # restart command for that scope with the privilege it needs,
            # `systemctl --user restart` for the user unit and never `sudo
            # systemctl restart`, which answers "Unit kirocrew.service not found"
            # on a host whose only unit is the user one; the manager ran it and
            # the unit is NOT UP (a `Type=simple` start job succeeds the moment
            # the process is forked, so a gateway that exits on start lands in
            # `activating (auto-restart)` with `systemctl restart` having exited
            # 0; or the job itself failed) → that scope's journal, since a
            # hand-run restart would fail the same way; the manager stopped
            # answering while the unit was re-read → its health is UNKNOWN, check
            # `kirocrew service status`. The live active-check is only for a
            # restart that attempted nothing: a unit that came up in between
            # must not be replaced either, while a service that merely stopped
            # falls through below.
            #
            # Per scope, never as one verdict: with a unit running in BOTH
            # scopes (a stale crash-looping system unit beside the working
            # per-user one) `restart()` restarts one and not the other, and "the
            # gateway was NOT restarted" would be false for the gateway the
            # operator uses. The headline names the scope that restarted, the
            # scope that did not carries its reason and remedy, and the exit code
            # says something still needs a hand — the same shape `service
            # uninstall` gives a two-scope teardown that finished in one scope.
            failures = report.failures
            restarted = report.restarted
            kinds = sorted({_RESTART_AUDIT_KIND.get(f.kind, f.kind) for f in failures})
            sel().log_api_access(
                caller="cli",
                operation="gateway_restart",
                outcome="partial" if restarted else "denied",
                source="cli",
                resources=(
                    f"port={port} via=service"
                    + (f" restarted={','.join(o.scope for o in restarted)}" if restarted else "")
                    + f" reason=service_restart_{'+'.join(kinds) if kinds else 'nothing_attempted'}"
                ),
            )
            if restarted:
                lines = [
                    "⚠️ Restarted kirocrew service in the "
                    f"{' and '.join(o.scope for o in restarted)} scope; the restart did "
                    f"not take in the {' and '.join(f.scope for f in failures)} scope:"
                ]
                for outcome in restarted:
                    lines.append(f"   {outcome.scope} scope: restarted.")
            else:
                lines = [
                    "❌ A kirocrew service is installed and running, but the restart did "
                    "not take — the gateway was NOT restarted."
                ]
            for failure in failures:
                lines.append(f"   ⚠️ {failure.scope} scope: {failure.reason}")
                lines.append(
                    f"       {_RESTART_REMEDY_LABEL.get(failure.kind, 'Then')}:  {failure.hint}"
                )
            if not failures:
                # The unit came up between the restart's own scope selection
                # and the check above; nothing was issued at it.
                lines.append(
                    "   The service manager restarted nothing; run `kirocrew restart` again."
                )
            if any(f.kind == RESTART_NOT_UP for f in failures):
                # A unit that is not up after a restart may be refusing to boot.
                lines.extend(_signing_key_refusal_lines())
            print("\n".join(lines))
            sys.exit(1)

        # The restart attempted nothing and no managed unit is active — but our
        # name may be an alias of another unit (restart_service() /
        # is_service_active() both fail closed on an alias). Refuse before the
        # foreground path below, which would SIGTERM the alias target's managed
        # process on the port and spawn a detached replacement beside it.
        if _refuse_service_alias("gateway_restart", port):
            sys.exit(1)

        # Our unit is stopped and no gateway runs: never start one outside it.
        unit = service_controller.installed_unit_path()
        if unit is not None and not service_controller.unit_is_ours(unit):
            # The system file is not our loaded unit (an alias of another unit, or
            # a file the manager does not load); our per-user unit may still be
            # installed beside it.
            unit = svc_linux.user_unit_path()
        running = True
        if unit is not None and not platform_compat.find_listening_pids(port):
            try:
                running = lock_holder(config_dir()).pid is not None
            except LockProbeError:
                pass
        if unit is not None and not running:
            sel().log_api_access(
                caller="cli",
                operation="gateway_restart",
                outcome="denied",
                source="cli",
                resources=f"port={port} reason=service_installed_not_running",
            )
            print(
                f"❌ The kirocrew {service_controller.service_scope(unit)} service is "
                f"installed ({unit}) but stopped; start it with your service manager. "
                "No gateway was started outside it."
            )
            sys.exit(1)

    # The desktop app is another manager: it starts its gateway again when the
    # gateway goes away, so a restart from here would race it. With --port it
    # applies only when this home's gateway is the one on that port.
    if _refuse_desktop_supervised("gateway_restart", port, explicit_port=cli_port is not None):
        sys.exit(1)

    # Before anything is stopped: the replacement repeats a live gateway's flags
    # (cli_restart_headless.KEPT_FLAGS). One whose argv cannot be established is restarted
    # the way a restart that reads no mode restarts it, with one warning line:
    # an ordinary gateway never loses its restart to this read.
    flags = live_gateway_flags(port)
    headless = None if flags is None else "--headless" in flags
    # A supervised POSIX gateway restarts itself in place: it keeps its pid, so
    # its supervisor keeps its child. The gateway decides, and every other one
    # refuses, which falls through silently to the stop and spawn below. The exec
    # reuses its own argv, so the mode read above matters only to that path.
    if restart_in_place(port, headless=headless):
        return
    # The stop and spawn below start the replacement in THIS process's sandbox. In an app
    # backend that has the audit route the signing key is masked there, so a replacement
    # could not sign a row and every audited action it takes would be refused. Refuse
    # now, while the running gateway is still up. KIROCREW_SEL_ROUTE says the spawn asked
    # for the mask; it applies only where the sandbox did (an unconfined host leaves the
    # key readable), so the key itself is read. A missing file masks nothing.
    key_masked = False
    if os.environ.get("KIROCREW_SEL_ROUTE"):
        from kiro_crew.sel import sel_hmac_key_path

        try:
            with open(sel_hmac_key_path(), "rb") as key_file:
                key_masked = len(key_file.read(32)) < 32
        except FileNotFoundError:
            pass
        except OSError:
            key_masked = True
    if key_masked:
        print(
            "❌ This restart would stop the running gateway and start a new one from inside an "
            "app backend, where the audit signing key is hidden, so the new gateway could not "
            "write audit rows. Nothing was stopped. Restart it from outside the backend, in a "
            "terminal.",
            file=sys.stderr,
        )
        sys.exit(1)
    if headless is None:
        headless = False
        print(
            "⚠️  Could not read how the running gateway was started, so this restart "
            "starts it with the dashboard. If it was headless, run "
            f"kirocrew stop --port {port} and then "
            f"kirocrew gateway --headless --port {port}.",
            file=sys.stderr,
        )

    # No service active — bounce the foreground gateway and detach a fresh one.
    # Reuse _stop() for the SIGTERM path so behavior stays in sync if _stop
    # ever gains new safety checks. _stop() exits the process with sys.exit(1)
    # when no gateway is running, which is wrong for restart: a user running
    # `kirocrew restart` after the gateway crashed should still get a fresh
    # gateway. Detect that case up-front instead of letting _stop() exit.
    # Also enter _stop() when the lookup tool is absent: find_listening_pids()
    # returns [] both when nothing listens AND when lsof is missing, so guarding
    # only on a truthy result would skip the stop and double-spawn a second
    # gateway on a lsof-less POSIX host. _stop() tries the authenticated API
    # and the lock-holder oracle first (neither needs the tool) and surfaces
    # the distinct "lsof not found" diagnostic (and exits) only when both find
    # nothing.
    #
    # Capture the incumbent pids HERE, before the stop, so we can wait for them
    # afterwards: the replacement must not start while the old gateway still owns
    # the KIROCREW_HOME lock (see _wait_for_pids_exit). Filter with _stop()'s own
    # kirocrew-process predicate so an unrelated listener on this port never
    # becomes something we block on. The entry condition below stays on the
    # UNFILTERED lookup so _stop() keeps emitting its existing diagnostics.
    # Identity of the gateway we are about to replace, read BEFORE the stop: a
    # graceful shutdown clears the run-marker, so afterwards there is nothing
    # left to compare the replacement against. _replacement_is_serving() uses it
    # so a 200 from the OUTGOING gateway can never be mistaken for the new one
    # coming up. None (no marker, e.g. after a crash) simply means there is no
    # old identity to exclude.
    prior_marker_pid = run_marker.read_pid(port)
    listeners = platform_compat.find_listening_pids(port)
    incumbents = [p for p in listeners if _is_kirocrew_process(p)]
    # argv named no incumbent, so the stop below may go through the
    # authenticated endpoint instead. Resolve who would answer it NOW, while the
    # gateway is still up: after the stop that identity is gone, and it is the
    # pid that must exit before a replacement can bind.
    endpoint_incumbents = (
        _verified_loopback_gateway_pids(port) if listeners and not incumbents else []
    )
    wait_for_incumbents = False
    if listeners or not platform_compat.listening_pid_tool_available():
        # TOCTOU: the gateway can exit between the check above and _stop()'s own
        # lookup. _stop() raises SystemExit(1) when it finds nothing — for restart
        # that's the wrong behavior. Swallow SystemExit so we always proceed to
        # spawn a fresh gateway. The user asked for a restart; an exit-before-spawn
        # here would leave them with no running gateway at all. _stop() also
        # exits when it REFUSES (a live lock holder it does not signal); that
        # case is re-read from the lock below, so the swallow does not turn a
        # refusal into a spawn.
        stop_returned = False
        try:
            _stop(cli_port)
            stop_returned = True
        except SystemExit as exc:
            # A removal or a cutover held the stop off: nothing stopped, nothing to spawn.
            if exc.code == EXIT_HELD_OFF:
                raise
        wait_for_incumbents = True
        if not incumbents and stop_returned:
            # The stop returned while the argv filter named nobody to wait for:
            # the gateway acknowledged the authenticated shutdown and is now
            # exiting, still owning the port and the lock. Wait for the pid that
            # answered on loopback -- not every listener on the port, so an
            # unrelated process sharing the number cannot stall the restart for
            # the full timeout. An empty wait here returns at once and the
            # replacement loses the race to the gateway still shutting down.
            incumbents = endpoint_incumbents
        if not incumbents:
            # The port lookup named nobody to wait for. If _stop returned, a
            # gateway acknowledged the authenticated shutdown (the one path that
            # returns without a pid) and is exiting while still owning
            # gateway.lock; an empty wait returns at once and the replacement
            # loses the lock race to it. Resolve the pid through the lock so
            # the wait below is a real one. If _stop exited instead, a live
            # holder means it refused, and restart refuses too.
            incumbents = _incumbent_from_lock_holder(port, shutdown_acknowledged=stop_returned)
    elif _report_authenticated_shutdown(port):
        sel().log_api_access(
            caller="cli",
            operation="gateway_restart",
            outcome="denied",
            source="cli",
            resources=f"port={port} reason=shutdown_ack_listener_lookup_blind",
        )
        print(
            f"❌ Gateway accepted graceful shutdown on port {port}, but listener PID "
            "lookup is unavailable. Not starting a replacement because safe lock "
            "release cannot be proven.\n   Wait for shutdown to finish, then run: "
            "kirocrew restart"
        )
        sys.exit(1)
    else:
        # The port probe found nothing, but that is not how single-instance is
        # actually enforced (see the matching note in _stop): a gateway
        # reachable only over a unix socket, or one the probe simply missed,
        # still holds gateway.lock. Spawning a replacement here would have it
        # cold-refused by that lock a moment later — exactly the split-brain
        # `kirocrew stop`/`kirocrew restart` reporting "nothing running" while
        # `kirocrew gateway` refuses for a live pid. Ask the lock-owner oracle;
        # a live holder is refused and named, never signalled, so the operator
        # stops it by hand and retries.
        try:
            holder = lock_holder(config_dir())
        except LockProbeError as exc:
            # Indeterminate: neither signal the recorded pid (it may name an
            # unrelated process) nor spawn a replacement the lock may refuse.
            sel().log_api_access(
                caller="cli",
                operation="gateway_restart",
                outcome="denied",
                source="cli",
                resources=f"port={port} reason=lock_probe_indeterminate",
            )
            print(f"❌ {exc}. Not signalling anything and not starting a replacement.")
            sys.exit(1)
        if holder.pid is not None and holder.alive:
            _refuse_lock_holder("gateway_restart", port, holder.pid)

    if wait_for_incumbents:
        alive = _wait_for_pids_exit(incumbents, _RESTART_STOP_TIMEOUT)
        if alive:
            # Refuse rather than spawn a replacement that the lock would reject.
            # Aborting leaves the user with a (slow) gateway; spawning anyway
            # would leave them with none, reported as a success.
            pids = ", ".join(str(p) for p in alive)
            sel().log_api_access(
                caller="cli",
                operation="gateway_restart",
                outcome="denied",
                source="cli",
                resources=f"port={port} reason=incumbent_still_running pids={alive}",
            )
            print(
                f"❌ Gateway (pid {pids}) did not exit within "
                f"{int(_RESTART_STOP_TIMEOUT)}s. Not starting a replacement.\n"
                f"   The old gateway still owns {config_dir()}, so a new one "
                f"would be refused and exit immediately.\n"
                f"   To inspect the shutdown, run: kirocrew logs -f\n"
                "   If the process is wedged, force it: "
                f"{_force_stop_command(alive, posix_sep=', ')}"
            )
            sys.exit(1)

    # The incumbents are gone (or there were none), yet the lock is the oracle
    # for "is something running": a child that inherited the descriptor keeps
    # the flock alive after its parent's exit, and a replacement spawned into
    # that lock is refused a moment later, reported here as success. Probe once
    # more, right before the spawn, and refuse on a held or indeterminate lock.
    _refuse_if_lock_held("gateway_restart", port)

    log_mark = _gateway_log_mark()
    proc = _spawn_detached_gateway(port, flags=flags) if flags else _spawn_detached_gateway(port)
    pid = proc.pid
    # A pid is not a running gateway. The replacement can be refused by the
    # ownership guard, crash on a bad config, or hang before it binds — all of
    # which would print the success line below and exit 0 with nothing serving.
    # Report success only once the NEW gateway answers, and audit what happened.
    ready_timeout = _resolve_restart_ready_timeout()
    verdict, exit_status = _wait_gateway_ready(proc, port, prior_marker_pid, ready_timeout)
    if verdict == _READY_HANDED_OFF:
        sel().log_api_access(
            caller="cli",
            operation="gateway_restart",
            outcome="allowed",
            source="cli",
            resources=f"port={port} via=fork pid={pid} handed_off=desktop_update",
        )
        print(
            "⏳ The new gateway verified the armed update and handed it to the installer.\n"
            f"   The gateway starts again on port {port} once the install finishes "
            "(a few minutes).\n"
            f"   Installer log: {_desktop_update_log()}"
        )
        return
    if verdict != _READY_OK:
        if verdict == _READY_DIED:
            reason = f"replacement_died exit={exit_status}"
        elif verdict == _READY_UNCONFIRMED:
            reason = f"replacement_unconfirmed_within={ready_timeout}s"
        else:
            reason = f"replacement_not_ready_within={ready_timeout}s"
        sel().log_api_access(
            caller="cli",
            operation="gateway_restart",
            outcome="denied",
            source="cli",
            resources=f"port={port} via=fork pid={pid} reason={reason}",
        )
        if verdict == _READY_DIED:
            print(_died_replacement_message(pid, exit_status, port))
            tail = _gateway_log_lines_since(log_mark)
            if tail:
                print("   Its last lines in gateway.log:")
                for line in tail:
                    print(f"     {line}")
            else:
                # The relayed lines already carry the gateway's own refusal and
                # its repair steps; only an empty relay needs them restated.
                refusal = _signing_key_refusal_lines()
                if refusal:
                    print("\n".join(refusal))
        elif verdict == _READY_UNCONFIRMED:
            print(
                f"❌ Port {port} answers /api/ready, but within {ready_timeout}s "
                f"restart could not confirm that replacement gateway (pid {pid}) "
                f"is the one serving it.\n"
                f"   It may already be serving; re-running restart would stop it.\n"
                f"   Restart identifies it by its run marker: check that "
                f"{config_dir() / run_marker.RUN_DIR_NAME} is writable.\n"
                f"   To read its log, run: kirocrew logs -f"
            )
        else:
            state = (
                "It is still running but not"
                if exit_status is None
                else f"It exited with status {exit_status} to hand off to a new process, "
                "which is not"
            )
            print(
                f"❌ Replacement gateway (pid {pid}) did not become ready within "
                f"{ready_timeout}s. {state} serving port {port}.\n"
                f"   It may be slow to start or wedged during startup; nothing is "
                f"serving {'the API' if headless else 'the dashboard'} yet.\n"
                f"   To follow its startup, run: kirocrew logs -f"
            )
        sys.exit(1)

    sel().log_api_access(
        caller="cli",
        operation="gateway_restart",
        outcome="allowed",
        source="cli",
        resources=f"port={port} via=fork pid={pid}",
    )
    print(f"✅ Started detached gateway (pid {pid}). Logs: kirocrew logs -f")
    if headless:
        print_client_access(port)
    else:
        _print_token_url(port)
    _print_resume_hint(started, cli_port, port)
