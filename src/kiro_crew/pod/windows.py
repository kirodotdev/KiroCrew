"""Windows Task Scheduler backend for pods — the win32 sibling of
:mod:`kiro_crew.pod.unit` (systemd) and :mod:`kiro_crew.pod.launchd`.

The pod runtime's platform-neutral core (name validation, port derivation,
checkout resolution and pinning, env scrubbing, token minting, ``boot``, and the
``cleanup_home`` teardown safety check) is reused unchanged. Only the
service-manager mechanics differ.

**Why Task Scheduler and not a Windows service.** A pod is a per-user,
no-elevation, disposable gateway supervised by the OS. ``sc.exe create`` needs
``SeCreateServiceNamePrivilege`` — an administrator right — and installs a
machine-wide LocalSystem service, so it is the wrong fit twice over: a developer
would have to elevate to test a worktree, and the pod would stop running as the
user whose ``~/.kiro`` it is isolating from. ``schtasks.exe`` creates a task as
the calling user with no elevation. Task Scheduler keeps one folder tree per
machine, so the task goes in a folder named by the user's SID
(:func:`task_folder`), which gives the systemd ``--user`` / launchd ``gui/<uid>``
shape.

Five things differ from the other two backends, and each one is load-bearing:

**1. No task-level environment variables.** A systemd unit carries
``Environment=`` lines and a launchd plist carries ``EnvironmentVariables``. A
scheduled task carries neither: its action is one command line and it runs with
the user's *profile* environment, so any ``KIROCREW_POD_*`` override the CLI
resolved would be lost. The pod's action is therefore a generated ``.cmd``
wrapper (:func:`render_task_script`) that sets the plane from
:func:`kiro_crew.pod.config.environment_vars` — the same selection both other
backends serialise — and then re-enters ``kirocrew pod _run <name>``. The wrapper
is data, not logic: boot stays in :func:`kiro_crew.pod.runtime.boot`, so nothing
shell-shaped ships in the package. The task does not run the wrapper itself: its
action is ``pythonw.exe``, which starts the wrapper with ``CREATE_NO_WINDOW``
(:mod:`kiro_crew.pod._windows_launch`), so the pod runs in a hidden console and
shows no window a user could close.

**2. No ``KeepAlive`` / ``Restart=on-failure``.** Task Scheduler can retry a
*failed start*, not a process that exited non-zero, so a crashed pod stays down.
That removes the restart-loop hazard the launchd backend has to work around with
its exit-0 translation, and it means the crash
signal ``pod up`` waits on has to be derived rather than read: the wrapper
records the boot's exit code beside the task and :func:`unit_state` reports
``failed`` when that code is non-zero and the supervised process is gone.

**3. No PID from the service manager.** ``systemctl show -p MainPID`` and
``launchctl print`` both name the running process; ``schtasks /Query`` names
none, at any verbosity. Worse, Windows has no ``exec``: CPython's ``os.execve``
there *spawns and exits*, so the systemd invariant "the gateway REPLACES the
unit's main process, therefore ``MainPID`` is the process that bound the port"
cannot hold. So :func:`supervise_gateway` spawns the gateway as a child of the
wrapper, records its pid plus its process-creation identity beside the task, and
waits on it — which restores the invariant with the wrapper as the supervisor.
:func:`main_pid` reads that record. It stays an *independent* fact from the
gateway PID sidecar ``port_owner`` compares it against: different file,
different directory, different writer.

**4. ``schtasks`` output is LOCALIZED, so this backend never parses it.** Both
the CSV column headers and the ``Status`` values of ``schtasks /Query /FO CSV
/V`` are translated on a non-English Windows, so a reader keyed on ``"Status" ==
"Running"`` silently reports every pod down on a German host — the fail-OPEN
direction, which would let teardown delete a live pod's HOME. Liveness and the
last result are therefore read from the two files the supervised process itself
writes, which are locale-independent, cheaper (no subprocess), and more precise
(they name the gateway, which is what ``main_pid`` owes its caller). ``schtasks``
is used only for verbs whose *exit code* is the answer: ``/Create``, ``/Run``,
``/End``, ``/Delete``, ``/Query`` as an existence probe.

**5. No cgroups, so the ceiling is a Job object instead — and it IS enforced.**
The systemd unit's ``MemoryMax=4G`` and ``CPUQuota=200%`` are kernel-enforced
cgroup limits with no scheduled-task equivalent, so :func:`supervise_gateway`
attaches a Windows Job object to the gateway instead, through
:func:`kiro_crew.sandbox.apply_windows_resource_ceiling` — the same seam and the
same ``resource_limits`` config the agent-subprocess path uses, so one operator
setting governs both platforms. The child is created ``CREATE_SUSPENDED`` and
resumed only after the job is attached, which is what makes it airtight rather
than merely small: job membership covers a member's future descendants but not
ones it already spawned. Two honest gaps remain. The process row is a LOOSER
bound than the cgroup row (``ActiveProcessLimit`` counts processes where
``TasksMax`` counts threads), and there is no CPU row at all, because a Job
object's CPU rate control is a different mechanism from ``CPUQuota`` and is not
wired here. So do not read this as parity with the systemd unit; read it as a
real fork-bomb and memory ceiling where there was none. macOS still has neither.

Every other isolation property is unchanged: own ``KIROCREW_HOME``, own derived
port, no tunnel, ``--no-crons``, and the refusal to bind the live port.
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.instances import run_marker
from kiro_crew.platform_compat import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_SUSPENDED,
    IS_WINDOWS,
    attributed_descendants,
)
from kiro_crew.platform_compat import created_after as _created_after_impl
from kiro_crew.platform_compat import (
    pid_exists,
    process_start_time,
    resume_process_main_thread,
    trusted_system_bin,
)
from kiro_crew.pod import _windows_job as jobs
from kiro_crew.pod import _windows_launch as launch
from kiro_crew.pod import _windows_run as runs
from kiro_crew.pod import log_mark
from kiro_crew.pod.config import (
    EXIT_REFUSED_UNRECOVERABLE,
    POD_HEALTH_WAIT_SECS_DEFAULT,
    PodConfig,
    environment_vars,
)
from kiro_crew.pod.unit import _kirocrew_argv as _shared_kirocrew_argv
from kiro_crew.sandbox import apply_windows_resource_ceiling

logger = logging.getLogger(__name__)

# Task Scheduler folder every pod task lives under, one subfolder per user
# (task_folder). Under that, one folder per pod plane, so a hermetic test plane
# (KIROCREW_POD_UNIT_PREFIX) cannot collide with a developer's real pods — the
# same property cfg.unit_prefix buys on the other two backends.
TASK_FOLDER_ROOT = r"\KiroCrew\pods"

# Shared bound for publisher retirement and contained-Job draining.
STOP_TIMEOUT_SECS = 15.0

#: The one sentence the CLI appends when it names `pod down` on Windows, where
#: `down` itself can refuse. Owned here, beside the refusals it speaks for, and
#: printed by the CLI alone so it appears exactly once per message.
MANUAL_RETIREMENT_POINTER = (
    "If `kirocrew pod down` refuses, the remaining state is not proven safe to "
    "delete: follow 'Retiring a legacy Windows pod' in src/kiro_crew/pod/README.md."
)

#: How far past SUCCESSOR_ADOPT_TIMEOUT_SECS a handoff marker still counts as fresh:
#: a supervisor waiting for or serving a successor keeps its marker younger than
#: that, so the liveness readers stop believing an older one.
_HANDOFF_FRESHNESS_MARGIN_SECS = 5.0

#: Windows ``ERROR_SHARING_VIOLATION``: another process has the file open.
_WIN_ERROR_SHARING_VIOLATION = 32

#: How long ``stop``, and the startup rollback of a cancelled start, keep retrying
#: the task wrapper's delete while some other process still has it open. The pod's
#: own processes are already drained, or never started, by then; what is left is a
#: short hold by a process this backend does not own (the Task Scheduler service
#: finishing with the action file, an indexer or AV scanner).
#: Those holds last milliseconds to a few seconds, so the bound is a ceiling, and
#: a hold that outlives it still fails closed exactly as before.
_SCRIPT_UNLINK_TIMEOUT_SECS = 10.0
_SCRIPT_UNLINK_RETRY_SECS = 0.1


def _unlink_waiting_out_sharing(
    path: Path,
    *,
    timeout: float = _SCRIPT_UNLINK_TIMEOUT_SECS,
    interval: float = _SCRIPT_UNLINK_RETRY_SECS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """``path.unlink(missing_ok=True)``, retrying only a sharing violation.

    Any other error, and a sharing violation still present at *timeout*, raises as
    the bare unlink would, so ``stop`` and the startup rollback keep their
    fail-closed answer.
    """
    deadline = clock() + timeout
    while True:
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) != _WIN_ERROR_SHARING_VIOLATION:
                raise
            if clock() >= deadline:
                raise
        sleep(interval)


#: How long :func:`supervise_gateway` waits for a restart successor to claim the
#: pod's gateway sidecar after the process it supervised exits. Bounds how long a
#: pod can report itself alive after its LAST gateway is gone, so it is a
#: correctness ceiling rather than a comfort setting: too short and an in-app
#: restart is misread as a stop (the supervisor drains its lifetime Job with the
#: booting successor inside it, so the pod goes down), too long and a genuinely
#: stopped pod lingers as running.
#:
#: The successor writes that sidecar only once its listener is bound, which is
#: the END of a full gateway boot, so the window has to fit a whole boot. It is
#: therefore the same budget `pod up` gives a first boot to answer health, not a
#: shorter one: a restart successor does the same work on the same host.
#: The wait is only ever entered while the exited gateway still has a live
#: attributed child, so an ordinary shutdown never pays it.
SUCCESSOR_ADOPT_TIMEOUT_SECS = float(POD_HEALTH_WAIT_SECS_DEFAULT)


class WindowsTaskError(RuntimeError):
    """Task Scheduler is not usable on this host."""


class WindowsTaskCreateRefused(WindowsTaskError):
    """Task Scheduler answered and refused to create this user's task: no pod can be made."""


