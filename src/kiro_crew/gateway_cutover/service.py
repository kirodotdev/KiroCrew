"""How a cutover finds and drives the live gateway as a service.

Which checkout the running gateway runs from (its own package, the launchd agent's
program, the staged pointer target), which systemd unit or launchd label it runs
under, the restart backend that drives it (systemd, launchd, or a foreground
process), the cached service-active and start-id probes, and the systemd drop-in a
cutover writes. Holds ``_GATEWAY_SERVICE_ACTIVE`` / ``_GATEWAY_SERVICE_CHECK_AT``,
which ``_gateway_service_probe`` rebinds, and the health route's start-id cache,
which ``_gateway_start_id_read`` rebinds.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import sys
import time
from pathlib import Path, PurePosixPath
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.gateway_cutover import host_tools
from kiro_crew.instances import run_marker
from kiro_crew.service import gateway_backends as backends
from kiro_crew.service import gateway_identity, live_target


def _same_path(a: str, b: str) -> bool:
    """Whether *a* and *b* resolve to one path; ``False`` when either cannot resolve.

    ``ValueError`` covers an operand that cannot resolve (an embedded NUL byte),
    ``OSError`` covers ELOOP and friends, and ``RuntimeError`` covers the symlink-loop
    signal ``Path.resolve()`` raises on some platform and version pairs instead.
    Blocking (it resolves both), so callers on the loop run it off it.
    """
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, ValueError, RuntimeError):
        return False


def _own_source_checkout() -> str | None:
    """The source checkout whose ``kiro_crew`` package this process EXECUTES, or None.

    Derived from where the loaded package lives (``<checkout>/src/kiro_crew``), so it
    needs no configuration and cannot go stale. None for a packaged or
    site-packages install, which is not a checkout at all.
    """
    import kiro_crew as _pkg

    if not _pkg.__file__:
        return None
    try:
        here = Path(_pkg.__file__).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    for parent in here.parents:
        if parent.name == "src" and (parent / "kiro_crew").is_dir():
            return str(parent.parent)
    return None


def _own_checkout_path() -> str | None:
    """Checkout root the RUNNING process's kiro_crew package resolves into.

    The systemd probe only sees service-managed gateways; a gateway launched
    directly from a feature worktree (and every process it spawns) is
    invisible to it. Our own module path is ground truth for which checkout
    is live code right now -- editable installs resolve
    ``<checkout>/src/kiro_crew/__init__.py``.
    """
    try:
        import kiro_crew as _pkg

        p = Path(_pkg.__file__).resolve()
        for parent in p.parents:
            if (parent / ".git").exists() or (parent / "pyproject.toml").is_file():
                return str(parent)
    except Exception:  # noqa: BLE001 -- identity probe must never crash callers
        return None
    return None


def _launchd_live_worktree() -> str | None:
    """Resolve the live checkout from the launchd agent's live-gateway launcher.

    The launcher is a generated script whose ``exec`` line names the target
    binary; the checkout is that binary's ``.venv`` grandparent. Returns ``None``
    when the launcher is absent (no agent installed) or names something that is
    not a worktree venv binary — e.g. a freshly installed agent still aimed at
    the system-wide ``kirocrew``. ``None`` correctly means "no row is live"
    rather than guessing.
    """
    try:
        script = backends.LaunchdBackend.live_program().read_text()
    except OSError:
        return None
    m = re.search(r"^exec '((?:[^']|'\\'')+)'", script, re.MULTILINE)
    if not m:
        return None
    exe = Path(m.group(1).replace("'\\''", "'"))
    # <checkout>/.venv/bin/kirocrew -> <checkout>
    if ".venv" not in exe.parts:
        return None
    try:
        return str(exe.parents[2].resolve())
    except (OSError, IndexError):
        return None


def _running_checkout() -> Path | None:
    """The checkout this gateway process is EXECUTING from, or None.

    Authoritative where a service definition is not: it is derived from the
    location of the code that is actually loaded, so it needs no service query
    and cannot be fooled by a definition that was never updated. Returns None
    for a packaged/site-packages install, which is not a checkout at all — the
    caller must treat that as "cannot verify" rather than as a mismatch.
    """
    own = _own_source_checkout()
    return Path(own) if own else None


def _service_checkout(raw: str | None) -> str | None:
    """*raw* resolved, when ``live_target.validate`` accepts it as a checkout; else None.

    A service definition can name a directory that is not a checkout: the unit that
    ``kirocrew service install`` writes sets ``WorkingDirectory`` to the home
    directory. Reporting that as live would hide the checkout the gateway runs
    from. Blocking (it stats the path), so callers run it off the loop.
    """
    if not raw:
        return None
    try:
        return str(live_target.validate(raw))
    except live_target.InvalidTarget:
        return None


def _staged_target() -> str | None:
    """The pointer target when a cutover is staged but NOT yet in effect.

    Non-None means the operator has committed a cutover that the gateway has not
    picked up: the next start lands on this checkout, and until then the running
    image is a different one. The UI renders this as its own persistent state so
    the pending restart survives a dismissed toast or a page reload.

    GATEWAY-LOCAL: reads the pointer file directly, which only the gateway may do.
    The cutover calls this; a process that is not the gateway reads the pointer state
    through the gateway instead.
    """
    pointed = live_target.read_target()
    if pointed is None:
        return None
    running = _running_checkout()
    if running is None or _same_path(str(pointed), str(running)):
        return None
    return str(pointed)


_GATEWAY_SERVICE_ACTIVE: bool | None = None
_GATEWAY_SERVICE_CHECK_AT: float = 0.0
_GATEWAY_SERVICE_TTL = 30.0
# The single in-flight service probe. A probe spawns its own `systemctl` scopes,
# so concurrent cache misses await this one task instead of each starting one.
_GATEWAY_SERVICE_INFLIGHT: asyncio.Task[bool] | None = None
# How long the health route reuses a finished start-identity read, in seconds.
# The dashboard's restart handshake polls /api/health about every 2 s and only
# while a restart is in progress, so a 2 s reuse delays the handshake by at most
# one poll, and an idle page causes no read at all.
_GATEWAY_START_ID_TTL = 2.0
# The last finished read: (time.monotonic() when it finished, its result).
_GATEWAY_START_ID_CACHE: tuple[float, str | None] | None = None
# The single in-flight read. A read can spawn two `systemctl` scopes, so
# concurrent health requests await this one task instead of each starting one.
_GATEWAY_START_ID_INFLIGHT: asyncio.Task[str | None] | None = None
# The live gateway's systemd user unit, in lookup order. ``kirocrew.service`` is
# the unit that the setup guide and the user-scope remedy of
# ``kirocrew service install`` write; ``kirocrew-gateway.service`` is a name a
# host can give its unit by hand. See :func:`_live_gateway_unit`.
_LIVE_GATEWAY_UNITS = ("kirocrew.service", "kirocrew-gateway.service")
# The launchd counterpart of the live systemd unit: the agent
# `kirocrew service install` writes, the same label as
# kiro_crew.service.common.LAUNCHD_LABEL.
_LIVE_GATEWAY_LABEL = "dev.kirocrew.gateway"


def _user_unit_dir() -> Path:
    """The systemd user unit directory: ``$XDG_CONFIG_HOME/systemd/user``.

    Falls back to ``~/.config`` when the variable is unset. systemd --user reads
    units under ``$XDG_CONFIG_HOME`` when it is set, so a literal ``~/.config``
    would be the WRONG directory on such a host."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "systemd" / "user"


