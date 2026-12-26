"""Linux pods with no ``systemd --user``: a detached process supervised by record.

The fourth backend, beside :mod:`kiro_crew.pod.unit` (systemd),
:mod:`kiro_crew.pod.launchd` and :mod:`kiro_crew.pod.windows`, for a host that was
not booted with systemd (a plain Docker container, a hosted development container)
(:func:`selected`). The platform-neutral core is reused unchanged: names, ports,
pinning, seeding, ``boot``, token minting and ``cleanup_home``.

**Start.** ``pod up`` runs the checkout's own ``kirocrew pod _run <name>`` (the
command the systemd drop-in runs) in a session of its own, with the small
environment a user manager would give it (:func:`child_env`) and a random run id in
:data:`RUN_ID_ENV`. ``boot`` copies the run id into the gateway's exec environment
before it execs, so the recorded pid IS the gateway's pid, as ``MainPID`` is under
systemd, and every process of the run carries the id in its kernel copy of the
exec-time environment, which no other process can change.

**Record.** Written while the child is still this process's unreaped child, so its
pid cannot have been recycled: ``<pods dir>/<prefix>.<name>.run`` with the pid, its
start id, its incarnation (start ticks plus the kernel boot id) and the run id. A
record is believed only while the incarnation matches, the process is no zombie and
its environment carries the run id (:func:`_leader`). A recycled pid fails the
first check; a record edited to name another process fails the last.

**Stop.** SIGTERM to the verified leader through a pidfd, the gateway's shutdown
budget (the systemd unit's ``TimeoutStopSec``), then SIGKILL. Then every live process
carrying the run id is stopped too (:func:`_carriers`), which stands in for the
unit's cgroup. ``stop_pod`` still refuses to delete the HOME while anything is seen
using it.

**What is not enforced.** There is no cgroup scope, so nothing bounds the memory, CPU
or task count of the pod's process tree, and nothing restarts a crashed pod
(:data:`NOT_ENFORCED`). ``MEMORY=`` and ``CPU=`` are still validated and recorded.
The launchd module docstring says why a per-process rlimit is not that ceiling.

**Logs.** The boot writes to ``pod.out.log`` / ``pod.err.log`` under the pod's
artifacts directory, moved aside at a start once over :data:`_LOG_ROTATE_BYTES`.
Before the exec, :func:`attach_gateway_output` points the gateway's stdout and
stderr at ``<pod home>/gateway.log``, which the gateway itself rotates
(``cli_logging``'s detached mode).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from kiro_crew import _process_group_supervisor, pinned_fs, platform_compat, sandbox_launch_mark
from kiro_crew.bounded_read import bounded_read
from kiro_crew.pod import limits as pod_limits
from kiro_crew.pod import provision as prov
from kiro_crew.pod import runtime
from kiro_crew.pod.config import POD_STOP_TIMEOUT_SECS, PodConfig, environment_vars

logger = logging.getLogger(__name__)

#: ``auto`` (the default) or ``systemd``, which keeps a host not booted with systemd on
#: the systemd backend and its refusal. Nothing selects detached pods on a host that
#: was booted with systemd, so no host carries pods of both kinds.
BACKEND_ENV = "KIROCREW_POD_BACKEND"
BACKEND_SYSTEMD = "systemd"

#: The run id every process of one pod run carries in its exec-time environment.
RUN_ID_ENV = "KIROCREW_POD_RUN_ID"
#: The descriptor ``pod _run`` reads one byte from before it boots: the starter writes
#: it once the run record is on disk, so a starter that ends before that leaves no pod.
START_GATE_ENV = "KIROCREW_POD_START_GATE"

#: ``sd_booted(3)``: systemd is PID 1 exactly when this is a directory.
SYSTEMD_BOOTED_MARKER = Path("/run/systemd/system")

#: What a systemd pod has and a detached one does not, in ``pod status --json``.
NOT_ENFORCED = ("memory", "cpu", "tasks", "restart")

#: Printed by ``pod up`` and ``pod restart`` on this backend, every time.
LIMITS_NOTE = (
    "pod: note: pods here run as detached processes, not systemd units: memory, CPU "
    "and task limits are not enforced, and a pod that crashes "
    "stays down until `kirocrew pod up` or `kirocrew pod restart`."
)

#: The login variables a user manager hands its services; nothing else of the
#: caller's environment reaches the pod, as under systemd.
_LOGIN_ENV = ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "XDG_RUNTIME_DIR")

_RECORD_SUFFIX = ".run"
_RECORD_VERSION = 1

#: A boot log over this size is moved to ``<name>.1`` at the next start.
_LOG_ROTATE_BYTES = 1024 * 1024
#: The most of any one log file a tail read looks at.
_LOG_TAIL_BYTES = 256 * 1024
#: An exec-time environment larger than this is not read.
_ENVIRON_MAX_BYTES = 1024 * 1024
#: SIGTERM to SIGKILL for the processes left after the gateway ended.
_SWEEP_GRACE_SECS = 3.0
_POLL_SECS = 0.1
#: In the refusal when a recorded process is alive as recorded but its environment
#: cannot be read: whether it is the pod's gateway cannot be told, so nothing is changed.
IDENTITY_UNREADABLE = "pod-identity-unreadable"

#: ``pod status --json`` ``process`` values on this backend, from :func:`unit_state`.
PROCESS_RUNNING = "running"
PROCESS_DIED = "died"
PROCESS_NONE = "none"
PROCESS_UNKNOWN = "unknown"
_PROCESS_BY_STATE = {
    "active": PROCESS_RUNNING,
    "failed": PROCESS_DIED,
    "inactive": PROCESS_NONE,
}

#: The unknown ``KIROCREW_POD_BACKEND`` values this process has already warned about,
#: so one command warns once, not at every backend dispatch.
_warned_values: set[str] = set()

#: The children THIS process started, so it reaps one that ends instead of
#: reading its zombie as alive for a whole stop budget. Per process, never shared.
_CHILDREN: dict[int, subprocess.Popen[bytes]] = {}


@dataclass(frozen=True)
class RunRecord:
    pid: int
    start_id: str
    incarnation: str
    run_id: str


def selected() -> bool:
    """Whether this host runs pods as detached processes.

    Only a Linux host not booted with systemd takes it: that is a fact of the boot, so
    a host whose user manager is merely down keeps the systemd backend and its
    refusal, and never loses its limits silently. ``systemd`` keeps even a host not
    booted with systemd on the systemd backend.
    """
    if not runtime.IS_LINUX:
        return False
    choice = os.environ.get(BACKEND_ENV, "").strip().lower()
    if choice == BACKEND_SYSTEMD:
        return False
    if choice not in ("", "auto") and choice not in _warned_values:
        _warned_values.add(choice)
        logger.warning("%s=%r is not auto or systemd; using auto", BACKEND_ENV, choice)
    return not SYSTEMD_BOOTED_MARKER.is_dir()


def require_backend() -> None:
    """Refuse unless a pod started here could be stopped by identity."""
    if not runtime.IS_LINUX:
        raise runtime.PodError(f"detached pods need Linux; this host is {sys.platform}.")
    if not _process_group_supervisor.can_reap():
        raise runtime.PodBackendAbsent(
            "detached pods need a Linux kernel with pidfd (5.3 or later) so `pod down` "
            "can stop a pod by identity, never by a pid that may have been reused; this "
            "kernel has none, so no pod is started here."
        )
    if not _can_signal_by_pidfd():
        raise runtime.PodBackendAbsent(
            "detached pods need `pidfd_send_signal` so `pod down` can stop a pod by "
            "identity, and this host refuses it (a seccomp profile, for example), so no "
            "pod is started here."
        )


def _can_signal_by_pidfd() -> bool:
    """Whether this process may signal through a pidfd: signal ``0`` to itself."""
    try:
        fd = _process_group_supervisor._pidfd_open(os.getpid())
    except (OSError, AttributeError):
        return False
    try:
        _process_group_supervisor._pidfd_send_signal(fd, 0)
    except (OSError, AttributeError):
        return False
    finally:
        os.close(fd)
    return True


#: Where a pod command inside Kiro Crew's sandbox is sent instead.
_OUTSIDE_REMEDY = (
    "Run it from a host shell, or through the Dev Fleet app, whose pod calls the gateway "
    "runs outside the sandbox on this host (`ctx.pods.cli`); `pod logs` works from here."
)


def require_unsandboxed() -> None:
    """Refuse a start from inside Kiro Crew's sandbox, which the pod would inherit."""
    if sandbox_launch_mark.launched_in_sandbox():
        raise runtime.PodError(
            "this command runs inside Kiro Crew's sandbox, and a detached pod has no service "
            "manager to start it outside the sandbox, so the pod would inherit the sandbox. "
            + _OUTSIDE_REMEDY
        )