# Gate
# require_backend() sits on the chokepoint every schtasks call funnels through,
# and its create-and-delete probe costs two subprocess spawns. Cache the
# SUCCESS only: a host that can create a task will not stop being able to
# mid-process, while a refusal must stay a refusal every time it is asked.
_PROBE_OK = False


def schtasks_bin() -> str | None:
    """Absolute path of ``schtasks.exe``, or ``None`` when unavailable.

    Resolved through :func:`kiro_crew.platform_compat.trusted_system_bin` rather
    than a bare argv name: ``PATH`` on Windows can lead with a same-user-writable
    directory, and this binary is handed a command line that boots a gateway.
    """
    return trusted_system_bin("schtasks")


def require_backend() -> None:
    """Fail loudly and early when Task Scheduler cannot be driven.

    Three stages, mirroring the systemd gate's shape (platform, binary,
    can-we-actually-use-it):

    1. This is win32 at all.
    2. ``schtasks.exe`` resolves to a trusted system path.
    3. This user can really create a task. Stage 3 is a probe rather than an
       inspection because there is nothing to inspect: task creation is
       refused by Group Policy, by a locked-down ``Schedule`` service, and by a
       principal with no ``TASK_CREATE`` right, and none of those is visible
       from the client side. Without the probe every one of them surfaces as a
       failed ``pod up`` blaming the worktree build. The throwaway task is
       created in this user's own folder and deleted immediately.
    """
    global _PROBE_OK
    if not IS_WINDOWS:
        raise WindowsTaskError(
            f"the Task Scheduler pod backend is win32-only; this host is {sys.platform}."
        )
    exe = schtasks_bin()
    if exe is None:
        raise WindowsTaskError(
            "pods need `schtasks.exe`, which was not found in a trusted system "
            "directory. Run `kirocrew pod` from a normal user session on Windows."
        )
    if _PROBE_OK:
        return
    probe = rf"{task_folder()}\_probe_{uuid.uuid4().hex}"
    created = _schtasks_raw(
        exe,
        "/Create",
        "/F",
        "/SC",
        "ONCE",
        "/ST",
        "00:00",
        "/TN",
        probe,
        "/TR",
        '"cmd.exe /c exit 0"',
    )
    if created.returncode != 0:
        raise WindowsTaskCreateRefused(
            "this user cannot create a scheduled task, so pods cannot be "
            f"supervised on this host (schtasks /Create rc={created.returncode}): "
            f"{(created.stderr or created.stdout or '').strip()}\n"
            "Pods are per-user scheduled tasks and never elevate; a policy that "
            "forbids user task creation has no non-admin workaround."
        )
    deleted = _schtasks_raw(exe, "/Delete", "/TN", probe, "/F")
    if deleted.returncode != 0:
        # The create already proved the gate; only the throwaway task stays behind.
        logger.warning(
            "Task Scheduler refused to delete the probe task %s (schtasks /Delete rc=%s): %s",
            probe,
            deleted.returncode,
            (deleted.stderr or deleted.stdout or "").strip(),
        )
    _PROBE_OK = True


# Naming and paths
def task_folder() -> str:
    """This user's own Task Scheduler folder: :data:`TASK_FOLDER_ROOT` plus its SID.

    Task Scheduler folders are one tree per machine, so without the SID two
    accounts that use one pod name would address one task. On Windows an unread
    SID refuses, as the pod's Job does. Off Windows, where the backend refuses to
    run, no SID can be read and the path has no user part.
    """
    sid = platform_compat.current_user_sid()
    if sid:
        return rf"{TASK_FOLDER_ROOT}\{sid}"
    if IS_WINDOWS:
        raise WindowsTaskError("this account's SID is unreadable, so its task folder is unknown")
    return TASK_FOLDER_ROOT


def task_name(cfg: PodConfig, name: str) -> str:
    """Full Task Scheduler path for pod *name*, inside :func:`task_folder`.

    Replaces systemd's ``<prefix>@<name>.service`` and launchd's
    ``dev.kirocrew.pod.<prefix>.<name>``. The name has already been through
    ``runtime.validate_name`` (one safe segment, no ``\\``, no ``..``), which is
    what makes it legal to splice into a task path.
    """
    return rf"{task_folder()}\{cfg.unit_prefix}\{name}"


def legacy_task_name(cfg: PodConfig, name: str) -> str:
    """Where builds before :func:`task_folder` put pod *name*'s task: no user part.

    A pod one of them started keeps that task until ``pod down`` removes it.
    """
    return rf"{TASK_FOLDER_ROOT}\{cfg.unit_prefix}\{name}"


def _plane_file(cfg: PodConfig, name: str, suffix: str) -> Path:
    """A per-pod sidecar under the plane's ``pods_dir``.

    Two different trust levels meet in this one f-string, and only one of them is
    validated. *name* has been through ``runtime.validate_name`` because it can
    reach here from a CLI argument. ``cfg.unit_prefix`` has NOT, and deliberately:
    it is operator configuration on exactly the same footing as ``pod_root`` and
    ``pods_dir``, every backend splices it unvalidated (systemd builds
    ``~/.config/systemd/user/<prefix>@.service`` from it, launchd builds its
    label), and the whole pod config surface already points pod state anywhere the
    operator's own identity can write. So a rooted prefix escapes this directory --
    self-directed, no privilege boundary crossed. Validating it HERE alone would be
    theatre; if that surface is to be constrained it belongs at config load, for
    every platform at once, as its own change.
    """
    return cfg.pods_dir / f"{cfg.unit_prefix}.{name}{suffix}"


def task_script_path(cfg: PodConfig, name: str) -> Path:
    """The generated ``.cmd`` the task's action points at.

    Beside the per-pod env file, in the pod plane's own directory — the same
    place launchd keeps its per-pod plist, and for the same reason: it is
    per-pod state that must not outlive the pod, so its presence doubles as the
    "this name is installed" marker :func:`kiro_crew.pod.runtime.orphan_homes`
    reads.
    """
    return _plane_file(cfg, name, ".cmd")


def handoff_marker_path(cfg: PodConfig, name: str) -> Path:
    """Compatibility sidecar for supervisor handoff visibility, not drain proof.

    PID identity names a gateway; this marker names a handoff publisher. Neither
    replaces the durable run descriptor and retained Job used by teardown.
    """
    return _plane_file(cfg, name, ".handoff")


def _begin_handoff(cfg: PodConfig, name: str) -> bool:
    """Publish the supervisor identity for restart visibility.

    Publication failure ends adoption; the supervisor drains its lifetime Job
    instead. Marker absence never authorizes cleanup, which requires the
    independent durable run descriptor and kernel proof.
    """
    token = process_start_time(os.getpid()) or ""
    try:
        handoff_marker_path(cfg, name).write_text(f"{os.getpid()}\n{token}\n", encoding="utf-8")
    except OSError:
        return False
    return True