def _present_gateway_units() -> list[str]:
    """The names in ``_LIVE_GATEWAY_UNITS`` whose unit file is in :func:`_user_unit_dir`.

    In lookup order. Blocking (it stats the files), so callers run it off the loop."""
    unit_dir = _user_unit_dir()
    present = []
    for name in _LIVE_GATEWAY_UNITS:
        try:
            if (unit_dir / name).is_file():
                present.append(name)
        except OSError:
            continue
    return present


# The unit that :func:`_settle_live_gateway_unit` last found running while BOTH
# unit files exist, else None. :func:`_live_gateway_unit` reads it, so the status,
# the restart and the drop-in all name the unit that runs.
_LIVE_GATEWAY_UNIT_RUNNING: str | None = None
# The ``systemctl is-active`` states for which it exits 0. Newer systemd versions
# add ``refreshing``. A unit that relaunches after its process exits is
# ``activating`` between attempts, so that state is out.
_UNIT_RUNNING_STATES = frozenset({"active", "reloading", "refreshing"})
# The most bytes read from one ``/proc/<pid>/cgroup`` or ``/proc/<pid>/stat``.
# A real file is a few lines.
_PROC_READ_LIMIT = 64 * 1024
# How many processes :func:`_own_gateway_unit` reads: this one and its parents.
_CGROUP_WALK = 6


def _read_cgroup(pid: str) -> str:
    """The text of ``/proc/<pid>/cgroup``, or "" when it cannot be read (off Linux)."""
    try:
        with open(f"/proc/{pid}/cgroup", "rb") as handle:
            return handle.read(_PROC_READ_LIMIT).decode("utf-8", "replace")
    except OSError:
        return ""