def _require_identity_readable() -> None:
    """Refuse an identity read from inside Kiro Crew's sandbox.

    The sandbox is a user namespace of its own, and the kernel lets a process read
    another's ``/proc/<pid>/environ`` only from the same user namespace or an ancestor
    of it, so from inside every pod's run id is unreadable. Reading that as "not
    running" would let ``pod down`` drop a live pod's record, so it is "could not ask".
    """
    if sandbox_launch_mark.launched_in_sandbox():
        raise runtime.PodError(
            "this command runs inside Kiro Crew's sandbox, which cannot read a detached "
            "pod's process identity, so whether a pod runs cannot be told from here. "
            + _OUTSIDE_REMEDY
        )


def record_path(cfg: PodConfig, name: str) -> Path:
    return cfg.pods_dir / f"{cfg.unit_prefix}.{name}{_RECORD_SUFFIX}"


def log_paths(cfg: PodConfig, name: str) -> tuple[Path, Path]:
    """The boot's stdout and stderr files, the same place launchd's are."""
    d = cfg.artifacts_dir / name
    return d / "pod.out.log", d / "pod.err.log"


def gateway_log_path(cfg: PodConfig, name: str) -> Path:
    return cfg.home_dir(name) / "gateway.log"


def read_record(cfg: PodConfig, name: str) -> RunRecord | None:
    """The pod's run record, ``None`` when there is none; ``PodError`` when unreadable."""
    path = record_path(cfg, name)
    try:
        text = pinned_fs.read_file_pinned(path, what="pod run record", refusal=runtime.PodError)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, runtime.PodError) as exc:
        raise runtime.PodError(_unreadable(name, path, str(exc))) from exc
    try:
        data = json.loads(text)
        if data.get("name") != name:
            raise runtime.PodError(_unreadable(name, path, "it names another pod"))
        record = RunRecord(
            pid=data["pid"],
            start_id=data["start_id"],
            incarnation=data["incarnation"],
            run_id=data["run_id"],
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise runtime.PodError(_unreadable(name, path, "not a run record")) from exc
    if (
        type(record.pid) is not int
        or record.pid <= 1
        or not all(isinstance(v, str) and v for v in (record.start_id, record.incarnation))
        or not isinstance(record.run_id, str)
        or not record.run_id.startswith(name + ":")
        or len(record.run_id) < len(name) + 33
    ):
        raise runtime.PodError(_unreadable(name, path, "not a run record"))
    return record


def _unreadable(name: str, path: Path, why: str) -> str:
    return (
        f"pod {name!r}'s run record {path} cannot be read ({why}), so whether it runs "
        "cannot be told. Delete the file only once no process of that pod is left."
    )


def _reap_own(pid: int) -> None:
    proc = _CHILDREN.get(pid)
    if proc is not None and proc.poll() is not None:
        _CHILDREN.pop(pid, None)


def _environ_carries(pid: int, run_id: str) -> bool | None:
    """Whether *pid*'s exec-time environment holds this run id; ``None`` when it cannot
    be read, whole or within the read bound."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            raw = bounded_read(fh, _ENVIRON_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > _ENVIRON_MAX_BYTES:
        return None
    return f"{RUN_ID_ENV}={run_id}".encode() in raw.split(b"\0")


def _argv_names_home(pid: int, home: Path | None) -> bool:
    """Whether *pid*'s command line names a path inside the pod's *home*.

    For a process that made itself non-dumpable (the browser daemon a pod gateway starts),
    whose environment this user cannot read but whose command line is readable: it runs
    from the pod's own data home, which no other pod's process does.
    """
    if home is None:
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = bounded_read(fh, _ENVIRON_MAX_BYTES + 1)
    except OSError:
        return False
    root = os.fsencode(str(home))
    return any(arg == root or arg.startswith(root + b"/") for arg in raw.split(b"\0"))


def _gone(record: RunRecord) -> bool | None:
    """Whether the recorded process has ended: ``True`` when it is shown gone (no such
    process, another incarnation, a zombie, or another user's), ``False`` when it runs as recorded, and
    ``None`` when its state cannot be read, which proves neither."""
    _reap_own(record.pid)
    incarnation = platform_compat.process_incarnation_id(record.pid)
    if incarnation is not None and incarnation != record.incarnation:
        return True
    zombie = platform_compat.pid_is_zombie(record.pid) if incarnation is not None else None
    if zombie is None:
        try:
            owner = os.stat(f"/proc/{record.pid}").st_uid
        except FileNotFoundError:
            return True
        except OSError:
            return None
        # Another user's process (a pid reused under a hidepid /proc) is never the pod's.
        return True if owner != os.getuid() else None
    return zombie


def _identity_unreadable(record: RunRecord) -> runtime.PodError:
    return runtime.PodError(
        f"{IDENTITY_UNREADABLE}: process {record.pid}, recorded for pod "
        f"{record.run_id.split(':', 1)[0]!r}, is alive, but its identity cannot be read, "
        "so whether it is the pod's gateway cannot be told. Nothing was changed."
    )


def _leader(record: RunRecord) -> bool:
    """Whether the recorded process is alive and is this run's.

    A process that is exiting stops having a readable environment a moment before it
    is a zombie, so one whose state or environment cannot be read is watched for up to
    :data:`_SWEEP_GRACE_SECS`. One that is neither shown gone nor read by then raises
    :class:`runtime.PodError` (:data:`IDENTITY_UNREADABLE`): no proof it is gone, so
    no caller drops the record or starts another run on it.
    """
    deadline = time.monotonic() + _SWEEP_GRACE_SECS
    while True:
        gone = _gone(record)
        if gone is True:
            return False
        carries = _environ_carries(record.pid, record.run_id) if gone is False else None
        if carries is not None:
            break
        if time.monotonic() >= deadline:
            raise _identity_unreadable(record)
        time.sleep(_POLL_SECS)
    if not carries:
        return False
    # Read again after the environment, so a pid reused between the reads is refused.
    after = _gone(record)
    if after is None:
        raise _identity_unreadable(record)
    return after is False


def _carriers(
    run_id: str, home: Path | None = None, *, unreadable: bool = False
) -> list[tuple[int, str]]:
    """Every live process of this run, newest first, as ``(pid, start_id)``.

    With *unreadable*, instead the processes whose environment cannot be read and whose
    command line names a path in the pod's *home* (:func:`_argv_names_home`): likely the
    pod's own non-dumpable helpers, but not proven, so they are reported, never signalled.
    Raises :class:`runtime.PodError` when ``/proc`` cannot be listed.
    """
    found: list[tuple[int, int, str]] = []
    try:
        pids = [int(e) for e in os.listdir("/proc") if e.isdigit()]
    except OSError as exc:
        # An empty answer here would read as "nothing of this run is left", and the
        # caller would drop the record its surviving helpers can only be found by.
        raise runtime.PodError(
            f"the process list in /proc cannot be read ({exc.strerror or type(exc).__name__}),"
            f" so the processes of run {run_id!r} cannot be found. The run record was kept."
        ) from None
    own = os.getpid()
    for pid in pids:
        if pid == own:
            continue
        before = platform_compat.get_process_start_id(pid)
        if not before:
            continue
        carries = _environ_carries(pid, run_id)
        if unreadable:
            if carries is not None or not _argv_names_home(pid, home):
                continue
        elif carries is not True:
            continue
        if platform_compat.pid_is_zombie(pid) is not False:
            continue
        if platform_compat.get_process_start_id(pid) != before:
            continue
        found.append((int(before) if before.isdigit() else 0, pid, before))
    found.sort(reverse=True)
    return [(pid, start_id) for _ticks, pid, start_id in found]


def is_active(cfg: PodConfig, name: str) -> bool:
    _require_identity_readable()
    record = read_record(cfg, name)
    return record is not None and _leader(record)


def main_pid(cfg: PodConfig, name: str) -> int | None:
    """The pod's gateway pid: the verified leader, as ``MainPID`` under systemd."""
    _require_identity_readable()
    record = read_record(cfg, name)
    if record is None or not _leader(record):
        return None
    return record.pid


def unit_state(cfg: PodConfig, name: str) -> tuple[str, int]:
    """``(state, restarts)`` shaped like systemd's. Nothing restarts a detached pod, so
    the count is always 0, and a record whose process is gone is ``failed``: the pod
    went away without a ``down``, as a unit whose main process died."""
    try:
        _require_identity_readable()
        record = read_record(cfg, name)
        if record is None:
            return "inactive", 0
        return ("active", 0) if _leader(record) else ("failed", 0)
    except runtime.PodError:
        return "unknown", 0


def process_state(cfg: PodConfig, name: str) -> str:
    """``pod status --json``'s ``process``: whether the pod's recorded process runs.

    ``running``; ``died`` when a run record names a process that is gone, so the pod went
    away without a ``down`` (a crash, a kill, a container restart), the state a systemd
    unit reads as ``failed``; ``none`` when there is no record (never started, or stopped
    by ``pod down`` or ``pod restart``); ``unknown`` when the record cannot be read or this
    process is inside the sandbox. ``pod up`` and ``pod restart`` start a ``died`` pod
    again, as ``systemctl start`` starts a failed unit.
    """
    return _PROCESS_BY_STATE.get(unit_state(cfg, name)[0], PROCESS_UNKNOWN)


def active_names(cfg: PodConfig) -> set[str]:
    _require_identity_readable()
    prefix = f"{cfg.unit_prefix}."
    try:
        entries = os.listdir(cfg.pods_dir)
    except FileNotFoundError:
        return set()
    except OSError as exc:
        raise runtime.PodError(f"cannot list pod run records in {cfg.pods_dir}: {exc}") from exc
    names: set[str] = set()
    for entry in entries:
        if not (entry.startswith(prefix) and entry.endswith(_RECORD_SUFFIX)):
            continue
        candidate = entry[len(prefix) : -len(_RECORD_SUFFIX)]
        try:
            runtime.validate_name(candidate)
        except runtime.PodError:
            continue
        if is_active(cfg, candidate):
            names.add(candidate)
    return names


def child_env(cfg: PodConfig, run_id: str) -> dict[str, str]:
    """The environment ``pod _run`` starts with: what a user manager would give it."""
    env = {key: os.environ[key] for key in _LOGIN_ENV if os.environ.get(key)}
    env.update({k: v for k, v in os.environ.items() if k.startswith("LC_")})
    env.update(environment_vars(cfg))
    env["PATH"] = cfg.gateway_path
    env[RUN_ID_ENV] = run_id
    return env


def _failed(message: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr=message)


def _open_log(path: Path) -> int:
    """An append descriptor on *path*, moved aside first when it grew too big.

    The pod's artifact directory is pinned first (a link there is refused), and the
    rotation and the open are relative to it, so neither can land elsewhere.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    dir_fd = pinned_fs.open_dir_pinned(path.parent, what="pod log directory", refusal=OSError)
    try:
        try:
            if os.lstat(path.name, dir_fd=dir_fd).st_size > _LOG_ROTATE_BYTES:
                os.replace(path.name, path.name + ".1", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        fd = platform_compat.open_create_or_existing(
            path.name,
            os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
            0o600,
            dir_fd=dir_fd,
        )
    finally:
        os.close(dir_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        os.set_blocking(fd, True)
    except OSError:
        os.close(fd)
        raise
    return fd


def _spawn(
    argv: list[str], env: dict[str, str], out_fd: int, err_fd: int, gate_fd: int
) -> subprocess.Popen:
    return subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=out_fd,
        stderr=err_fd,
        env={**env, START_GATE_ENV: str(gate_fd)},
        cwd=env.get("HOME") or "/",
        start_new_session=True,
        close_fds=True,
        pass_fds=(gate_fd,),
    )


def _open_gate(gate_w: int) -> None:
    """Let the child boot: its run record is on disk. A child already gone is fine."""
    try:
        os.write(gate_w, b"1")
    except OSError:
        pass
    finally:
        os.close(gate_w)


def start_gate_open() -> bool:
    """In ``pod _run``: wait for the starter's go; ``False`` when it ended first.

    Without :data:`START_GATE_ENV` (a service manager started the boot) it is open.
    The variable is dropped here, so the gateway the boot execs never carries it.
    """
    raw = os.environ.pop(START_GATE_ENV, None)
    if raw is None:
        return True
    try:
        fd = int(raw)
    except ValueError:
        return False
    try:
        return os.read(fd, 1) == b"1"
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


#: A file every checkout that can boot as a detached pod carries. An older checkout's
#: ``pod _run`` does not wait for the start gate, and its gateway takes an unreaped
#: predecessor's pid record for a live gateway and keeps it, so the host could neither
#: stop nor attest that pod. Such a checkout is refused before anything is stopped.
DETACHED_BOOT_FILE = Path("src", "kiro_crew", "pod", "detached.py")


def old_checkout_refusal(name: str, checkout: str) -> str:
    """Why pod *name*'s *checkout* cannot boot as a detached pod, or ``""``.

    ``pod restart`` asks this before its halt too, so such a checkout never leaves a
    healthy pod stopped.
    """
    if not checkout or (Path(checkout).expanduser() / DETACHED_BOOT_FILE).is_file():
        return ""
    return (
        f"the checkout {checkout} of pod {name!r} predates detached pods, so its boot "
        "cannot run without systemd. Update the checkout to a newer commit and run "
        f"`kirocrew pod up {name}` again."
    )


def boot_refusal(name: str, checkout: str) -> str:
    """Why pod *name* cannot boot from *checkout* right now, or ``""``.

    :func:`old_checkout_refusal`, then the checkout's venv entry point
    (``provision.venv_bin``), which the detached boot execs. ``pod restart`` asks this
    before its halt, so a checkout that cannot boot never leaves a healthy pod stopped.
    """
    refusal = old_checkout_refusal(name, checkout)
    if refusal or not checkout:
        return refusal
    entry = prov.venv_bin(Path(checkout).expanduser())
    if entry.is_file() and os.access(entry, os.X_OK):
        return ""
    return (
        f"the checkout {checkout} of pod {name!r} has no runnable {entry}, so its boot "
        f"cannot start. Build it (`kirocrew pod provision {name} --venv-only`), then retry."
    )


def start(cfg: PodConfig, name: str) -> subprocess.CompletedProcess:
    """Start pod *name* from its env file's checkout and record it. Name mutex held."""
    try:
        require_unsandboxed()
        prior = read_record(cfg, name)
    except runtime.PodError as exc:
        return _failed(str(exc))
    env_data = runtime.read_env_file(cfg, name)
    checkout = env_data.get("CHECKOUT", "")
    if not checkout:
        return _failed(
            f"pod {name!r} has no pinned checkout, so its boot cannot use the worktree's "
            f"own kirocrew. Run `kirocrew pod up {name}` from inside the checkout."
        )
    refusal = old_checkout_refusal(name, checkout)
    if refusal:
        return _failed(refusal)
    try:
        pod_limits.from_env(env_data)
    except pod_limits.LimitError as exc:
        return _failed(f"pod {name!r} has an invalid ceiling in {cfg.env_file(name)}: {exc}")
    if prior is not None:
        try:
            if _leader(prior):
                return _failed(f"pod {name!r} is already running (pid {prior.pid}).")
            survivors = _stop_run(prior, cfg.home_dir(name))
        except runtime.PodError as exc:
            return _failed(str(exc))
        if survivors:
            return _failed(_survivors_message(name, survivors))
        pinned_fs.unlink_pinned(record_path(cfg, name), what="pod run record")
    # The pod's name leads its run id (names hold no ":"), so a record filed under one pod
    # can never name another pod's processes, which carry their own name there.
    run_id = f"{name}:{secrets.token_hex(16)}"
    argv = [str(prov.venv_bin(Path(checkout).expanduser())), "pod", "_run", name]
    out_log, err_log = log_paths(cfg, name)
    gate_r, gate_w = os.pipe()
    proc: subprocess.Popen | None = None
    try:
        out_fd = _open_log(out_log)
        try:
            err_fd = _open_log(err_log)
            try:
                proc = _spawn(argv, child_env(cfg, run_id), out_fd, err_fd, gate_r)
            finally:
                os.close(err_fd)
        finally:
            os.close(out_fd)
    except OSError as exc:
        return _failed(f"could not start pod {name!r}: {exc}")
    finally:
        os.close(gate_r)
        if proc is None:
            os.close(gate_w)
    assert proc is not None  # the spawn either returned a child or the start ended above
    # Read while the child is unreaped, so the pid still names it.
    start_id = platform_compat.get_process_start_id(proc.pid)
    incarnation = platform_compat.process_incarnation_id(proc.pid)
    record = {
        "version": _RECORD_VERSION,
        "name": name,
        "pid": proc.pid,
        "start_id": start_id,
        "incarnation": incarnation,
        "run_id": run_id,
        "started_at": int(time.time()),
    }
    try:
        if not start_id or not incarnation:
            raise OSError("its start identity could not be read")
        cfg.make_owner_only_pods_dir()
        pinned_fs.write_file_pinned(
            record_path(cfg, name), json.dumps(record), what="pod run record", mode=0o600
        )
    except OSError as exc:
        os.close(gate_w)
        platform_compat.kill_popen_tree(proc)
        proc.wait()
        return _failed(f"pod {name!r} was stopped again: its run record was not written ({exc})")
    _open_gate(gate_w)
    _CHILDREN[proc.pid] = proc
    return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")


def _wait_gone(record: RunRecord, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while _leader(record):
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_SECS)
    return True


def _stop_run(record: RunRecord, home: Path | None = None) -> list[tuple[int, str]]:
    """Stop the run *record* names; the processes of it still alive after."""
    if _leader(record):
        platform_compat.signal_pid_pinned(record.pid, record.start_id, signal.SIGTERM)
        if not _wait_gone(record, POD_STOP_TIMEOUT_SECS):
            platform_compat.signal_pid_pinned(record.pid, record.start_id, signal.SIGKILL)
            _wait_gone(record, _SWEEP_GRACE_SECS)
    left = _carriers(record.run_id)
    if left:
        platform_compat.terminate_pids_pinned(left, grace_secs=_SWEEP_GRACE_SECS)
        # A killed process is read as running until the kernel has ended it.
        deadline = time.monotonic() + _SWEEP_GRACE_SECS
        while _carriers(record.run_id) and time.monotonic() < deadline:
            time.sleep(_POLL_SECS)
    _reap_own(record.pid)
    leader = [(record.pid, record.start_id)] if _leader(record) else []
    return _carriers(record.run_id) + leader + _carriers(record.run_id, home, unreadable=True)


def _survivors_message(name: str, survivors: list[tuple[int, str]]) -> str:
    shown = ", ".join(str(pid) for pid, _start in survivors[:5])
    return (
        f"{len(survivors)} process(es) of pod {name!r} are still running (pid {shown}), so "
        "it was not reclaimed. A process whose environment cannot be read but which runs "
        "from the pod's home is reported, never signalled: stop it, then retry "
        f"`kirocrew pod down {name}`."
    )


def stop(cfg: PodConfig, name: str) -> subprocess.CompletedProcess:
    """Stop pod *name*'s processes and drop its record; the HOME is the caller's."""
    try:
        _require_identity_readable()
        record = read_record(cfg, name)
    except runtime.PodError as exc:
        return _failed(str(exc))
    if record is None:
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    try:
        survivors = _stop_run(record, cfg.home_dir(name))
    except runtime.PodError as exc:
        return _failed(str(exc))
    if survivors:
        return _failed(_survivors_message(name, survivors))
    try:
        pinned_fs.unlink_pinned(record_path(cfg, name), what="pod run record")
    except OSError as exc:
        return _failed(f"pod {name!r} stopped, but its run record could not be removed: {exc}")
    return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")


def attach_gateway_output(home_dir: Path, pod_env: dict[str, str]) -> None:
    """In ``boot``, before the exec: keep the run id and send output to ``gateway.log``.

    The gateway reads a stderr opened on its own ``gateway.log`` as detached mode and
    rotates that file itself, which bounds what a long-running pod writes. Anything else
    leaves the output in the boot log and says so there: noisier, never a refusal and
    never a wait (the boot has written the pod's sign-in by now, so a raise or a hang
    here would leave it speaking for a pod that never started). The open does not wait
    for a reader, so a FIFO put where the log goes cannot hold the boot.
    """
    pod_env[RUN_ID_ENV] = os.environ.get(RUN_ID_ENV, "")
    log = home_dir / "gateway.log"
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        dir_fd = pinned_fs.open_dir_pinned(home_dir, what="pod home", refusal=OSError)
        try:
            fd = platform_compat.open_create_or_existing(
                log.name,
                os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
                dir_fd=dir_fd,
            )
        finally:
            os.close(dir_fd)
    except OSError as exc:
        _boot_log_keeps_output(f"could not open {log} ({exc})")
        return
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            _boot_log_keeps_output(f"{log} is not a regular file")
            return
        os.set_blocking(fd, True)
        print(f"kirocrew-pod: gateway output goes to {log}")
        sys.stdout.flush()
        os.dup2(fd, 1)
        os.dup2(fd, 2)
    except OSError as exc:
        _boot_log_keeps_output(f"could not send output to {log} ({exc})")
    finally:
        os.close(fd)


def _boot_log_keeps_output(why: str) -> None:
    print(f"kirocrew-pod: {why}; gateway output stays in the boot log")
    sys.stdout.flush()


def _log_identity(path: Path) -> tuple[int, int]:
    try:
        st = path.lstat()
    except OSError:
        return 0, 0
    return st.st_size, st.st_ino


def journal_mark(cfg: PodConfig, name: str) -> dict[str, int]:
    """Each log's size (and ``gateway.log``'s inode, which a boot rotation replaces)."""
    mark: dict[str, int] = {}
    for path in (*log_paths(cfg, name), gateway_log_path(cfg, name)):
        size, ino = _log_identity(path)
        mark[path.name] = size
        mark[path.name + ".ino"] = ino
    return mark


def _read_tail(path: Path, offset: int | None, ino: int | None) -> str | None:
    """The bytes of *path* past *offset* (all of a replaced file), at most the last
    :data:`_LOG_TAIL_BYTES`, opened without following a link, its directory included.
    ``None`` when absent."""
    try:
        dir_fd = pinned_fs.open_dir_pinned(path.parent, what="pod log directory", refusal=OSError)
    except (OSError, ValueError):
        return None
    try:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd
        )
    except OSError:
        return None
    finally:
        os.close(dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        begin = 0
        if offset is not None and (ino in (None, 0, st.st_ino)) and st.st_size >= offset:
            begin = offset
        begin = max(begin, st.st_size - _LOG_TAIL_BYTES)
        os.lseek(fd, begin, os.SEEK_SET)
        chunks = []
        remaining = st.st_size - begin
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)
    return b"".join(chunks).decode("utf-8", errors="replace")


def recent_journal(
    cfg: PodConfig, name: str, lines: int = 50, since: dict[str, int] | None = None
) -> str:
    """The tail of the boot logs and ``gateway.log``; with *since*, this start's only."""
    out_log, err_log = log_paths(cfg, name)
    chunks: list[str] = []
    for path in (err_log, out_log, gateway_log_path(cfg, name)):
        offset = None if since is None else since.get(path.name, 0)
        ino = None if since is None else since.get(path.name + ".ino")
        text = _read_tail(path, offset, ino)
        tail = text.splitlines()[-lines:] if text else []
        if tail:
            chunks.append(f"== {path.name} ==\n" + "\n".join(tail))
    if not chunks:
        if since is not None:
            return (
                f"no pod log from this start at {err_log.parent}: the boot wrote nothing "
                f"before it ended. Earlier output is in `kirocrew pod logs {name}`."
            )
        return f"no pod log yet at {err_log.parent}: a pod that never started writes nothing."
    return "\n\n".join(chunks)