def _end_handoff(cfg: PodConfig, name: str) -> None:
    """Retract the marker once no successor is awaited, either way.

    The liveness readers count a fresh marker as a restart. One that another program
    holds open without delete sharing cannot be deleted, so its time is set to the
    epoch instead, which no reader counts; ``stop`` deletes it later, as it deletes
    any marker left behind.
    """
    marker = handoff_marker_path(cfg, name)
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        with contextlib.suppress(OSError):
            os.utime(marker, (0, 0))


def pid_record_path(cfg: PodConfig, name: str) -> Path:
    """Where the wrapper records the supervised gateway's pid + start identity.

    HOST-side, deliberately not inside the pod's isolated home: this record is
    the service-manager half of ``port_owner``'s two-independent-facts proof,
    and putting it in the same tree as the gateway's own PID sidecar would make
    that proof compare a file with itself.
    """
    return _plane_file(cfg, name, ".winpid")


def result_path(cfg: PodConfig, name: str) -> Path:
    """Where the wrapper records the boot's exit code.

    Stands in for systemd's ``ActiveState=failed`` and launchd's ``last exit
    code``, both of which this platform's service manager does not expose in a
    locale-independent form.
    """
    return _plane_file(cfg, name, ".winresult")


def log_paths(cfg: PodConfig, name: str) -> tuple[Path, Path]:
    """stdout/stderr files that stand in for the journal.

    Same layout as the launchd backend, so ``pod logs`` reads one shape on both
    journal-less platforms.
    """
    d = cfg.artifacts_dir / name
    return d / "pod.out.log", d / "pod.err.log"


# The generated .cmd wrapper
def _cmd_literal(value: str) -> str:
    """Quote *value* for a batch file, refusing what cmd.exe cannot express.

    ``%`` doubles (a batch file expands ``%%`` to one literal ``%``). A double
    quote and a newline are REFUSED rather than escaped: cmd.exe has no escape
    for a quote inside a quoted token, so any attempt would silently change the
    value the gateway is booted with, and a path that cannot be expressed must
    fail at ``pod up`` rather than at boot.
    """
    if '"' in value or "\r" in value or "\n" in value:
        raise WindowsTaskError(
            "cannot boot a pod through a scheduled task: the value "
            f"{value!r} contains a character cmd.exe cannot quote (a double "
            "quote or a newline). Move the pod plane to a path without it "
            "(KIROCREW_POD_ROOT / KIROCREW_POD_ENV_DIR)."
        )
    return value.replace("%", "%%")


def _cmd_quote(arg: str) -> str:
    """One argv element as a cmd.exe token — always quoted, never bare."""
    return f'"{_cmd_literal(arg)}"'


def render_task_script(cfg: PodConfig, name: str) -> str:
    """The ``.cmd`` body for one pod. Returned as text so tests can assert on it
    without creating a task.

    Structure, in the order it matters:

    * ``setlocal DisableDelayedExpansion`` keeps a ``!`` in a path literal.
    * The pod plane, from the shared :func:`environment_vars` selection. This is
      the whole reason the wrapper exists (module docstring, point 1).
    * stdout/stderr append to the pod's own log files, and the gateway child
      inherits those handles — that is what gives ``pod logs`` content on a
      platform with no journal.
    * The boot's exit code is re-raised as the task's own result.

    The wrapper writes NO pod sidecar. The boot result lives in ``.winresult``,
    written by the ``pod _run`` process itself (:func:`record_result`) because
    that process is the one whose identity the run record carries: ``stop`` can
    prove it gone, while a write by the surrounding ``cmd.exe`` after Python
    returned would have no identity to retire and could land after teardown had
    already removed the sidecars. ``start`` clears a stale result before
    scheduling, so ``unit_state`` cannot read the previous run's failure as this
    one's.
    """
    out_log, err_log = log_paths(cfg, name)
    lines = [
        "@echo off",
        f"rem Kiro Crew pod {name} -- generated by kiro_crew.pod.windows. Do not edit.",
        # Delayed expansion corrupts literal "!" characters in embedded pod paths.
        "setlocal DisableDelayedExpansion",
    ]
    for key, value in sorted(environment_vars(cfg).items()):
        lines.append(f'set "{_cmd_literal(key)}={_cmd_literal(value)}"')
    log_dir = _cmd_quote(str(out_log.parent))
    lines += [
        f"if not exist {log_dir} mkdir {log_dir}",
        " ".join(
            [
                *(_cmd_quote(a) for a in _shared_kirocrew_argv()),
                "pod",
                "_run",
                _cmd_quote(name),
                f">> {_cmd_quote(str(out_log))}",
                f"2>> {_cmd_quote(str(err_log))}",
            ]
        ),
        "exit /b %ERRORLEVEL%",
    ]
    return "\r\n".join(lines) + "\r\n"


def _script_encoding() -> str:
    """The codec ``cmd.exe`` reads a batch file with, and ``schtasks.exe`` writes with.

    ``cmd.exe`` decodes a ``.cmd`` in the console's OEM code page (``chcp``),
    never UTF-8, so the wrapper is written in that code page: Python's ``oem``
    codec is exactly that page on Windows. ``schtasks.exe`` writes its messages
    to a redirected pipe in the same page, so :func:`_schtasks_raw` reads them
    with it. Elsewhere (the render tests run on Linux) there is no OEM page and
    UTF-8 stands in.
    """
    return "oem" if IS_WINDOWS else "utf-8"


def write_task_script(cfg: PodConfig, name: str) -> Path:
    """Render and install this pod's wrapper. Returns its path.

    Re-rendered on every ``up``, like the launchd plist and unlike the systemd
    template, so it cannot go stale against a moved worktree or a changed plane.

    Written in the console's OEM code page (:func:`_script_encoding`) and encoded
    STRICTLY: the wrapper carries the plane's paths, and a path with a character
    that page cannot represent (a profile name outside the page's repertoire)
    would be read back by ``cmd.exe`` as different bytes, so the pod would start
    against a path that does not exist. Refusing up front with the offending
    text is the only honest outcome; the operator moves the plane to a path the
    page can spell.
    """
    dst = task_script_path(cfg, name)
    # Owner-only before the wrapper and the ``.xml`` beside it are created.
    cfg.make_owner_only_pods_dir()
    out_log, _ = log_paths(cfg, name)
    out_log.parent.mkdir(parents=True, exist_ok=True)
    body = render_task_script(cfg, name)
    encoding = _script_encoding()
    try:
        data = body.encode(encoding)
    except UnicodeEncodeError as exc:
        raise WindowsTaskError(
            f"pod {name}: the Task Scheduler wrapper cannot be written in the "
            f"console code page ({encoding}): {exc.object[exc.start:exc.end]!r} in "
            "a pod plane path has no representation there, and cmd.exe would read "
            "the script back as a different path. Point KIROCREW_HOME and the pod "
            "plane (KIROCREW_POD_*) at paths the console code page can spell."
        ) from exc
    # Bytes, not text mode: the body already carries CRLF, and the strict encode
    # above is the one place the code page is applied.
    dst.write_bytes(data)
    return dst


#: Task Scheduler priority of a pod's task: 5 is NORMAL_PRIORITY_CLASS with a
#: normal thread priority. ``schtasks /Create`` has no priority flag and leaves the
#: default, 7, which is BELOW_NORMAL with low I/O and memory priority. Every process
#: of the pod inherits it: the windowless launcher, the wrapper's cmd.exe, its hidden
#: console host, the boot and the gateway with its children. While other programs
#: keep the CPUs busy at normal priority that tree barely runs, and `pod up`
#: exhausts its readiness budget.
TASK_PRIORITY = 5