def _parent_pid(pid: str) -> str | None:
    """The parent of *pid* in ``/proc/<pid>/stat``, else None (off Linux, or no parent)."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            stat = handle.read(_PROC_READ_LIMIT).decode("utf-8", "replace")
        # The command name is in parentheses and can hold any byte, so the
        # parent pid is the second field after the last ")".
        parent = int(stat.rpartition(")")[2].split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return str(parent) if parent > 0 else None


def _user_unit_in_cgroup(cgroup_text: str, present: list[str]) -> str | None:
    """The name in *present* that a cgroup path puts under a ``user@<uid>.service``.

    Each line is ``<id>:<controllers>:<path>``. systemd keeps the processes of a
    user unit in ``.../user@<uid>.service/<slice>/<unit>``, so a system unit
    with the same name does not match. Every line is read, because on a cgroup
    v1 host a controller line can end at ``user@<uid>.service`` before the line
    that names the unit."""
    for line in cgroup_text.splitlines():
        fields = line.split(":", 2)
        if len(fields) != 3:
            continue
        parts = PurePosixPath(fields[2]).parts
        for index, part in enumerate(parts):
            if part.startswith("user@") and part.endswith(".service"):
                unit = next((name for name in parts[index + 1 :] if name in present), None)
                if unit is not None:
                    return unit
                break
    return None


def _own_gateway_unit(present: list[str]) -> str | None:
    """The name in *present* whose cgroup holds this gateway, else None.

    This module runs in the gateway process, and can run in an app backend the
    gateway started in a transient scope through a wrapper. So this reads
    ``/proc/<pid>/cgroup`` for this process and up to five parents, and
    the first user unit in *present* answers. A unit that relaunches into a
    refusal holds only the process that refuses, which is not this process or a
    parent of it, so that unit never answers, whatever its state. None when no
    read finds a unit. Blocking (file reads), so callers run it off the loop."""
    pid: str | None = "self"
    for _ in range(_CGROUP_WALK):
        if pid is None:
            return None
        unit = _user_unit_in_cgroup(_read_cgroup(pid), present)
        if unit is not None:
            return unit
        pid = _parent_pid(pid)
    return None


def _is_unit_main_process(unit: str) -> bool:
    """True when this process is the main process of the user unit *unit*.

    Its own cgroup (no parent walk) must be *unit*, and its parent must be the
    user manager (``systemd``). A process the gateway starts stays in the unit's
    cgroup when nothing moves it to a scope, but its parent is not the manager.
    Off Linux, or when a read fails, the answer is False. Blocking (file reads),
    so callers run it off the loop."""
    if _user_unit_in_cgroup(_read_cgroup("self"), [unit]) is None:
        return False
    try:
        with open(f"/proc/{os.getppid()}/comm", "rb") as handle:
            return handle.read(_PROC_READ_LIMIT).strip() == b"systemd"
    except OSError:
        return False


def _live_gateway_unit() -> str:
    """The systemd user unit the live gateway runs as.

    The one name in ``_LIVE_GATEWAY_UNITS`` whose unit file is in
    :func:`_user_unit_dir`, else the first name. When both files exist, the one
    that :func:`_settle_live_gateway_unit` last found running, else the first
    name. This is a file stat and a module read only, so it starts no
    ``systemctl``. ``systemctl --user cat`` in the backend's ``status()`` still
    decides whether the manager knows that unit.
    """
    present = _present_gateway_units()
    if len(present) > 1 and _LIVE_GATEWAY_UNIT_RUNNING in present:
        return _LIVE_GATEWAY_UNIT_RUNNING
    return present[0] if present else _LIVE_GATEWAY_UNITS[0]


async def _settle_live_gateway_unit() -> str:
    """:func:`_live_gateway_unit`, after it asks the manager which unit runs when both files exist.

    A host can keep a ``kirocrew.service`` file that is stopped, or that relaunches
    into a refusal, beside the ``kirocrew-gateway.service`` that runs. A stat cannot
    tell them apart, and a relaunch is ``active`` for a moment of each attempt. So
    the unit whose cgroup holds this gateway (:func:`_own_gateway_unit`) is
    recorded for :func:`_live_gateway_unit`. When the gateway runs outside both
    units, one ``systemctl --user is-active <both>`` prints a state per unit, in
    argument order, and the first unit in :data:`_UNIT_RUNNING_STATES` is
    recorded. With one unit file or none, neither runs.
    """
    global _LIVE_GATEWAY_UNIT_RUNNING
    present = await backends._off_loop(_present_gateway_units)
    if len(present) > 1:
        own = await backends._off_loop(_own_gateway_unit, present)
        if own is not None:
            _LIVE_GATEWAY_UNIT_RUNNING = own
            return await backends._off_loop(_live_gateway_unit)
        _rc, out, _err = await host_tools.run_tool(
            ["systemctl", "--user", "is-active", *present],
            timeout=5,
            keep_session_services=True,
        )
        # is-active exits 3 when no unit is active, so read the states, not rc.
        states = out.split()
        if len(states) == len(present):
            _LIVE_GATEWAY_UNIT_RUNNING = next(
                (name for name, state in zip(present, states) if state in _UNIT_RUNNING_STATES),
                None,
            )
    return await backends._off_loop(_live_gateway_unit)


def _is_pod_home(home: Path) -> bool:
    """Whether *home*, this process's data home, is a pod's.

    A pod's environment says so (``pod.runtime.build_pod_env``), under any
    ``KIROCREW_POD_ROOT``. The default root's folder name counts without it.
    """
    return os.environ.get("KIROCREW_POD") == "1" or home.parent.name == ".kirocrew-pods"


def _gateway_unit_name() -> str:
    """Resolve the systemd unit of the gateway THIS process belongs to.

    Inside a pod (:func:`_is_pod_home`) the owning unit
    is the pod template instance — restarting the live unit from a pod would
    bounce the user's LIVE gateway across planes. Outside a pod it is
    :func:`_live_gateway_unit`. The name mirrors ``pod.runtime.pod_unit``.
    """
    try:
        from kiro_crew.config.loader import config_dir

        home = config_dir()
        if _is_pod_home(home):
            # Deferred for its weight: ``pod/__init__`` loads the whole pod runtime,
            # which a gateway outside a pod does not need to name its unit.
            from kiro_crew.pod.config import DEFAULT_UNIT_PREFIX

            prefix = os.environ.get("KIROCREW_POD_UNIT_PREFIX", DEFAULT_UNIT_PREFIX)
            return f"{prefix}@{home.name}.service"
    except Exception:  # noqa: BLE001 — fall through to the live unit
        pass
    return _live_gateway_unit()


def _gateway_label() -> str:
    """Resolve the launchd label of the gateway THIS process belongs to.

    The launchd counterpart of :func:`_gateway_unit_name`, with the same pod
    rule for the same reason: inside a pod the owning agent is that pod's own,
    and kickstarting the live agent from a pod plane would bounce the user's
    LIVE gateway. The label shape mirrors ``pod.launchd.pod_label`` — every
    plane carries its ``unit_prefix`` segment, including the default one.
    """
    try:
        from kiro_crew.config.loader import config_dir
        from kiro_crew.pod.config import DEFAULT_UNIT_PREFIX
        from kiro_crew.pod.launchd import LABEL_PREFIX

        home = config_dir()
        if _is_pod_home(home):
            prefix = os.environ.get("KIROCREW_POD_UNIT_PREFIX", DEFAULT_UNIT_PREFIX)
            return f"{LABEL_PREFIX}.{prefix}.{home.name}"
    except Exception:  # noqa: BLE001 — fall through to the live agent
        pass
    return _LIVE_GATEWAY_LABEL


def _gateway_backend() -> "backends.GatewayServiceBackend | None":
    """Build the service backend for this host.

    Constructed per call, never cached: ``platform`` and ``which`` are resolved
    HERE, through this module's globals, so tests can drive platform detection
    by patching this module's ``sys`` / ``shutil``. Caching the instance would
    freeze the first verdict and silently escape those patches. The spawn path is
    read per call too, so a patched ``host_tools.run_tool`` is the one it runs.
    """
    return backends.backend(
        host_tools.run_tool,
        unit=_gateway_unit_name,
        label=_gateway_label,
        platform=sys.platform,
        which=shutil.which,
        # Resolved at call time so tests patching these module attributes still
        # control the systemd rendering (see SystemdBackend's docstring).
        dropin_path=_dropin_path,
        dropin_content=_dropin_content,
        settle_unit=_settle_gateway_unit,
    )


async def _settle_gateway_unit() -> None:
    """Settle the live unit (:func:`_settle_live_gateway_unit`) for a process outside a pod.

    Inside a pod the process's unit is the pod's own, so no live probe runs."""
    if not await backends._off_loop(_in_pod):
        await _settle_live_gateway_unit()


def _foreground_backend() -> "backends.ForegroundBackend | None":
    """The last-resort foreground restart backend, or ``None`` off-POSIX.

    Constructed per call for the same reason as :func:`_gateway_backend`, and
    ``sys.platform`` is read through this module's globals so tests that patch
    this module's ``sys`` keep controlling it. POSIX-only: the detach mechanism
    is a new session standing in for ``systemd-run --collect``, and the hosts
    this exists for (no drivable systemd/launchd) are Linux and macOS; Windows
    keeps the manual-restart advisory. Whether a restart can actually be
    attempted is the backend's ``status()``, not this constructor — callers
    must gate on both :func:`_foreground_eligible` and ``status() == ok``.
    """
    if sys.platform not in ("linux", "darwin"):
        return None
    return backends.ForegroundBackend(
        marker_ports=run_marker.marker_ports,
        read_pid=run_marker.read_pid,
        read_launcher=run_marker.read_launcher,
        pid_exists=platform_compat.pid_exists,
    )


async def _gateway_service_active() -> bool:
    """Cached check: is the gateway running as a service we can drive?

    Async and routed through the sandboxed ``host_tools.run_tool`` chokepoint: a
    sync ``subprocess.run`` here would block the event loop on cache miss AND
    bypass the spawn-audit sandbox invariant. Concurrent cache misses share
    one probe, ``_GATEWAY_SERVICE_INFLIGHT``.
    """
    global _GATEWAY_SERVICE_INFLIGHT
    now = time.monotonic()
    if (
        _GATEWAY_SERVICE_ACTIVE is not None
        and (now - _GATEWAY_SERVICE_CHECK_AT) < _GATEWAY_SERVICE_TTL
    ):
        return _GATEWAY_SERVICE_ACTIVE
    task = _GATEWAY_SERVICE_INFLIGHT
    if task is None or not _joinable(task):
        task = asyncio.ensure_future(_gateway_service_probe(now))
        _GATEWAY_SERVICE_INFLIGHT = task
    # shield: a caller that is cancelled must not cancel the probe others await.
    return await asyncio.shield(task)


def _joinable(task: asyncio.Task[Any]) -> bool:
    """Whether *task* is a read still running on THIS event loop.

    A task created on another loop (a closed one, or a worker thread's own)
    cannot be awaited here, so the caller starts a fresh read instead.
    """
    return not task.done() and task.get_loop() is asyncio.get_running_loop()


async def _gateway_service_probe(now: float) -> bool:
    """The uncached probe behind :func:`_gateway_service_active`, cached as of *now*."""
    global _GATEWAY_SERVICE_ACTIVE, _GATEWAY_SERVICE_CHECK_AT
    svc = _gateway_backend()
    active = False if svc is None else await svc.active()
    if not active:
        # Foreground backend is the last-resort restart path for hosts without
        # a drivable service manager. If eligible, the Restart button and the
        # auto-restart-after-sync flow should still be available — but ONLY
        # when the process is not confined (status() == STATUS_OK), mirroring
        # the foreground probe in ``cutover._make_live_inner``.
        status = await _live_user_unit_status()
        if _foreground_eligible(status):
            fg = _foreground_backend()
            if fg is not None and await fg.status() == backends.STATUS_OK:
                active = True
    _GATEWAY_SERVICE_ACTIVE = active
    _GATEWAY_SERVICE_CHECK_AT = now
    return _GATEWAY_SERVICE_ACTIVE


async def _gateway_start_id() -> str | None:
    """Start identity of the live gateway, or ``None``. Delegated per platform.

    On systemd this is ``ExecMainStartTimestampMonotonic``; on launchd it is the
    agent's PID (launchd exposes no monotonic start stamp). See
    ``backends`` for each backend's rationale and caveats.

    Reads ``ExecMainStartTimestampMonotonic`` -- the CLOCK_MONOTONIC microsecond
    stamp of the unit's ExecStart *main* PID. Chosen over a wall-clock stamp or
    ``ActiveEnterTimestampMonotonic`` because it is (a) monotonic, so it can
    only increase and never repeats or goes backwards across a restart even if
    the wall clock is stepped by NTP, and (b) tied to the actual main-process
    spawn, so it changes the instant the NEW gateway process starts -- precisely
    the "the new process is up" signal the restart handshake needs (a unit can
    enter ``active`` before its replacement main PID exists).

    Returns ``None`` when no service manager applies, the probe fails, or the
    manager reports no usable identity (systemd prints ``0`` when no main-start
    stamp is recorded; launchd omits the pid line for a loaded-but-not-running
    agent), or the service runs another gateway. Callers
    MUST treat ``None`` as "identity unavailable" and degrade to the legacy
    reload-on-first-response behaviour rather than waiting forever in
    "restarting". Uses ``_gateway_unit_name()`` so it matches whichever unit
    the cutover actually bounces (pod or live).
    """
    svc = _gateway_backend()
    sid = None if svc is None else await svc.start_id()
    if svc is not None and sid is not None:
        # Another gateway's stamp never changes when THIS one restarts, so a
        # handshake on it would wait forever.
        return sid if await _service_runs_this_process(svc) else None
    # Foreground fallback: on a host where no manager can be driven the
    # handshake still needs an identity that changes when the replacement
    # starts, or a foreground cutover could never be observed to complete. The
    # run-marker pid stands in (see ForegroundBackend). Gated on the same
    # eligibility codes as the foreground restart itself so that a host with a
    # mis-set-up manager (which this app refuses to bounce) does not start
    # advertising an identity for a restart path that will never run.
    if _foreground_eligible(await _live_user_unit_status()):
        fg = _foreground_backend()
        if fg is not None:
            return await fg.start_id()
    return None


async def _cached_gateway_start_id() -> str | None:
    """The start identity for ``/api/health``: one read in flight, reused briefly.

    A finished read, a stamp or ``None``, is served for ``_GATEWAY_START_ID_TTL``
    seconds. The cache is process-local and has no key: a restart replaces the
    identity, and the TTL bounds how long the old one can be served. The restart
    and make-live paths call :func:`_gateway_start_id` directly, because the
    identity they hand the handshake must be read right before the bounce.
    """
    global _GATEWAY_START_ID_INFLIGHT
    cached = _GATEWAY_START_ID_CACHE
    if cached is not None and time.monotonic() - cached[0] < _GATEWAY_START_ID_TTL:
        return cached[1]
    task = _GATEWAY_START_ID_INFLIGHT
    if task is None or not _joinable(task):
        task = asyncio.ensure_future(_gateway_start_id_read())
        _GATEWAY_START_ID_INFLIGHT = task
    # shield: a health request that is cancelled must not cancel the read the
    # other requests await.
    return await asyncio.shield(task)


async def _gateway_start_id_read() -> str | None:
    """One uncached read for :func:`_cached_gateway_start_id`; never raises.

    A read that raises counts as ``None``, the "identity unavailable" answer the
    handshake already degrades on, and is cached like any other result.
    """
    global _GATEWAY_START_ID_CACHE
    try:
        start_id = await _gateway_start_id()
    except Exception as exc:  # noqa: BLE001 -- the health route must still answer
        # The type only, so the text of a failed systemctl read (a path or a unit
        # file's contents) never reaches the log from this module.
        host_tools.logger.debug("gateway start identity read failed: %s", type(exc).__name__)
        start_id = None
    _GATEWAY_START_ID_CACHE = (time.monotonic(), start_id)
    return start_id


def _foreground_eligible(status: str) -> bool:
    """True when *status* permits the foreground last resort.

    Never for a gateway a generated service definition launched: the detached
    restart would run in the unit's cgroup and be stopped with the gateway.
    """
    from kiro_crew.config.loader import launched_as_managed_service

    return status in backends.FOREGROUND_ELIGIBLE and not launched_as_managed_service()


# --- make-live: switch the live gateway to another worktree ---
#
# The live-target pointer is what moves the gateway: at startup a gateway that
# is not running the checkout it names execs into it. On a host whose --user unit
# this process can drive, the cutover also writes a systemd drop-in that OVERRIDES
# the unit's WorkingDirectory/ExecStart/PATH (the main unit file is never edited),
# so the definition names the same checkout as the pointer, then a detached
# restart applies both.


def _in_pod() -> bool | None:
    """Whether THIS process runs inside a pod (:func:`_is_pod_home`) — same
    detection as _gateway_unit_name.

    Returns ``True`` (definitely a pod), ``False`` (definitely not), or
    ``None`` when pod status cannot be resolved (config home unresolvable).

    Cutting the real live gateway from a pod plane is refused: a pod is a
    throwaway test instance and must never repoint the operator's live
    gateway. The ambiguous ``None`` case is fail-CLOSED by the caller
    (the cutover refuses with ``pod_indeterminate``) — an unresolvable
    home must NEVER be treated as "not a pod", which would let a pod cut the
    operator's live gateway."""
    try:
        from kiro_crew.config.loader import config_dir

        return _is_pod_home(config_dir())
    except Exception:  # noqa: BLE001
        return None


def _dropin_path() -> Path:
    """Absolute path of the make-live systemd drop-in for the live unit.

    Under :func:`_user_unit_dir`, beside the unit file of
    :func:`_live_gateway_unit`, so the override applies to the unit the live
    gateway actually runs as."""
    return _user_unit_dir() / f"{_live_gateway_unit()}.d" / "make-live.conf"


#: A path/value cannot be safely serialised into a service definition.
#:
#: Aliased to the adapter's exception so the systemd renderer below and the
#: launchd backend raise ONE type: the cutover catches a single class, and the
#: existing ``pytest.raises(mod._UnsafeUnitValue)`` assertions keep working.
#:
#: Raised for a value containing a newline, NUL, or any other control character.
#: Such a value would split or truncate the drop-in, and because the broken
#: override is PERSISTED, the failed cutover would then poison every subsequent
#: restart of the live unit (the restart stops the gateway but the malformed unit
#: refuses to start, and recovery restarts hit the same wall).
_UnsafeUnitValue = backends._UnsafeTargetValue


# Control chars (C0 range + DEL) are unrepresentable in a single directive
# value: NUL/newline split or truncate the unit; a tab is ambiguous whitespace.
_SD_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
# A value needs double-quoting only when it carries whitespace or a systemd
# command-line / assignment metacharacter. A plain path is left unquoted, so an
# ordinary worktree's directives carry no quoting.
_SD_NEEDS_QUOTE_RE = re.compile(r"""[\s"'\\$;`]""")


def _sd_value(raw: str) -> str:
    """Serialise *raw* for a systemd unit directive value.

    ``ExecStart`` and ``Environment`` undergo specifier expansion, so a literal
    ``%`` is doubled to ``%%``. Control characters are rejected outright
    (``_UnsafeUnitValue`` → ``unsafe_path``). Only when *raw* contains
    whitespace or a systemd metacharacter is it wrapped in double quotes (with
    ``\\`` and ``"`` backslash-escaped, per systemd's command-line C-style
    quoting); a clean path is returned unquoted so existing units are
    unchanged."""
    if _SD_CTRL_RE.search(raw):
        raise _UnsafeUnitValue(repr(raw))
    escaped = raw.replace("%", "%%")
    if _SD_NEEDS_QUOTE_RE.search(raw):
        inner = escaped.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{inner}"'
    return escaped


def _dropin_content(worktree: Path, kcbin: Path) -> str:
    """Render the drop-in that repoints the live unit at *worktree*.

    The lone empty ``ExecStart=`` line RESETS the unit's ExecStart before the
    replacement — systemd otherwise APPENDS, and a Type=simple service with
    two ExecStart values is a fatal unit error. ``~`` is NOT expanded inside
    ``Environment=``, so the operator bin dir is materialised to an absolute
    path here (a literal ``~/.local/bin`` would corrupt PATH). The ``PATH``
    comes from ``backends.cutover_path``, so the unit's own entries stay
    on it.

    ``ExecStart`` and ``Environment`` pass through ``_sd_value`` so a worktree
    path with spaces, ``%`` specifiers, or quotes is escaped (and a control-char
    path rejected) rather than silently splitting/expanding the directive.
    ``WorkingDirectory`` is never unquoted by systemd, which takes the rest of
    the line as the path, so it is written bare, as ``service install`` writes
    it, with only ``%`` doubled; a path that cannot be read back bare (a
    control character, a leading or trailing space, a trailing backslash that
    would join the next line) is refused with ``_UnsafeUnitValue``.

    The reset ``ExecStart=`` drops every flag the unit carried, so the gateway's
    own mode is written again: ``--headless`` when this gateway was started with
    it AND is the live unit's main process (:func:`_is_unit_main_process`). Any
    other process, or a mode ``argv_headless`` cannot read, writes no flag.
    Blocking (file reads), so callers run it off the loop."""
    from kiro_crew.cli_restart_headless import argv_headless

    workdir = str(worktree)
    if _SD_CTRL_RE.search(workdir) or workdir != workdir.strip(" ") or workdir.endswith("\\"):
        raise _UnsafeUnitValue(repr(workdir))
    path_env = ":".join(backends.cutover_path(worktree / ".venv" / "bin"))
    is_main = _is_unit_main_process(_live_gateway_unit())
    # shortcut: the gateway's --headless came with cli_restart_headless.py, so a
    # target without that file (an older build) gets no flag, as on main. Read
    # the target's parser instead if that module is ever moved.
    target_takes_flag = (worktree / "src" / "kiro_crew" / "cli_restart_headless.py").is_file()
    headless = is_main and target_takes_flag and argv_headless(sys.argv) is True
    mode = " --headless" if headless else ""
    return (
        "[Service]\n"
        f"WorkingDirectory={workdir.replace('%', '%%')}\n"
        "ExecStart=\n"
        f"ExecStart={_sd_value(str(kcbin))} gateway --no-open{mode}\n"
        f"Environment={_sd_value('PATH=' + path_env)}\n"
    )


async def _live_user_unit_status() -> str:
    """Classify the live gateway unit for make-live eligibility.

    make-live writes a ``systemctl --user`` drop-in and restarts the --user
    unit. A ``kirocrew service install`` SYSTEM unit
    (``/etc/systemd/system/kirocrew.service``) is NOT controllable that way:
    the drop-in would be written and the cutover would "succeed" while the
    detached ``--user restart`` bounces nothing (a silent false success).
    Gate on the unit actually being known to the --user manager
    (``systemctl --user cat`` rc==0, the same plane the cutover's restart acts on).

    Returns:
      ``"no_systemd"``   — not Linux / systemctl absent (make-live needs --user systemd);
      ``"no_user_unit"`` — systemctl present but the live unit is not a loaded
                           --user unit (a system-unit install, or not installed);
      ``"user_unit_inactive"`` — the unit is loaded but NOT running, so it is not
                           the process serving this request: restarting it would
                           bounce an idle unit while the real gateway (foreground,
                           or a system unit) keeps serving the old code;
      ``"no_launchd"`` / ``"no_agent"`` / ``"agent_not_indirected"`` /
      ``"agent_restart_contract_outdated"`` — the launchd counterparts (see
                           ``backends``);
      ``"not_live_gateway"`` — the live service runs, but it does not run
                           this gateway (:func:`_service_runs_this_process`):
                           restarting it could cut another one and not this one;
      ``"pod"``          — a pod's launchd agent, where the backend found fault with
                           the LIVE agent's definition, which is not the pod's;
      ``"ok"``           — the live service is known to the manager AND runs this
                           process, so a restart actually replaces the gateway we
                           are in.
    """
    svc = _gateway_backend()
    # No manager at all on this host: report the systemd code, which the
    # dashboard already maps, rather than inventing a third "no platform" state.
    if svc is None:
        return "no_systemd"
    status = await svc.status()
    # ``LaunchdBackend.status`` reads the live agent's plist and launcher, whose
    # repair (``kirocrew service install``) would change the live service, not a pod.
    if (
        isinstance(svc, backends.LaunchdBackend)
        and status != backends.STATUS_OK
        and status not in backends.FOREGROUND_ELIGIBLE
        and (await backends._off_loop(_in_pod)) is True
    ):
        status = "pod"
    # Loadedness alone is not drivability: a cutover that bounces a unit which is
    # not the running gateway "succeeds" while the old code keeps serving, and the
    # UI would run its restart handshake to a false completion.
    if not await svc.active():
        return "user_unit_inactive" if status == "ok" else status
    # Asked whatever the status: a running agent may need a repair, and a unit whose
    # file was removed still runs.
    if not await _service_runs_this_process(svc):
        return backends.STATUS_NOT_LIVE_GATEWAY
    return status


async def _service_runs_this_process(svc: "backends.GatewayServiceBackend") -> bool:
    """Whether *svc*'s unit or agent runs this gateway.

    A second gateway with its own data home (Dev Mode, a crew started by hand)
    resolves the same live unit, so a running unit does not say whose it is:
    :func:`gateway_identity.is_this_gateway` judges its main pid. The pid is *svc*'s
    own, not ``service_identity()``'s: that reads ``kirocrew.service`` alone, in the
    system scope too, and this one can be ``kirocrew-gateway.service`` or a pod's.
    An unknown pid is ``False``.
    """
    main = await svc.main_pid()
    return main is not None and await backends._off_loop(gateway_identity.is_this_gateway, main)


async def _manual_restart_hits_another_gateway(status: str) -> bool:
    """Whether ``kirocrew restart`` would restart a service not shown to run this gateway.

    It restarts a system-wide unit too, which the user-scope *status* misses.
    """
    return status == backends.STATUS_NOT_LIVE_GATEWAY or await backends._off_loop(
        gateway_identity.restart_hits_another_gateway
    )


async def _staged_cancel_available_local() -> bool:
    """GATEWAY-LOCAL probe behind :func:`_staged_cancel_available`."""
    svc = _gateway_backend()
    if svc is None:
        return True
    return (await _live_user_unit_status()) != "ok"