def render_task_xml(script: Path) -> str:
    """The task definition :func:`start` registers for the wrapper at *script*.

    It is the task ``schtasks /Create /SC ONCE /ST 00:00 /TR <script>`` makes,
    plus :data:`TASK_PRIORITY` and with both battery conditions off: by default
    Task Scheduler does not start the task on battery power and ends it when the
    power is unplugged, which a systemd or launchd pod never does. No ``UserId``
    and ``InteractiveToken``: Task Scheduler registers it for the calling user,
    to run only while that user is logged on, with no password. The trigger lies
    in the past, so the task never fires on its own and runs only on ``/Run``.

    The action is the windowless launcher of :mod:`kiro_crew.pod._windows_launch`,
    which starts the wrapper with no console window, or the wrapper itself when no
    usable ``pythonw.exe`` is found.
    """
    action = launch.exec_action(script)
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <Principals><Principal id="Author">'
        "<LogonType>InteractiveToken</LogonType></Principal></Principals>\n"
        "  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>"
        f"<Priority>{TASK_PRIORITY}</Priority></Settings>\n"
        "  <Triggers><TimeTrigger><StartBoundary>2000-01-01T00:00:00</StartBoundary>"
        "</TimeTrigger></Triggers>\n"
        f'  <Actions Context="Author"><Exec>{action}</Exec></Actions>\n'
        "</Task>\n"
    )


# Talking to schtasks
def _schtasks_raw(exe: str, *args: str) -> subprocess.CompletedProcess:
    """Run *exe* with *args*, no gate — used by the gate's own probe.

    Output is decoded in the OEM code page, not UTF-8: a localized refusal
    would otherwise reach the operator as U+FFFD.
    """
    return subprocess.run(  # subprocess-encoding: locale
        [exe, *args],
        capture_output=True,
        timeout=30,
        check=False,
        text=True,
        encoding=_script_encoding(),
        errors="replace",
    )


def schtasks(*args: str) -> subprocess.CompletedProcess:
    """The single chokepoint for talking to Task Scheduler.

    Mirrors ``runtime.systemctl`` and ``launchd.launchctl``: one seam for tests
    to monkeypatch, and one place the gate cannot be forgotten.
    """
    require_backend()
    exe = schtasks_bin()
    assert exe is not None  # require_backend refuses otherwise
    return _schtasks_raw(exe, *args)


def task_exists(cfg: PodConfig, name: str) -> bool:
    """Whether Task Scheduler still holds a task for pod *name*.

    Keyed on ``/Query``'s EXIT CODE, never on its output: the output is
    localized (module docstring, point 4) and the code is not.
    """
    return schtasks("/Query", "/TN", task_name(cfg, name)).returncode == 0


def scheduler_answers() -> bool:
    """Whether Task Scheduler answers a query at all.

    Asks for this user's own folder, never the whole tree: a bare
    ``/Query`` lists every task on the host and took 120 s on a busy 4-CPU
    host, past ``_schtasks_raw``'s 30 s budget, while this folder query stayed
    near a single ``/Query /TN``. The trailing ``\\`` makes it a folder
    query, which exits zero even when the folder holds no task. The folder
    exists: ``require_backend``'s probe, which every ``schtasks`` call passes
    first, created a task in it, and Task Scheduler keeps a folder after its
    last task is deleted. A folder deleted since then reads as "no answer",
    the fail-closed side.
    """
    return schtasks("/Query", "/TN", task_folder() + "\\").returncode == 0


def task_absent(cfg: PodConfig, name: str) -> bool:
    """True only when Task Scheduler answered and holds no task for *name*.

    ``task_exists`` keys on ``/Query /TN``'s exit code, but that code is
    non-zero both for "no such task" and for "the service did not answer", so a
    non-zero result alone is NOT proof of absence. ``scheduler_answers``
    separates the two. Only when the service answers AND holds no task is the
    name proven gone; an unreachable service fails CLOSED here so a residue
    guard keyed on this never deletes on an unanswered query.
    """
    if schtasks("/Query", "/TN", task_name(cfg, name)).returncode == 0:
        return False  # the task is still present
    return scheduler_answers()


# The supervised pid record
def record_supervised_pid(cfg: PodConfig, name: str, pid: int) -> None:
    """Record the serving gateway's PID and creation identity for liveness readers.

    Missing identities and write failures raise: a gateway must not serve without
    a usable visibility record. The supervisor then drains its contained Job.
    This record is independent of the gateway's own sidecar for port attestation;
    neither its disappearance nor PID death is a runtime reclamation certificate.
    """
    token = process_start_time(pid)
    if not token:
        # A record with no identity is the same fabrication as no record: every
        # reader compares the stored token against the live process, and a blank
        # never matches, so the pod would read as stopped while its gateway
        # serves. OSError is what the caller already treats as "unrecordable".
        raise OSError(f"could not read the creation-time identity of pid {pid}")
    record = pid_record_path(cfg, name)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f"{pid}\n{token}\n", encoding="utf-8")


def clear_supervised_pid(cfg: PodConfig, name: str) -> None:
    """Drop pod *name*'s pid record (the gateway has exited)."""
    try:
        pid_record_path(cfg, name).unlink(missing_ok=True)
    except OSError:
        pass


def _read_pid_record(cfg: PodConfig, name: str) -> tuple[int, str] | None:
    try:
        raw = pid_record_path(cfg, name).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    if not raw or not raw[0].strip().isdecimal():
        return None
    try:
        pid = int(raw[0].strip())
    except ValueError:  # past int()'s digit limit
        return None
    return pid, (raw[1].strip() if len(raw) > 1 else "")


def pid_record_present(cfg: PodConfig, name: str) -> bool:
    """Whether pod *name* has a pid record file, whether or not it reads.

    :func:`supervised_pid` reads a record it cannot open, an empty one and a stale
    one alike as "no process", and must. :func:`start` refuses while any record
    exists, so ``pod up`` asks this before it chooses a port: a running pod whose
    record another program holds without read sharing keeps the port it serves.
    """
    return _evidence_present(pid_record_path(cfg, name))


def supervised_pid(cfg: PodConfig, name: str) -> int | None:
    """Pod *name*'s live gateway pid, PROVEN to still be that process, or ``None``.

    Fails CLOSED on every way of not knowing — no record, no recorded identity,
    a host that will not report a creation time, or a token that does not
    matches. Each of those must read as "this pod has no process", never as a
    pid a caller may go on to signal.

    **The creation token answers IDENTITY, never LIVENESS, and asking it for
    liveness inverts this function's fail direction.** A Windows process object
    outlives the process itself for as long as any handle to it is open, and its
    creation ``FILETIME`` stays readable that whole time — so ``==`` against the
    recorded token keeps matching a gateway that has already exited. This path
    has a guaranteed handle holder: :func:`supervise_gateway` spawns the gateway
    through ``subprocess.Popen`` and sits in ``proc.wait()``, which holds the
    process handle open until it reaps. The result was a pod that read as
    running after its gateway was gone, which made ``stop`` refuse a teardown
    with nothing left to tear down and report the pod NOT zero-residue.
    :func:`kiro_crew.platform_compat.pid_exists` is the liveness answer (it
    reads ``GetExitCodeProcess`` rather than the creation time), so it is asked
    FIRST and the token then narrows a live pid to the right process. Both are
    needed: existence alone would signal a recycled pid, identity alone reports
    a corpse as a pod.
    """
    record = _read_pid_record(cfg, name)
    if record is None:
        return None
    pid, recorded = record
    if pid <= 0 or not recorded:
        return None
    if not pid_exists(pid):
        return None
    return pid if process_start_time(pid) == recorded else None


def last_result(cfg: PodConfig, name: str) -> int | None:
    """The exit code pod *name*'s last boot recorded, or ``None`` if unknown.

    ``ValueError`` covers both a body that is not UTF-8 (``UnicodeDecodeError``)
    and one ``isdigit`` admits but ``int()`` refuses (U+00B2, ``--1``), so a
    torn or foreign file reads as unknown instead of crashing ``unit_state``.
    """
    try:
        raw = result_path(cfg, name).read_text(encoding="utf-8").strip()
        return int(raw) if raw.lstrip("-").isdigit() else None
    except (OSError, ValueError):
        return None


def record_result(cfg: PodConfig, name: str, code: int) -> None:
    """Record the boot's exit code; written by the claimed producer itself."""
    target = result_path(cfg, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{int(code)}\n", encoding="utf-8")


class DrainUnproven(OSError):
    """The supervisor could not prove its gateway Job empty on the way out.

    Raised out of :func:`supervise_gateway` so :func:`finish_boot` withholds the
    `finished` receipt: a producer that cannot vouch for its own Job
    must leave the record `preparing`, which `stop` refuses while any evidence of
    a gateway remains.
    """


def finish_boot(cfg: PodConfig, name: str, record: dict, code: int, *, certify: bool) -> None:
    """The producer's final writes: the result, then the `finished` receipt.

    The result is written on every exit of a claimed boot, so ``unit_state`` can
    report the failure ``pod up`` is waiting on. The receipt certifies that this
    boot spawned no gateway, and the boot starts no agent child before the
    lifetime Job exists. The receipt is published only
    over this producer's own still-`preparing` record and only with *certify*: a
    boot that reached `ready` has a `drained` or `ready` record and gets none, a
    supervisor whose drain is unproven and an exception that escaped the boot
    both leave `preparing` in place. Failures here are reported, not raised: the
    exit code the service manager sees is already decided.
    """
    try:
        record_result(cfg, name, code)
    except OSError as exc:
        print(f"FATAL: Windows pod boot result could not be recorded: {exc}")
    if not certify:
        return
    try:
        current = runs.read(cfg, name)
        if (
            current is not None
            and current["state"] == "preparing"
            and current["generation"] == record["generation"]
            and current["publisher"] == record["publisher"]
        ):
            runs.finished(cfg, name, current, code)
    except (OSError, ValueError) as exc:
        print(f"FATAL: Windows pod completion receipt could not be published: {exc}")


# Lifecycle
def start(cfg: PodConfig, name: str) -> subprocess.CompletedProcess:
    """Create pod *name*'s task and run it now.

    The task is registered from :func:`render_task_xml`, because only a task
    definition can carry :data:`TASK_PRIORITY`. Its one-time trigger is in the
    past, a schedule Task Scheduler will not fire on its own: Windows does not
    replay a missed trigger unless the task asks it to. That keeps a pod
    TRANSIENT, matching the systemd path (``start``, never ``enable``) and the
    launchd path's deliberate refusal to install under ``~/Library/LaunchAgents``.

    Neither ``/RU`` nor ``/RP`` is passed and the definition names no user, which
    is the form for "run as the current logged-on user" and the only one that
    never prompts for a password: ``/RU`` without ``/RP`` asks for one on an
    interactive console and fails outright without one. So the task runs as the
    user, unelevated, which is the whole reason this backend is Task Scheduler
    and not ``sc.exe``. The definition file is deleted once ``/Create`` returns.
    """
    try:
        prior = runs.read(cfg, name)
        if prior is not None and prior["state"] == "cancelled":
            _rollback_start(cfg, name, prior)
        if _stop_state_path(cfg, name) is not None or task_exists(cfg, name):
            raise OSError(
                "prior Windows pod state must be retired before starting again: run "
                f"`kirocrew pod down {name}` first"
            )
        reservation = runs.reserve(cfg, name)
    except (OSError, ValueError, subprocess.SubprocessError, WindowsTaskError) as exc:
        return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr=str(exc))
    try:
        script = write_task_script(cfg, name)
        # Refuse before scheduling if readers could see an old failure result.
        result_path(cfg, name).unlink(missing_ok=True)
        definition = script.with_suffix(".xml")
        definition.write_bytes(render_task_xml(script).encode("utf-16"))
        try:
            created = schtasks(
                "/Create", "/F", "/TN", task_name(cfg, name), "/XML", str(definition)
            )
        finally:
            definition.unlink(missing_ok=True)
        if created.returncode != 0:
            raise WindowsTaskError(
                f"schtasks /Create rc={created.returncode}: "
                f"{(created.stderr or created.stdout or '').strip()}"
            )
    except (OSError, ValueError, subprocess.SubprocessError, WindowsTaskError) as exc:
        detail = str(exc)
        try:
            _rollback_start(cfg, name, reservation)
        except (OSError, ValueError, subprocess.SubprocessError, WindowsTaskError) as cleanup:
            detail += (
                f"; startup rollback incomplete: {cleanup}. Run evidence retained; "
                f"retry kirocrew pod up {name} after correcting the cleanup error."
            )
        return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr=detail)
    # /Run can fail or time out AFTER spawning. Never revoke its reservation:
    # absence of a claim at this instant does not prove no publisher will claim.
    try:
        return schtasks("/Run", "/TN", task_name(cfg, name))
    except (OSError, ValueError, subprocess.SubprocessError, WindowsTaskError) as exc:
        return subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr=f"{exc}; run evidence preserved"
        )


def _rollback_start(cfg: PodConfig, name: str, reservation: dict) -> None:
    """Clean only an explicitly cancelled pre-/Run generation, never a runtime.

    The caller holds the CLI name mutex. The admission lock additionally keeps
    a supervisor from claiming between the identity check and sidecar removal.
    Cancellation survives cleanup failure; a fresh start may retry that receipt,
    but must not infer cancellation from an ordinary reserved record.
    """
    with runs.cancel_reserved(cfg, name, reservation):
        for evidence in (
            pid_record_path(cfg, name),
            handoff_marker_path(cfg, name),
            cfg.home_dir(name),
        ):
            try:
                evidence.lstat()
            except FileNotFoundError:
                continue
            raise OSError(f"runtime evidence at {evidence}; startup rollback refused")
        if task_exists(cfg, name):
            deleted = schtasks("/Delete", "/TN", task_name(cfg, name), "/F")
            if deleted.returncode != 0:
                raise OSError(
                    f"schtasks /Delete rc={deleted.returncode}: "
                    f"{(deleted.stderr or deleted.stdout or '').strip()}"
                )
        _unlink_waiting_out_sharing(task_script_path(cfg, name))
        result_path(cfg, name).unlink(missing_ok=True)


def created_after(child_token: str, parent_token: str) -> bool:
    """Whether a process the parent map lists under the gateway is really its child.

    Thin local name for :func:`kiro_crew.platform_compat.created_after`, which is
    where the rule lives -- beside :func:`process_descendants`, the primitive whose
    stale parent pids it compensates for. Kept as a name here because ``stop`` and
    ``pod.runtime.port_owner`` both read it through this module, and because the
    reasoning belongs with the primitive rather than with one of its callers.
    """
    return _created_after_impl(child_token, parent_token)


def _still_alive(pid: int, token: str) -> bool:
    """Whether *pid* is STILL RUNNING and still the process *token* identified.

    The same inversion :func:`supervised_pid` documents, at the other place this
    backend decides liveness. A creation ``FILETIME`` stays readable for as long
    as any handle to the process object is open, which outlives the process, so
    ``process_start_time(pid) == token`` alone reports an exited child as a live
    one — and every survivor here is re-probed with exactly that comparison to
    decide whether the pod left residue. Reading a corpse as residue is the
    fail-OPEN direction for the operator (``pod down`` refuses, preserves the
    HOME and reports NOT zero-residue for a pod that is entirely gone), so
    existence is asked first and the token only narrows a live pid to the right
    process. An unreadable token is not attributable and is not treated as a
    match, matching :func:`supervised_pid`.
    """
    return pid_exists(pid) and process_start_time(pid) == token


def _stop_state_path(cfg: PodConfig, name: str) -> Path | None:
    """Existing or unreadable pod state is evidence, never proof of writer death."""
    for path in (
        runs.path(cfg, name),
        pid_record_path(cfg, name),
        task_script_path(cfg, name),
        result_path(cfg, name),
        handoff_marker_path(cfg, name),
        cfg.home_dir(name),
    ):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            pass  # An unreadable path cannot certify a never-started plane.
        return path
    return None


def stop(
    cfg: PodConfig, name: str, *, timeout: float = STOP_TIMEOUT_SECS
) -> subprocess.CompletedProcess:
    """Retire the publisher, drain its boot-contained Job, then delete the task.

    A legacy PID/marker/tree snapshot cannot establish boot-time containment.
    Such runs preserve HOME and task rather than granting a token-only fallback.
    A durable receipt permits retry after the Job disappears, but only after its
    publisher is proven retired. The caller keeps the name mutex through HOME
    reclamation and consumes the receipt after all seven cleanup sweeps.
    """
    try:
        record = runs.read(cfg, name)
        if (
            record is not None
            and record["state"] != "retired"
            and "rebooted" not in record
            and runs.earlier_boot(record)
        ):
            # Windows restarted since the record was stamped, which ended every
            # process it names. Their pids may now belong to unrelated processes,
            # so none of them is opened; the receipt alone authorizes cleanup.
            record = runs.rebooted(cfg, name, record)
        if record is None:
            if _stop_state_path(cfg, name) is not None or task_exists(cfg, name):
                raise OSError("legacy or unrecorded runtime has no boot-contained Job proof")
        elif record["state"] in {"reserved", "cancelled"}:
            # Nothing has claimed the generation, so there is no producer identity
            # to retire: the scheduled boot may not have launched Python yet, or
            # never will. Absence of a claim at this instant proves neither.
            raise OSError(
                "no scheduled boot has claimed this run yet, so there is no producer "
                "identity to retire; if Task Scheduler shows the task is not running, "
                "follow the manual retirement procedure"
            )
        elif record["state"] in runs.UNSPAWNED_STATES:
            _retire_unspawned(cfg, name, record, timeout=timeout)
        elif record["state"] == "retired" or "rebooted" in record:
            pass  # The producer is already proven gone; only cleanup remains.
        else:
            publisher_pid, publisher_token = record["publisher"]
            if publisher_pid == os.getpid():
                raise OSError("refusing to retire the calling process as a pod publisher")
            with contextlib.ExitStack() as stack:
                publisher = jobs.open_identity(publisher_pid, publisher_token)
                if publisher is not None:
                    stack.callback(jobs.close_identity, publisher)
                job = None
                if record["state"] == "ready":
                    # Open BEFORE /End can destroy the last publisher-held handle.
                    # An absent Job is never replaced with an empty one.
                    job = stack.enter_context(jobs.PodJob.open_existing(record["job"]))
                    root = jobs.open_identity(*record["root"])
                    if root is not None:
                        stack.callback(jobs.close_identity, root)
                        if not job.contains(root):
                            raise OSError("recorded initial process is outside its lifetime Job")
                schtasks("/End", "/TN", task_name(cfg, name))
                if publisher is not None:
                    jobs.retire_identity(publisher, timeout=timeout)
                current = runs.read(cfg, name)
                if current is None or {**current, "state": "ready"} != {**record, "state": "ready"}:
                    raise OSError("run identity changed while retiring its publisher")
                if job is not None:
                    job.terminate_and_wait(timeout=timeout)
                    runs.drained(cfg, name, record)
                # A stored receipt represents a kernel-zero proof with no further
                # spawn/resume from that publisher. It survives cleanup retries.
        deleted = schtasks("/Delete", "/TN", task_name(cfg, name), "/F")
        if deleted.returncode != 0 and not task_absent(cfg, name):
            raise OSError("the drained pod's scheduled task could not be deleted")
        # With this user's own path proven empty, a run an older build reserved
        # (no "user_folder" mark) has its task removed at the legacy path. A run
        # this build reserved, or no run at all, leaves that shared path alone.
        legacy = legacy_task_name(cfg, name)
        if (
            record is not None
            and "user_folder" not in record
            and deleted.returncode != 0
            and legacy != task_name(cfg, name)
            and schtasks("/Query", "/TN", legacy).returncode == 0
            and schtasks("/Delete", "/TN", legacy, "/F").returncode != 0
        ):
            raise OSError(f"the task an older build left at {legacy} could not be deleted")
        _unlink_waiting_out_sharing(task_script_path(cfg, name))
        # Supervisor cleanup is best-effort; authoritative teardown must surface
        # errors so its durable receipt remains available for a later retry.
        handoff_marker_path(cfg, name).unlink(missing_ok=True)
        pid_record_path(cfg, name).unlink(missing_ok=True)
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    except (OSError, ValueError, subprocess.SubprocessError, WindowsTaskError) as exc:
        return subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr=f"pod {name!r}: {exc}. HOME and remaining task/run evidence were "
            "preserved; this pod is NOT proven zero-residue.",
        )


def _evidence_present(path: Path) -> bool:
    """Whether *path* exists or cannot be inspected; only a clean ENOENT is absence."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _retire_unspawned(cfg: PodConfig, name: str, record: dict, *, timeout: float) -> None:
    """Prove the producer of a never-contained generation gone, then record it.

    The record names the one process that writes this generation's sidecars: the
    ``pod _run`` producer, pinned by pid plus creation time. A `finished` producer
    has published its receipt and is exiting, but the receipt is only its last
    write to the record: the boot's failure audit is logged after ``boot``
    returns and flushed on interpreter exit. So it is given the stop budget to
    exit on its own and is terminated only when it outlives that budget. A
    `preparing` producer may still be provisioning, so it is only waited for,
    never terminated: either it exits, or it moves the record on, or this refuses.
    With the producer gone, any gateway evidence (a supervised pid record, a
    handoff marker) means a spawn this record cannot vouch for, and a HOME left by
    a producer that died without its receipt may hold an unreaped child's writes;
    both refuse. The result is a `retired` receipt that ``finish`` consumes after
    HOME reclamation, so a cleanup failure stays retryable.
    """
    publisher_pid, publisher_token = record["publisher"]
    if publisher_pid == os.getpid():
        raise OSError("refusing to retire the calling process as a pod publisher")
    with contextlib.ExitStack() as stack:
        # None proves the pid gone or recycled to another process; access and
        # query errors raise and refuse. A handle pins the producer's object.
        handle = jobs.open_identity(publisher_pid, publisher_token)
        if handle is not None:
            stack.callback(jobs.close_identity, handle)
            if record["state"] == "preparing":
                deadline = time.monotonic() + timeout
                while True:
                    remaining = deadline - time.monotonic()
                    if jobs.wait_identity(handle, timeout=max(0.0, min(remaining, 0.25))):
                        break
                    if runs.read(cfg, name) != record:
                        break  # The producer moved the record on; judge the new state.
                    if remaining <= 0:
                        raise OSError(
                            f"the boot is still in progress (producer pid {publisher_pid} is "
                            "alive); wait for it to finish or fail, then retry"
                        )
        current = runs.read(cfg, name)
        if (
            current is None
            or current["generation"] != record["generation"]
            or current.get("publisher") != record["publisher"]
        ):
            raise OSError("run identity changed while retiring its producer")
        if current["state"] not in runs.UNSPAWNED_STATES:
            raise OSError(
                f"the boot published its gateway ({current['state']}) while being waited "
                "for; retry to drain it"
            )
        if handle is not None:
            if current["state"] == "finished":
                # The receipt is the producer's last write to THIS RECORD, not its
                # last act: the boot's audit event is logged after `boot` returns
                # and flushed as the interpreter exits. Let that exit happen on its
                # own; end the process only once it has outlived the stop budget.
                if not jobs.wait_identity(handle, timeout=timeout):
                    jobs.retire_identity(handle, timeout=timeout)
            elif not jobs.wait_identity(handle, timeout=0):
                raise OSError("the boot is still in progress; retry")
    # The producer is gone. Ending the task only stops a wrapper still unwinding.
    schtasks("/End", "/TN", task_name(cfg, name))
    for evidence in (pid_record_path(cfg, name), handoff_marker_path(cfg, name)):
        if _evidence_present(evidence):
            raise OSError(
                f"gateway evidence at {evidence} belongs to a run that never published "
                "containment; it cannot be reclaimed automatically"
            )
    if current["state"] == "preparing" and _evidence_present(cfg.home_dir(name)):
        raise OSError(
            "the producer died mid-provision and left a HOME whose writers are unproven; "
            "it cannot be reclaimed automatically"
        )
    runs.retired(cfg, name, current)


def _live_children_of(pid: int, token: str) -> list[int]:
    """Attributed live children of *pid*, cheapest possible successor pre-check.

    Measured on this platform: CPython's ``os.execv`` is CreateProcess plus an
    exit of the caller, so a restart successor is a genuine CHILD of the process
    it replaces and appears in the parent map BEFORE that process is reaped. This
    is therefore a zero-latency answer to "could a successor exist at all", which
    is what keeps the sidecar poll below off the ordinary shutdown path.

    Attributed PER EDGE by :func:`attributed_descendants`, not by testing a
    flattened list against the ROOT's token. The difference decides whether a
    stranger's process can be killed: a grandchild that postdates the root is
    admitted by a root-token test even when the intermediate pid it hangs off has
    been RECYCLED, so a stale orphan under that recycled number reads as ours.
    The ``Popen`` handle the caller still holds pins the ROOT's number against
    reuse; it says nothing about intermediate descendants. Both of this
    function's callers hand their result to a tree kill, so an unattributable
    child has to be dropped WITH its subtree rather than merely doubted.
    """
    return [child for child in attributed_descendants(pid, token) if pid_exists(child)]


def _restart_successor(record: Path, reaped_pid: int) -> int | None:
    """The pid of a live gateway that REPLACED the one at *reaped_pid*, or None.

    Read from the gateway's OWN pid sidecar inside the pod home — the file a
    booting gateway rewrites with its pid and start identity — rather than from
    the process tree. The tree can only say "a live child exists", and a gateway
    legitimately spawns children (MCP servers, agent sessions); adopting one of
    those as the pod's gateway would be worse than adopting nothing. Claiming
    that sidecar is what makes a process the gateway, so it is the only
    authoritative answer available to a different process.

    Fails CLOSED exactly like :func:`kiro_crew.pod.runtime._pod_recorded_pid`,
    whose reader this mirrors: an absent sidecar, a missing start identity, a pid
    that is not live, or a token that does not match all read as "no successor".
    The reaped pid itself is excluded — a sidecar the predecessor wrote and never
    got to clear is a leftover, not a successor.
    """
    parsed = run_marker.read_pid_record_path(record)
    if parsed is None:
        return None
    pid, recorded_start = parsed
    if pid <= 0 or pid == reaped_pid or not recorded_start:
        return None
    if not pid_exists(pid):
        return None
    live_start = run_marker.pid_start_token(pid)
    return pid if live_start and live_start == recorded_start else None


def _await_successor(record: Path, reaped_pid: int, reaped_token: str) -> int | None:
    """Wait, BOUNDED and only when a successor could exist, for one to claim the pod.

    Two signals, each covering the other's blind spot. The process tree answers
    instantly but cannot tell a restart successor from an ordinary child, so it
    is used only to decide whether waiting is warranted at all: with no live
    attributed child there is provably nothing to adopt and an ordinary shutdown
    pays nothing. The sidecar names the gateway authoritatively but only once the
    successor has booted far enough to write it, so it is polled — for
    :data:`SUCCESSOR_ADOPT_TIMEOUT_SECS`, which bounds how long a pod can appear
    alive after its last gateway is gone.

    Returns the successor's pid, or ``None`` when the window closes with no
    claim — at which point the pod really has stopped.
    """
    deadline = time.monotonic() + SUCCESSOR_ADOPT_TIMEOUT_SECS
    while time.monotonic() < deadline:
        successor = _restart_successor(record, reaped_pid)
        if successor is not None:
            return successor
        if not _live_children_of(reaped_pid, reaped_token):
            return None
        time.sleep(0.2)
    if not _live_children_of(reaped_pid, reaped_token):
        return None
    # A live child outlived the whole window without claiming the pod, and the
    # caller now drains the Job it is in. Said once, in the pod's own log, so a
    # restart that went down reads as this and not as a successor that crashed.
    print(
        f"kirocrew-pod: no restart successor claimed the pod within "
        f"{SUCCESSOR_ADOPT_TIMEOUT_SECS:.0f}s of gateway pid {reaped_pid} exiting; "
        "stopping the processes it left"
    )
    return None


def _wait_for_pid(pid: int, token: str, *, on_poll: Callable[[], None] | None = None) -> None:
    """Block until *pid* stops being the process *token* named.

    The adopted successor was not spawned by this process, so there is no
    ``Popen`` to wait on and the only portable answer is to poll its identity.
    :func:`_still_alive` is the predicate for the reason it documents: the
    creation token alone would keep matching a corpse.

    *on_poll* runs once per iteration WHILE the target is alive. The supervisor
    uses it to keep the handoff marker fresh: detection here lags death by up to
    the poll interval, so a marker re-stamped only after this returns leaves that
    lag unprotected, and on a 2nd+ handoff the previous stamp is long stale. A
    marker refreshed from inside the poll cannot open that gap, and it still goes
    stale on its own once the supervisor itself dies -- which is what keeps a dead
    supervisor from wedging `pod down` forever.
    """
    while _still_alive(pid, token):
        if on_poll is not None:
            on_poll()
        time.sleep(0.5)


def _refresh_handoff_if_stale(cfg: PodConfig, name: str) -> None:
    """Re-stamp the handoff marker only as it approaches its freshness bound.

    Called from the successor poll, which runs twice a second for the whole life of
    an adopted gateway -- days, on a long-lived pod. Writing every iteration would
    be two file writes a second forever to keep a value that only has to stay
    younger than SUCCESSOR_ADOPT_TIMEOUT_SECS + 5. Refreshing at half that bound
    keeps the same guarantee (the marker is never within a poll interval of going
    stale while the supervisor lives) at one write per ~17s.

    Best-effort by design: this is the REFRESH, and a failure here only shortens the
    protection the next poll re-establishes. The publication that must be judged is
    `_begin_handoff`'s, whose verdict the caller acts on.
    """
    marker = handoff_marker_path(cfg, name)
    try:
        age = time.time() - marker.stat().st_mtime
    except OSError:
        # Unreadable or absent: re-publishing is the safe direction, and an
        # unreadable marker already counts as a live handoff to `stop`.
        age = None
    if age is None or age >= (SUCCESSOR_ADOPT_TIMEOUT_SECS + _HANDOFF_FRESHNESS_MARGIN_SECS) / 2:
        _begin_handoff(cfg, name)


def supervise_gateway(
    cfg: PodConfig,
    name: str,
    bin_path: Path,
    argv: list[str],
    env: dict[str, str],
    *,
    gateway_pid_record: Path,
) -> int:
    """Contain the suspended gateway before publishing and resuming it.

    The CLI reservation was claimed by this process at the top of the boot
    (``runs.claim`` in ``runtime_boot.boot``), independently of the CLI name
    mutex; this only checks
    the claim is its own. All restart descendants inherit the lifetime Job,
    including branches whose intermediaries disappear before either supervisor
    or stop can observe them. Gateway sidecars still select the serving gateway;
    they never certify drain. The terminal receipt is published only after the
    final kernel-zero proof, with no further gateway spawn/resume possible from
    this invocation.
    """
    record = runs.own_claim(cfg, name)
    with jobs.PodJob.create() as job:
        proc = None
        try:
            proc = subprocess.Popen(
                [str(bin_path), *argv],
                env=env,
                creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED,
                close_fds=False,
            )
            native = int(getattr(proc, "_handle"))
            job.assign_suspended(native)
            identity = jobs.pc._windows_process_handle_identity(native)
            if identity is None or identity[0] != proc.pid or identity[2] is not None:
                raise OSError("the suspended gateway has no provable creation identity")
            # Resource ceilings remain optional and use the existing settings;
            # the separate lifetime Job is mandatory and already contains it.
            apply_windows_resource_ceiling(proc.pid)
            record_supervised_pid(cfg, name, proc.pid)
            record = runs.ready(cfg, name, record, job.name, (proc.pid, str(identity[1])))
            if not resume_process_main_thread(proc.pid):
                raise OSError("the contained gateway could not be resumed")
            rc = proc.wait()
            protected = _begin_handoff(cfg, name)
            reaped_pid, reaped_token = proc.pid, str(identity[1])
            named = run_marker.read_pid_record_path(gateway_pid_record)
            if named is not None and named[0] != proc.pid and not pid_exists(named[0]):
                reaped_pid, reaped_token = named
            while protected:
                successor = _await_successor(gateway_pid_record, reaped_pid, reaped_token)
                if successor is None:
                    break
                token = process_start_time(successor)
                if not token:
                    raise OSError("restart successor identity is unavailable")
                handle = jobs.open_identity(successor, token)
                if handle is None:
                    break
                try:
                    if not job.contains(handle):
                        raise OSError("restart successor is outside this pod's lifetime Job")
                    record_supervised_pid(cfg, name, successor)
                    _wait_for_pid(
                        successor, token, on_poll=lambda: _refresh_handoff_if_stale(cfg, name)
                    )
                finally:
                    jobs.close_identity(handle)
                reaped_pid, reaped_token = successor, token
                protected = _begin_handoff(cfg, name)
            return rc
        except (OSError, ValueError, AttributeError) as exc:
            print(f"FATAL: Windows pod lifetime containment refused: {exc}")
            return EXIT_REFUSED_UNRECOVERABLE
        finally:
            try:
                # Before the drain: no successor is awaited past this point, and
                # the liveness readers count a present marker as a restart.
                _end_handoff(cfg, name)
                # This also covers an assignment failure: the original Popen
                # handle owns the still-suspended child, without a PID fallback.
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=10)
                job.terminate_and_wait(timeout=STOP_TIMEOUT_SECS)
                clear_supervised_pid(cfg, name)
                if record["state"] == "ready":
                    runs.drained(cfg, name, record)
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                # Keep the run descriptor: a consumer can retry the exact Job,
                # but must never infer completion from this publisher's exit, and
                # the boot must not publish a `finished` receipt over it.
                print(f"FATAL: Windows pod drain remains unproven: {exc}")
                raise DrainUnproven(str(exc)) from exc


# Probes
def _handoff_in_progress(cfg: PodConfig, name: str) -> bool:
    """Whether pod *name*'s supervisor is waiting for, or serving, a restart successor.

    :func:`supervise_gateway` publishes the handoff marker when a gateway exits and
    retracts it when it stops doing either. Until it adopts the successor the pid
    record names the gateway that exited, so the pid alone reads a restarting pod
    as stopped. The marker counts while it is younger than the adoption window
    plus its margin and the `ready` run's supervisor, which wrote it, is still that
    process: a marker left by a supervisor that died, or one older than that, does
    not. Only the marker's age is read, never its body, which a rewrite truncates
    before it writes. ``main_pid`` does not read it: no process is proven to hold
    the port yet.
    """
    try:
        age = time.time() - handoff_marker_path(cfg, name).stat().st_mtime
        record = runs.read(cfg, name)
    except (OSError, ValueError):
        return False
    if age >= SUCCESSOR_ADOPT_TIMEOUT_SECS + _HANDOFF_FRESHNESS_MARGIN_SECS:
        return False
    return record is not None and record["state"] == "ready" and _still_alive(*record["publisher"])


def is_active(cfg: PodConfig, name: str) -> bool:
    """Whether this pod has a live gateway process, or is between two in a restart.

    Answered from the supervised pid record and the handoff marker, not from
    ``schtasks /Query``: the query's ``Status`` column is localized, so keying on
    it would report every pod down on a non-English Windows — and that is the
    fail-OPEN direction, where teardown deletes a live pod's HOME.
    """
    return supervised_pid(cfg, name) is not None or _handoff_in_progress(cfg, name)


def unsupervised_reason(cfg: PodConfig, name: str) -> str | None:
    """Why a live gateway of pod *name* must not be adopted, or None when it may.

    A serving gateway is adoptable only while the `ready` run that contains it
    still names a live supervisor. Once that supervisor is gone the job name died
    with its handle, so `stop` cannot drain the gateway, and a token minted for it
    would hand out a credential to a process nothing contains. A missing,
    unreadable or non-`ready` record, or a publisher identity that cannot be
    queried, is not proof of a supervisor either.
    """
    try:
        record = runs.read(cfg, name)
        if record is None or record["state"] != "ready":
            return "no published run names a live supervisor for it"
        publisher_pid, publisher_token = record["publisher"]
        handle = jobs.open_identity(publisher_pid, publisher_token)
        if handle is None:
            return f"its supervisor (pid {publisher_pid}) is gone"
        try:
            if jobs.wait_identity(handle, timeout=0):
                return f"its supervisor (pid {publisher_pid}) has exited"
        finally:
            jobs.close_identity(handle)
    except (OSError, ValueError) as exc:
        return f"its supervisor cannot be verified ({exc})"
    return None


def main_pid(cfg: PodConfig, name: str) -> int | None:
    """PID of this pod's own gateway, or ``None`` when it is not running.

    The Windows counterpart of systemd's ``MainPID``, and the identity
    ``runtime.port_owner`` compares a port's listener against. The wrapper's
    ``supervise_gateway`` writes it and the creation-time token proves it still
    names the same process (see :func:`supervised_pid`).

    Cannot raise the "could not ask" error its two siblings can, because there
    is nothing to ask: the record either proves a pid or it does not. That makes
    ``None`` unambiguous here in a way it is not on the other backends.
    """
    return supervised_pid(cfg, name)


def _boot_in_progress(cfg: PodConfig, name: str) -> bool:
    """Whether a claimed boot's producer is still alive, before any gateway pid.

    The producer validates the checkout and seeds HOME before it spawns the
    gateway, so a caller that refuses under a live pod (worktree removal) must
    refuse here too. A record or identity that cannot be read counts as a boot in
    progress: the answer guards a deletion.
    """
    try:
        record = runs.read(cfg, name)
        if record is None or record["state"] != "preparing":
            return False
        handle = jobs.open_identity(*record["publisher"])
        if handle is not None:
            jobs.close_identity(handle)
    except (OSError, ValueError):
        return True
    return handle is not None


def unit_state(cfg: PodConfig, name: str) -> tuple[str, int]:
    """``(state, restarts)`` shaped like the systemd backend's return.

    Task Scheduler neither restarts a crashed pod nor exposes a restart counter,
    so the pair is derived from facts the wrapper records: the supervised pid,
    the handoff marker, and the exit code of the last boot.

    * a live pid, a boot whose producer is still alive, or a restart whose
      supervisor awaits its successor -> ``("active", 0)``
    * no pid and a NON-ZERO recorded result -> ``("failed", 1)``
    * anything else -> ``("inactive", 0)``

    The synthetic ``1`` is the same device the launchd backend uses: it is the
    CRASH SIGNAL ``_wait_healthy`` stops waiting on, not a tally, so it must
    never be shown to a user as a restart count.
    """
    # Boot first: the producer records the gateway pid BEFORE it publishes
    # `ready`, so a read that misses `preparing` then finds the pid.
    if _boot_in_progress(cfg, name) or is_active(cfg, name):
        return "active", 0
    rc = last_result(cfg, name)
    if rc is not None and rc != 0:
        return "failed", 1
    return "inactive", 0


def active_names(cfg: PodConfig) -> set[str]:
    """Names of pods with a live gateway process, a restart in progress or a boot
    still in progress.

    Enumerates this plane's pid and run records instead of listing tasks. A full
    ``schtasks /Query /FO CSV`` dump would have to be filtered on a localized
    status column, and it would also count a task that exists but whose process
    is gone — which systemd's ``--state=active`` filter excludes for us. A boot
    has no pid record until its gateway spawns, yet it is already using the
    checkout, so its run record counts too (the same answer as :func:`unit_state`).
    """
    prefix = f"{cfg.unit_prefix}."
    candidates: set[str] = set()
    try:
        for suffix in (".winrun", ".winpid"):
            for path in cfg.pods_dir.glob(f"{prefix}*{suffix}"):
                candidates.add(path.name[len(prefix) : -len(suffix)])
    except OSError:
        return set()
    return {
        name
        for name in candidates
        if name and (_boot_in_progress(cfg, name) or is_active(cfg, name))
    }


def journal_mark(cfg: PodConfig, name: str) -> dict[str, int]:
    """Where the next start's output begins in each pod log file.

    The wrapper appends (``>>``) every boot to the same two files, so a tail
    read after a failed start also returns earlier starts' lines. Taken just
    before ``start``, this mark lets ``recent_journal`` return only what the
    current start wrote. A missing file marks at 0.
    """
    return log_mark.mark(log_paths(cfg, name))


def _read_since(path: Path, offset: int) -> str:
    """Text appended to *path* past *offset*; the whole file if it shrank."""
    data = log_mark.read_since(path, offset)
    return data.decode("utf-8", errors="replace")


def recent_journal(
    cfg: PodConfig, name: str, lines: int = 50, since: dict[str, int] | None = None
) -> str:
    """The journal stand-in: the tail of this pod's own stderr/stdout files.

    With *since* (a ``journal_mark``), only lines written after that mark are
    returned, so an earlier start's ``FATAL`` is never shown as this start's
    cause.
    """
    out_log, err_log = log_paths(cfg, name)
    chunks: list[str] = []
    for path in (err_log, out_log):
        try:
            if since is None:
                text = path.read_text(encoding="utf-8", errors="replace")
            else:
                text = _read_since(path, since.get(path.name, 0))
        except OSError:
            continue
        tail = text.splitlines()[-lines:]
        if tail:
            chunks.append(f"== {path.name} ==\n" + "\n".join(tail))
    if not chunks:
        if since is not None:
            return (
                f"no pod log from this start at {err_log.parent}: the boot wrote "
                "nothing before it ended. Earlier starts' output is in "
                f"`kirocrew pod logs {name}` and is not the cause of this one."
            )
        return (
            f"no pod log yet at {err_log.parent} — Task Scheduler has no journal, "
            "so a pod that never started writes nothing here."
        )
    return "\n\n".join(chunks)
