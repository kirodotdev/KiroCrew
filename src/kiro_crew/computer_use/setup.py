"""Computer Use setup: one state machine over install, session and a check.

The dashboard's setup route calls exactly two functions, both blocking, bounded
and never raising:

* :func:`get_setup_status` reads state (install record, in-flight install, the
  session, persisted progress) and NEVER starts the driver;
* :func:`run_setup_action` runs one owner action (``install``, ``verify``,
  ``restart_driver``, ``reset``, ``use_builtin_driver``,
  ``start_private_desktop``, ``stop_private_desktop``) and returns the same
  document.

Nothing here enables the feature. The keystone enable stays the existing
owner-only write. On the upstream driver ``ready`` requires BOTH the keystone
and a passed ``verify`` against the binary that is installed now. ``verify`` is
non-destructive: it lists windows, reads one accessibility tree, takes one
capture inline and only measures it (no file is written), and confirms the
runtime answers its health report. It never clicks or types.

The built-in Linux and macOS drivers run a desktop check of their own
(:mod:`desktop_check`): one permitted window's tree and one measured capture,
recorded per desktop and Kiro Crew version in
``<data-home>/computer-use/desktop-check.json`` (:mod:`check_record`). Their
``ready`` needs the keystone, a supported session and a passed record for the
desktop the session names now. On macOS that desktop is the install running the
check and the app macOS holds responsible for it
(``desktop_session.macos_check_identity``), the capture is measured in memory
(``capture_macos.measure_snapshot_image``), and the check is bounded by
:data:`MACOS_CHECK_TIMEOUT_SECS`, because a direct capture on macOS 15 and later can
wait while macOS asks whether the responsible app may capture the screen. The
built-in Windows driver has no desktop check yet: its ``ready`` means only that the
keystone is on and the desktop session is supported, and its ``verify`` step is
``not_applicable`` in every outcome. ``driver.healthy`` is false on every native
driver, and ``restart_driver``, like ``verify`` on native Windows, only returns the
document there: neither ever builds the supervisor or runs a leftover upstream
install. The check runs only on the owner's ``verify`` action, never on a status read.

On a Linux gateway with no desktop session the document also carries the private
desktop's block (:mod:`private_desktop_setup`), and its state decides the
document's until the desktop runs under the native driver; from there the desktop
check decides, as on any desktop, and that check starts the desktop while the key
is on. Only its two actions write the key: Start turns it on (with the native
driver) and Stop turns it off. Stop also runs under the organization's policy, as
``reset`` does.

Progress (the last step, the last upstream check's outcome) persists in
``<data-home>/computer-use/setup-state.json``; an install's failure or block is
kept in memory for the gateway's life. Closing the dialog loses nothing.

The upstream driver (Linux and Windows) walks ``install``, ``session``,
``verify``, ``ready``; native Linux and macOS walk ``verify``, ``ready``; native
Windows walks ``ready`` alone, and a native session failure marks ``ready``
failed. The upstream driver is not offered on macOS:
choosing it there reports ``unsupported``. The document carries no macOS
grant readings: Settings shows the config route's out-of-process probe. A status
read never captures and never prompts: on macOS its one framework call reads the
session dictionary, and two libproc reads name the app macOS holds responsible for
this process; only the owner's check captures.
The dialog's permission steps, and its one restart after a Screen Recording grant,
show only where this document stands at the native macOS ``verify`` step (current
or failed, so no check runs and none passed). A plain ``ready`` is a passed check
for this install under the app that holds its grants now, which no advisory grant
reading overrides.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.computer_use import check_record, desktop_session
from kiro_crew.computer_use import private_desktop_setup as private_setup
from kiro_crew.computer_use.driver_runtime import install as install_mod
from kiro_crew.computer_use.driver_runtime.pin import DRIVER_VERSION, OS_MACOS, asset_for
from kiro_crew.computer_use.types import (
    DRIVER_AUTO,
    DRIVER_CHOICES,
    DRIVER_NATIVE,
    DRIVER_UPSTREAM,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_UNSUPPORTED,
    PLATFORM_WINDOWS,
    STATE_KEY_DRIVER,
)
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

# ── wire vocabulary (DECISIONS D5) ──

DISABLED = "disabled"
NOT_CONFIGURED = "not_configured"
INSTALLING = "installing"
INSTALL_FAILED = "install_failed"
VALIDATING = "validating"
READY = "ready"
TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
UNSUPPORTED = "unsupported"
ERROR = "error"

STATES: tuple[str, ...] = (
    DISABLED,
    NOT_CONFIGURED,
    INSTALLING,
    INSTALL_FAILED,
    VALIDATING,
    READY,
    TEMPORARILY_UNAVAILABLE,
    UNSUPPORTED,
    ERROR,
)

#: States that mean something is wrong now. Each carries a ``problem``
#: (``{code, message, recoverable}``); every other state carries ``problem: None``.
#: ``limitations`` is for standing platform limits only, never a failure reason.
FAILURE_STATES: frozenset[str] = frozenset(
    {
        INSTALL_FAILED,
        TEMPORARILY_UNAVAILABLE,
        UNSUPPORTED,
        ERROR,
    }
)

#: The open-source driver's last limitation on Linux and Windows, where ``driver:
#: upstream`` selects it: it is being retired, and ``auto`` is the way off it.
LIMIT_UPSTREAM_RETIRING = (
    "the open-source driver will be removed in a coming release: set the computer-use "
    "driver to auto to use Kiro Crew's built-in driver, and report anything it cannot do"
)

PROBLEM_NO_NATIVE_DRIVER = "no_native_driver"
PROBLEM_UNSUPPORTED_PLATFORM = "unsupported_platform"
PROBLEM_NO_DESKTOP_SESSION = "no_desktop_session"
PROBLEM_UNSUPPORTED_SESSION = "unsupported_session"
PROBLEM_INSTALL_FAILED = "install_failed"
PROBLEM_INSTALL_BLOCKED = "install_blocked"
PROBLEM_LAUNCH_BLOCKED = "launch_blocked"
PROBLEM_CRASH_LOOP = "crash_loop"
PROBLEM_DRIVER_CHECK_FAILED = "driver_check_failed"
PROBLEM_VERIFY_FAILED = "verify_failed"
#: Native macOS: the last check had not ended, so it may still wait on a question
#: macOS shows (its bound passed, or a click found it running). Not a failure of the
#: grants: the way on is to answer macOS, then run the check.
PROBLEM_VERIFY_WAITING = "verify_waiting"
#: Native Linux: a supported desktop no check record can name, so none is kept for it.
PROBLEM_UNNAMED_DESKTOP = "unnamed_desktop"
PROBLEM_STATUS_UNREADABLE = "status_unreadable"
PROBLEM_KEYSTONE_UNREADABLE = "keystone_unreadable"
PROBLEM_ACTION_FAILED = "action_failed"

#: Every problem code the document can carry (the HTTP handler allowlists these).
PROBLEM_CODES: tuple[str, ...] = (
    PROBLEM_NO_NATIVE_DRIVER,
    PROBLEM_UNSUPPORTED_PLATFORM,
    PROBLEM_NO_DESKTOP_SESSION,
    PROBLEM_UNSUPPORTED_SESSION,
    PROBLEM_INSTALL_FAILED,
    PROBLEM_INSTALL_BLOCKED,
    PROBLEM_LAUNCH_BLOCKED,
    PROBLEM_CRASH_LOOP,
    PROBLEM_DRIVER_CHECK_FAILED,
    PROBLEM_VERIFY_FAILED,
    PROBLEM_VERIFY_WAITING,
    PROBLEM_UNNAMED_DESKTOP,
    PROBLEM_STATUS_UNREADABLE,
    PROBLEM_KEYSTONE_UNREADABLE,
    PROBLEM_ACTION_FAILED,
    *private_setup.PROBLEM_CODES,
)
#: Problems no action in this dialog can clear (another OS or desktop is needed).
_UNRECOVERABLE = frozenset(
    {
        PROBLEM_NO_NATIVE_DRIVER,
        PROBLEM_UNSUPPORTED_PLATFORM,
        PROBLEM_UNSUPPORTED_SESSION,
        *private_setup.UNRECOVERABLE,
    }
)

ACTIONS: tuple[str, ...] = (
    "install",
    "verify",
    "restart_driver",
    "reset",
    "use_builtin_driver",
    *private_setup.ACTIONS,
)

TEXT_TURN_ON = "Turn on Computer Use to let the agent use your desktop."

STEP_DONE = "done"
STEP_CURRENT = "current"
STEP_PENDING = "pending"
STEP_FAILED = "failed"
STEP_NA = "not_applicable"

PROGRESS_FILE = "setup-state.json"

#: Platforms whose built-in driver runs a desktop check before it reads ready.
DESKTOP_CHECK_PLATFORMS = (PLATFORM_LINUX, PLATFORM_MACOS)
#: Longest the macOS desktop check holds the ``verify`` action. A capture can wait
#: while macOS shows its question about direct screen capture; past this the check
#: is recorded as timed out, and an answer that comes later is still recorded.
MACOS_CHECK_TIMEOUT_SECS = 20.0
ERR_MACOS_CHECK_TIMED_OUT = (
    "the check did not finish within {secs:g} seconds; if macOS asked whether this "
    "app may capture the screen, answer it, then check again"
)
ERR_MACOS_CHECK_STILL_WAITING = (
    "the last check is still waiting for macOS; answer any question macOS shows, "
    "then check again"
)

_lock = threading.Lock()
_verify_running = threading.Event()
_install_thread: "threading.Thread | None" = None


@dataclass(frozen=True)
class _MacosCheck:
    """The last macOS desktop check a click started.

    Its worker records the outcome under *settle*, then sets *finished*. A later
    click reads *finished* under the same lock, so a check that has recorded is
    never taken for one still waiting, though its thread has not ended yet.
    """

    finished: threading.Event
    settle: threading.Lock


_macos_check: "_MacosCheck | None" = None


# ── context ──


def _home(home: "str | os.PathLike[str] | None") -> Path:
    if home is not None:
        return Path(home)
    from kiro_crew.config.paths import data_home

    return Path(data_home())


def _platform() -> str:
    """This OS as the document names it; ``unknown`` for one with no driver."""
    from kiro_crew.computer_use import backend as backend_mod

    platform = backend_mod.platform_id_for_current_os()
    return "unknown" if platform == PLATFORM_UNSUPPORTED else platform


def _os_of(platform: str) -> str:
    return {PLATFORM_LINUX: "linux", PLATFORM_MACOS: OS_MACOS, PLATFORM_WINDOWS: "windows"}.get(
        platform, platform
    )


def _keystone() -> dict:
    from kiro_crew.computer_use import enable_state

    return enable_state.load_state()


#: Platforms where ``auto`` is the native (Kiro Crew's own) desktop driver.
NATIVE_DRIVER_PLATFORMS: frozenset[str] = frozenset(
    {PLATFORM_LINUX, PLATFORM_MACOS, PLATFORM_WINDOWS}
)


def effective_driver(choice: str) -> str:
    """``upstream`` or ``native`` under the owner's *choice*, on every platform.

    ``auto`` and ``native`` are the native driver. Only an explicit ``upstream``
    selects the open-source driver, on Linux and Windows; on macOS, where it is
    not offered, :func:`build_status` reports it as ``unsupported``.
    """
    if choice == DRIVER_UPSTREAM:
        return DRIVER_UPSTREAM
    return DRIVER_NATIVE


# ── persisted progress ──


def _progress_path(home: Path) -> Path:
    return install_mod.runtime_root(home) / PROGRESS_FILE


def load_progress(home: Path, *, for_update: bool = False) -> dict[str, Any]:
    """Read the setup progress file; ``{}`` when it is missing or not a JSON object.

    With *for_update* (the base of a rewrite) only a missing file reads as empty:
    any other read error propagates, so a transient EACCES/EIO abandons the
    update instead of publishing an empty document over the saved progress.
    """
    try:
        text = _progress_path(home).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        if for_update:
            raise
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def save_progress(home: Path, data: dict[str, Any]) -> None:
    path = _progress_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    replace_with_retry(tmp, path)


def _update_progress(home: Path, **changes: Any) -> dict[str, Any]:
    with _lock:
        data = load_progress(home, for_update=True)
        data.update(changes)
        save_progress(home, data)
        return data


# ── the document ──


def _step(step_id: str, status: str) -> dict[str, Any]:
    return {"id": step_id, "status": status}


def _verified_for_current_install(
    progress: dict[str, Any], state: install_mod.InstallState
) -> "bool | None":
    """True / False for a check on THIS binary, ``None`` when it was never run on it."""
    verify = progress.get("verify")
    if not isinstance(verify, dict) or verify.get("binary_sha256") != state.binary_sha256:
        return None
    return verify.get("ok") is True


def build_status(
    *,
    platform: str,
    choice: str,
    keystone_enabled: bool,
    locked: bool,
    install_state: install_mod.InstallState,
    install_progress: dict[str, Any],
    session: desktop_session.SessionInfo,
    progress: dict[str, Any],
    supervisor_status: "dict[str, Any] | None" = None,
    verifying: bool = False,
    has_asset: bool = True,
    check: "check_record.CheckEntry | None" = None,
    private: "private_setup.View | None" = None,
) -> dict[str, Any]:
    """The setup document from already-read inputs. Pure; every branch is unit-tested.

    *check* is the native driver's recorded desktop check (Linux, macOS) for the
    desktop *session* names, on this version, or ``None`` when it never ran there.
    *private* is the private desktop's view on a Linux gateway it applies to: the
    document then carries its block, and its state decides the document's unless the
    desktop runs under the native driver, where the desktop check decides as on any
    desktop.
    """
    sup_blocked = str((supervisor_status or {}).get("blocked") or "")
    install_blocked = (
        str(install_progress.get("blocked") or "")
        if not install_state.installed and not install_progress.get("running")
        else ""
    )
    #: How the system stopped the upstream driver at launch (endpoint security
    #: software), from this gateway's supervisor or the failed install.
    blocked = sup_blocked or install_blocked
    kind = effective_driver(choice)
    macos = platform == PLATFORM_MACOS
    sup = supervisor_status or {}
    # The install, its check and its supervisor belong to the upstream driver: a
    # leftover install says nothing about the native driver's health.
    upstream_installed = kind == DRIVER_UPSTREAM and install_state.installed
    verified = (
        _verified_for_current_install(progress, install_state) if upstream_installed else None
    )
    healthy = bool(
        upstream_installed and verified and sup.get("state") not in ("crash_loop", "unavailable")
    )
    doc: dict[str, Any] = {
        "state": NOT_CONFIGURED,
        "platform": platform,
        "driver": {
            "kind": kind,
            "version": DRIVER_VERSION if kind == DRIVER_UPSTREAM else "",
            "installed": bool(install_state.installed),
            "healthy": healthy,
        },
        "choice": choice,
        "session": session.as_dict(),
        "capabilities": dict(session.capabilities) or dict(desktop_session.NO_CAPS),
        "limitations": list(session.limitations),
        "steps": [],
        "user_action": "",
        "problem": None,
        "progress": {"last_step": str(progress.get("last_step") or "")},
        "blocked": blocked,
    }
    blocked_text = install_mod.blocked_message(blocked) if blocked else ""
    if install_progress.get("running"):
        doc["progress"]["install_stage"] = install_progress.get("stage", "")
        doc["progress"]["bytes_done"] = install_progress.get("bytes_done", 0)
        doc["progress"]["bytes_total"] = install_progress.get("bytes_total", 0)

    order = ["install", "session", "verify", "ready"]
    status_of = {name: STEP_PENDING for name in order}
    #: Steps not yet done even though a later step is the current or failed one.
    held: set[str] = set() if install_state.installed else {"install"}

    def finish(
        state: str,
        user_action: str = "",
        current: str = "",
        failed: str = "",
        *,
        problem: str = "",
        detail: str = "",
    ) -> dict[str, Any]:
        doc["state"] = state
        doc["user_action"] = user_action
        if state in FAILURE_STATES:
            # The failure reason travels here, never in ``limitations``.
            code = problem or PROBLEM_DRIVER_CHECK_FAILED
            message = detail or user_action
            doc["problem"] = {
                "code": code,
                "message": message,
                "recoverable": code not in _UNRECOVERABLE,
            }
            # A session limit that IS the failure (Session 0, no X server) is shown
            # once, as the problem.
            doc["limitations"] = [item for item in doc["limitations"] if item != message]
        reached = True
        for name in order:
            if name == failed:
                status_of[name] = STEP_FAILED
                reached = False
            elif name == current:
                status_of[name] = STEP_CURRENT
                reached = False
            elif (
                reached
                and status_of[name] == STEP_PENDING
                and (current or failed)
                and name not in held
            ):
                status_of[name] = STEP_DONE
        if not current and not failed and state == READY:
            for name in order:
                # A step that does not apply never ran, so it is never done.
                if status_of[name] != STEP_NA:
                    status_of[name] = STEP_DONE
        doc["steps"] = [_step(n, status_of[n]) for n in order]
        return doc

    if private is not None:
        doc["private_desktop"] = dict(private.block)
        # The organization's policy answers first, as below.
        decided = (
            None if locked else _private_outcome(private, kind, keystone_enabled, session, check)
        )
        if decided is not None:
            order = ["verify", "ready"]
            status_of = {name: STEP_PENDING for name in order}
            held.add("verify")
            if verifying:
                # A running check has not failed, and a Start now would only be refused.
                return finish(VALIDATING, "", current="verify")
            return finish(
                decided.state,
                decided.user_action,
                decided.current,
                decided.failed,
                problem=decided.problem,
                detail=decided.detail,
            )

    # The native driver has no install or driver-owned permission step here, and a
    # failed session is the ready step's. Native Linux and macOS run a desktop
    # check; on Windows the verify step does not apply in any outcome.
    if kind == DRIVER_NATIVE:
        checks = platform in DESKTOP_CHECK_PLATFORMS
        order = ["verify", "ready"]
        status_of = {"verify": STEP_PENDING if checks else STEP_NA, "ready": STEP_PENDING}
        if checks and not (check is not None and check.passed):
            # A check that never passed here was never done, whatever comes after it.
            held.add("verify")
        if platform not in NATIVE_DRIVER_PLATFORMS and not checks:
            # No native driver exists for an OS we do not know: the backend refuses every call.
            doc["driver"]["installed"] = False
            doc["capabilities"] = dict(desktop_session.NO_CAPS)
            return finish(
                UNSUPPORTED,
                "This operating system has no built-in driver.",
                failed="ready",
                problem=PROBLEM_NO_NATIVE_DRIVER,
            )
        doc["driver"]["installed"] = True
        if platform == PLATFORM_WINDOWS:
            # The session's capabilities and limitation describe the upstream driver,
            # which delivers input in the background. ``doc["capabilities"]`` is a
            # copy, so this write leaves the session's own mapping alone. The
            # built-in Windows driver has no per-process input: a
            # key press goes to the operator's keyboard focus, taken first for an
            # addressed element (``WindowsBackend._focus``). So it never claims
            # background input, and the upstream driver's background-click line is
            # not its limit. The localized capability row carries the fact; no
            # English line is added here.
            doc["capabilities"]["background_input"] = False
            doc["limitations"] = [
                item
                for item in doc["limitations"]
                if item != desktop_session.LIMIT_WINDOWS_BACKGROUND_SURFACES
            ]
        if locked:
            return finish(DISABLED, "Computer use is turned off by your organization's policy.")
        if not session.supported:
            # No desktop session: the native driver cannot work either.
            unavailable = session.kind in (desktop_session.KIND_SESSION0, desktop_session.KIND_NONE)
            return finish(
                TEMPORARILY_UNAVAILABLE if unavailable else UNSUPPORTED,
                session.limitations[0] if session.limitations else session.detail,
                failed="ready",
                problem=PROBLEM_NO_DESKTOP_SESSION if unavailable else PROBLEM_UNSUPPORTED_SESSION,
            )
        if platform == PLATFORM_LINUX and not session.check_identity:
            from kiro_crew.computer_use import linux_session

            # No record can name this Linux desktop, so a check here would never be
            # found again: setup asks for none and never says Ready. Check again
            # re-reads. A supported macOS session always names its install.
            return finish(
                ERROR,
                linux_session.LIMIT_UNNAMED_DESKTOP,
                failed="verify",
                problem=PROBLEM_UNNAMED_DESKTOP,
            )
        if checks:
            # Ready means a passed check for this desktop on this version.
            if verifying:
                return finish(VALIDATING, "", current="verify")
            if check is None:
                return finish(NOT_CONFIGURED, "Run the desktop check.", current="verify")
            if not check.passed:
                no_apps = private is not None and private_setup.check_problem(check.detail)
                # A check that had not ended says nothing about the grants yet.
                return finish(
                    ERROR,
                    (
                        "Answer any question macOS shows, then check again."
                        if check.waiting
                        else "Fix the reason above, then check again."
                    ),
                    failed="verify",
                    problem=(
                        PROBLEM_VERIFY_WAITING
                        if check.waiting
                        else no_apps or PROBLEM_VERIFY_FAILED
                    ),
                    detail=check.detail,
                )
        if not keystone_enabled:
            return finish(DISABLED, TEXT_TURN_ON, current="ready")
        return finish(READY)

    if macos:
        # The upstream driver is not offered on macOS: the backend refuses every
        # call, so nothing here may read as installable or working.
        from kiro_crew.computer_use import backend as backend_mod

        order = ["verify", "ready"]
        status_of = {name: STEP_PENDING for name in order}
        doc["driver"].update(installed=False, healthy=False, version="")
        doc["capabilities"] = dict(desktop_session.NO_CAPS)
        return finish(
            UNSUPPORTED,
            backend_mod.MACOS_UPSTREAM_REASON,
            failed="verify",
            problem=PROBLEM_UNSUPPORTED_PLATFORM,
        )
    if not has_asset:
        doc["capabilities"] = dict(desktop_session.NO_CAPS)
        return finish(
            UNSUPPORTED,
            "This operating system has no driver for Computer Use.",
            failed="install",
            problem=PROBLEM_UNSUPPORTED_PLATFORM,
        )
    doc["limitations"].append(LIMIT_UPSTREAM_RETIRING)
    if locked:
        return finish(DISABLED, "Computer use is turned off by your organization's policy.")
    # Session first: installing into a session that can never drive the desktop
    # would only add a step that cannot help.
    if not session.supported:
        first = "session"
        if session.kind in (desktop_session.KIND_SESSION0, desktop_session.KIND_NONE):
            return finish(
                TEMPORARILY_UNAVAILABLE,
                session.limitations[0] if session.limitations else session.detail,
                failed=first,
                problem=PROBLEM_NO_DESKTOP_SESSION,
            )
        return finish(
            UNSUPPORTED,
            session.limitations[0] if session.limitations else session.detail,
            failed=first,
            problem=PROBLEM_UNSUPPORTED_SESSION,
        )

    if install_progress.get("running"):
        return finish(INSTALLING, "", current="install")
    if not install_state.installed:
        if install_blocked:
            return finish(
                INSTALL_FAILED, blocked_text, failed="install", problem=PROBLEM_INSTALL_BLOCKED
            )
        install_error = install_progress.get("error")
        if install_error:
            return finish(
                INSTALL_FAILED,
                "Try the install again.",
                failed="install",
                problem=PROBLEM_INSTALL_FAILED,
                detail=str(install_error),
            )
        if install_state.version and install_state.version != DRIVER_VERSION:
            return finish(
                NOT_CONFIGURED,
                f"Update the open-source driver to {DRIVER_VERSION}.",
                current="install",
            )
        return finish(
            NOT_CONFIGURED,
            "Install the open-source driver (downloaded from its official release).",
            current="install",
        )

    if blocked:
        return finish(
            TEMPORARILY_UNAVAILABLE, blocked_text, failed="verify", problem=PROBLEM_LAUNCH_BLOCKED
        )
    if sup.get("state") == "crash_loop":
        return finish(
            TEMPORARILY_UNAVAILABLE,
            "The open-source driver keeps stopping; restart it once the cause is fixed.",
            failed="verify",
            problem=PROBLEM_CRASH_LOOP,
        )
    if sup.get("state") == "unavailable" and sup.get("last_error"):
        return finish(
            ERROR,
            "Reset setup, then install the driver again; your permissions stay.",
            failed="install",
            problem=PROBLEM_DRIVER_CHECK_FAILED,
            detail=str(sup.get("last_error")),
        )

    status_of["session"] = STEP_DONE

    if verifying:
        return finish(VALIDATING, "", current="verify")
    if verified is False:
        verify = progress.get("verify") or {}
        detail = str(verify.get("detail") or "") if isinstance(verify, dict) else ""
        return finish(
            ERROR,
            "Fix the reason above, then check again.",
            failed="verify",
            problem=PROBLEM_VERIFY_FAILED,
            detail=detail,
        )
    if verified is None:
        return finish(NOT_CONFIGURED, "Run the desktop check.", current="verify")
    if not keystone_enabled:
        return finish(DISABLED, TEXT_TURN_ON, current="ready")
    return finish(READY)


def _private_outcome(
    private: private_setup.View,
    kind: str,
    keystone_enabled: bool,
    session: desktop_session.SessionInfo,
    check: "check_record.CheckEntry | None",
) -> "private_setup.Outcome | None":
    """The document's state as the private desktop decides it, or ``None``."""
    if private.on and not keystone_enabled:
        return private_setup.Outcome(DISABLED, TEXT_TURN_ON, current="ready")
    return private_setup.outcome(
        private,
        native=kind == DRIVER_NATIVE,
        session_supported=session.supported,
        checked=check is not None and check.passed,
    )


def _native_linux_session() -> desktop_session.SessionInfo:
    from kiro_crew.computer_use import linux_session

    return linux_session.setup_session_info()


def _session(platform: str, kind: str) -> desktop_session.SessionInfo:
    """The desktop session on *platform* as the *kind* driver claims it."""
    if kind == DRIVER_UPSTREAM:
        from kiro_crew.computer_use.driver_runtime import backend as upstream_mod

        return upstream_mod.detect_session(platform)
    return desktop_session.detect(platform, linux=_native_linux_session)


def _product_version() -> str:
    """Kiro Crew's own version, which a recorded desktop check holds for."""
    import kiro_crew

    return kiro_crew.__version__


def _check_dir(root: Path) -> Path:
    return install_mod.runtime_root(root)


def _native_check(
    root: Path,
    platform: str,
    kind: str,
    session: desktop_session.SessionInfo,
    private: "private_setup.View | None" = None,
) -> "check_record.CheckEntry | None":
    """The native driver's recorded check for the desktop *session* names, on this version.

    While the private desktop is on and waits, no session names it, so its own identity
    does: a check it passed on an earlier start still holds.
    """
    if kind != DRIVER_NATIVE or platform not in DESKTOP_CHECK_PLATFORMS:
        return None
    identity = session.check_identity
    if not identity and private is not None and private.on:
        identity = private_setup.check_identity()
    if not identity:
        return None
    return check_record.lookup(_check_dir(root), identity, _product_version())


def get_setup_status(home: "str | os.PathLike[str] | None" = None) -> dict[str, Any]:
    """The D5 setup document. Never raises; never starts the driver."""
    try:
        root = _home(home)
        from kiro_crew.computer_use import enable_state

        keystone = _keystone()
        sup_status: "dict[str, Any] | None" = None
        from kiro_crew.computer_use.driver_runtime import supervisor as sup_mod

        if sup_mod._shared is not None:
            sup_status = sup_mod._shared.status()
        # Progress before disk: an install writes its record and only then clears
        # ``running``, so a read in the other order can catch the old disk state
        # with ``running`` already off and report a finished install as missing.
        install_progress = install_mod.PROGRESS.snapshot()
        platform = _platform()
        choice = enable_state.driver_choice(keystone)
        kind = effective_driver(choice)
        session = _session(platform, kind)
        private = private_setup.view(keystone)
        return build_status(
            platform=platform,
            choice=choice,
            keystone_enabled=enable_state.is_enabled(keystone),
            locked=enable_state.locked_by_policy(),
            install_state=install_mod.install_state(root),
            install_progress=install_progress,
            session=session,
            progress=load_progress(root),
            supervisor_status=sup_status,
            verifying=_verify_running.is_set(),
            has_asset=asset_for(_os_of(platform)) is not None,
            check=_native_check(root, platform, kind, session, private),
            private=private,
        )
    except Exception as exc:  # noqa: BLE001 - the handler must always get a document
        logger.debug("computer-use setup status failed", exc_info=True)
        return {
            "state": ERROR,
            "platform": _platform(),
            "driver": {"kind": "", "version": DRIVER_VERSION, "installed": False, "healthy": False},
            "session": {"kind": desktop_session.KIND_NONE, "detail": "", "cause": ""},
            "capabilities": dict(desktop_session.NO_CAPS),
            "limitations": [],
            "steps": [],
            "user_action": "Try again.",
            "problem": {
                "code": PROBLEM_STATUS_UNREADABLE,
                "message": f"the setup state could not be read ({exc})",
                "recoverable": True,
            },
            "progress": {"last_step": ""},
            "blocked": "",
        }


# ── actions ──


def _start_install(root: Path) -> None:
    global _install_thread
    if install_mod.PROGRESS.running or (_install_thread is not None and _install_thread.is_alive()):
        return

    def run() -> None:
        try:
            install_mod.install(root)
            _update_progress(root, last_step="install")
            # A running supervisor may still hold a launch-block latch from the
            # driver this install replaced: clear it, so the new one is tried.
            from kiro_crew.computer_use.driver_runtime import supervisor as sup_mod

            if sup_mod._shared is not None:
                sup_mod._shared.restart()
            # The next tool call must build its backend over the new install.
            _reset_backend()
        except install_mod.InstallError:
            # ``install()`` holds the outcome in PROGRESS. A block gets one attempt;
            # the owner decides what to do (allow it, or stay native).
            _update_progress(root, last_step="install")
        except Exception:  # noqa: BLE001
            logger.warning("computer-use driver install failed", exc_info=True)
            _update_progress(root, last_step="install")

    # Mark running before the thread starts so the returned document says so.
    install_mod.PROGRESS.running = True
    install_mod.PROGRESS.stage = install_mod.STAGE_PREPARING
    install_mod.PROGRESS.error, install_mod.PROGRESS.blocked = "", ""
    _install_thread = threading.Thread(target=run, name="cu-driver-install", daemon=True)
    try:
        _install_thread.start()
    except Exception:
        install_mod.PROGRESS.running = False
        raise


def _reset_backend() -> None:
    from kiro_crew.computer_use import backend as backend_mod

    backend_mod.reset_shared_backend()


def _supervisor(root: Path) -> Any:
    from kiro_crew.computer_use.driver_runtime import supervisor as sup_mod

    return sup_mod.get_supervisor(root)


def _denied_window(window: dict[str, Any]) -> bool:
    """True for a window the built-in deny floor names (Kiro Crew's own dashboard)."""
    from kiro_crew.computer_use import enable_state, policy
    from kiro_crew.computer_use.types import AppRef

    ref = AppRef(
        name=str(window.get("app_name") or ""),
        pid=int(window.get("pid") or 0),
        bundle_id=str(window.get("bundle_id") or ""),
        window_title=str(window.get("title") or ""),
    )
    bot_name = enable_state.dashboard_bot_name()
    return policy.denied_rule_for(ref, bot_name) is not None or policy.title_is_denied(
        ref.window_title, bot_name
    )


def _verify(root: Path) -> dict[str, Any]:
    """Non-destructive desktop check: list, read one tree, one capture, health."""
    sup = _supervisor(root)
    state = install_mod.install_state(root)
    detail = ""
    ok = False
    try:
        windows = (
            sup.call("list_windows", {"on_screen_only": True}, timeout=20.0, idempotent=True).get(
                "structuredContent"
            )
            or {}
        ).get("windows") or []
        # Never read a window the built-in deny floor names (Kiro Crew's own
        # dashboard): the check needs any ordinary window, not that one.
        target = next(
            (
                w
                for w in windows
                if isinstance(w, dict) and isinstance(w.get("pid"), int) and not _denied_window(w)
            ),
            None,
        )
        if target is None:
            detail = "no on-screen window was found to read; open any app and check again"
        else:
            from kiro_crew.computer_use.driver_runtime.backend import image_of

            # The capture comes back inline and is only measured: no file the
            # agent's sandbox could read is ever written for it.
            read = sup.call(
                "get_window_state",
                {
                    "pid": target["pid"],
                    "window_id": target.get("window_id"),
                    "tree_format": "elements",
                    "include_screenshot": True,
                    "max_elements": 200,
                },
                timeout=30.0,
                idempotent=True,
            )
            captured = bool(image_of(read))
            if read.get("isError"):
                detail = "the accessibility tree could not be read"
            elif not captured:
                detail = "the window capture produced no image"
            else:
                health = sup.call("health_report", {}, timeout=30.0, idempotent=True)
                overall = (health.get("structuredContent") or {}).get("overall")
                if overall in ("ok", "degraded"):
                    ok = True
                    if overall == "degraded":
                        detail = "the driver reports a degraded desktop; some actions may refuse"
                else:
                    detail = f"the driver health report is {overall or 'unavailable'}"
    except Exception as exc:  # noqa: BLE001 - a failed check is a state, not a crash
        detail = str(exc)
    verify = {"ok": ok, "detail": detail, "at": time.time(), "binary_sha256": state.binary_sha256}
    _update_progress(root, verify=verify, last_step="verify")
    return verify


def _native_verify(root: Path, platform: str) -> None:
    """Run the built-in driver's desktop check and record what came of it.

    The record is the only file written. A session the driver cannot use, or one
    that names no desktop, records nothing: the document already says why.
    """
    from kiro_crew.computer_use import backend as backend_mod
    from kiro_crew.computer_use import desktop_check, enable_state, private_desktop

    if platform == PLATFORM_MACOS:
        _macos_verify(root)
        return
    # While the keystone asks for the private desktop, the check starts it.
    private = private_desktop.wanted()
    if private:
        private_setup.ensure_for_check()
    session = _native_linux_session()
    if not session.supported or not session.check_identity:
        return
    outcome = desktop_check.run(
        backend_mod.get_shared_backend(),
        enable_state.load_policy_config(),
        # A session that claims no capture route (Wayland) is checked on its tree.
        capture=session.capabilities.get("screenshot") is True,
        no_target=private_setup.ERR_NO_APPS if private else desktop_check.ERR_NO_TARGET,
    )
    _record_check(root, session, outcome.passed, outcome.detail)


def _record_check(
    root: Path,
    session: desktop_session.SessionInfo,
    passed: bool,
    detail: str,
    *,
    waiting: bool = False,
) -> None:
    check_record.record(
        _check_dir(root),
        session.check_identity,
        _product_version(),
        passed=passed,
        detail=detail,
        at=time.time(),
        waiting=waiting,
    )


def _wait_for_check(finished: threading.Event, secs: float) -> bool:
    """Whether the macOS check finished within *secs*."""
    return finished.wait(secs)


def _macos_verify(root: Path) -> None:
    """The macOS desktop check, bounded by :data:`MACOS_CHECK_TIMEOUT_SECS`.

    The check runs on a worker of its own and records its own outcome when it
    ends, however late. Past the bound this records a timeout, unless the worker
    has recorded first, so the card leaves Validating while a capture still waits
    on a question macOS shows. A check still waiting from an earlier click starts
    no second one.
    """
    global _macos_check
    from kiro_crew.computer_use import backend as backend_mod
    from kiro_crew.computer_use import capture_macos, desktop_check, enable_state, macos_ffi

    session = desktop_session.detect_macos()
    if not session.supported or not session.check_identity:
        return
    earlier = _macos_check
    if earlier is not None:
        with earlier.settle:
            if not earlier.finished.is_set():
                # Under its lock: the earlier check's own outcome, recorded later,
                # replaces this one.
                _record_check(root, session, False, ERR_MACOS_CHECK_STILL_WAITING, waiting=True)
                return
    settle = threading.Lock()
    finished = threading.Event()
    #: A record the worker could not write, raised here when it finished in time.
    unrecorded: list[Exception] = []

    def work() -> None:
        try:
            # The person's click on a setup step: the one place an accessibility
            # request leaves without the grant. macOS shows its alert here only when
            # this is the gateway's first trust check; once the gate has read the
            # grant, the app is already listed in System Settings, switched off.
            with macos_ffi.ax_setup_click():
                outcome = desktop_check.run(
                    backend_mod.get_shared_backend(),
                    enable_state.load_policy_config(),
                    measure=capture_macos.measure_snapshot_image,
                )
            passed, detail = outcome.passed, outcome.detail
        except Exception as exc:  # noqa: BLE001 - a worker must record, never raise
            logger.debug("the macOS desktop check failed", exc_info=True)
            passed, detail = False, f"the check failed ({type(exc).__name__})"
        with settle:
            # Recorded before it is marked finished, so the action that stops
            # waiting reads this outcome, never the record from before it.
            try:
                _record_check(root, session, passed, detail)
            except Exception as exc:  # noqa: BLE001 - raised by the action that waits
                unrecorded.append(exc)
            finally:
                finished.set()

    worker = threading.Thread(target=work, name="cu-macos-desktop-check", daemon=True)
    worker.start()
    _macos_check = _MacosCheck(finished=finished, settle=settle)
    if _wait_for_check(finished, MACOS_CHECK_TIMEOUT_SECS):
        if unrecorded:
            raise unrecorded[0]
        return
    with settle:
        if not finished.is_set():
            _record_check(
                root,
                session,
                False,
                ERR_MACOS_CHECK_TIMED_OUT.format(secs=MACOS_CHECK_TIMEOUT_SECS),
                waiting=True,
            )


def run_setup_action(action: str, home: "str | os.PathLike[str] | None" = None) -> dict[str, Any]:
    """Run one owner setup action and return the new document. Never raises."""
    try:
        root = _home(home)
        if action not in ACTIONS:
            doc = get_setup_status(root)
            doc["problem"] = {
                "code": PROBLEM_ACTION_FAILED,
                "message": f"unknown setup action {action!r}",
                "recoverable": True,
            }
            return doc
        from kiro_crew.computer_use import enable_state

        if action not in ("reset", private_setup.ACTION_STOP) and enable_state.locked_by_policy():
            # The organization's ceiling turns computer use off: nothing is
            # downloaded or run. Removing what is already there, and stopping the
            # private desktop, stay allowed.
            return get_setup_status(root)
        if action in private_setup.ACTIONS:
            return _private_action(root, action)
        if action == "install":
            _start_install(root)
        elif action == "reset":
            if install_mod.PROGRESS.running or (
                _install_thread is not None and _install_thread.is_alive()
            ):
                # Removing the tree under a running install would fail its final
                # rename and republish an install error over the reset.
                doc = get_setup_status(root)
                doc["problem"] = {
                    "code": PROBLEM_ACTION_FAILED,
                    "message": "the driver is still installing; reset once it finishes",
                    "recoverable": True,
                }
                return doc
            # Remove the driver Kiro Crew installed and start over.
            # ``restart`` stops the child AND clears the launch-block latch; a
            # plain stop would leave the latch refusing the next install's driver.
            sup = _supervisor(root)
            stop = getattr(sup, "restart", None) or getattr(sup, "stop", None)
            if callable(stop):
                stop()
            note = install_mod.uninstall(root)
            _reset_backend()
            logger.info("computer-use setup reset: %s", note)
            with _lock:
                try:
                    _progress_path(root).unlink()
                except FileNotFoundError:
                    pass
            # The last install's outcome goes too, or it would read as a failed
            # or blocked install after the reset.
            install_mod.PROGRESS.error, install_mod.PROGRESS.blocked = "", ""
            install_mod.PROGRESS.stage = ""
        elif action == "use_builtin_driver":
            # The upstream driver cannot run here (the system stopped it at launch,
            # or it is not offered on macOS): go back to ``auto``, which is the
            # built-in driver. Only where a built-in driver exists; nothing is
            # uninstalled.
            if _platform() in NATIVE_DRIVER_PLATFORMS:
                try:
                    set_driver_choice(DRIVER_AUTO)
                except KeystoneUnreadable as exc:
                    return _keystone_unreadable(root, exc)
        elif action in ("verify", "restart_driver"):
            # Both act on the upstream driver, except ``verify`` on the built-in
            # Linux and macOS drivers, which runs that driver's own desktop check.
            # On the native driver a leftover upstream install must never be
            # started by a direct POST.
            platform = _platform()
            native = effective_driver(enable_state.driver_choice(_keystone())) == DRIVER_NATIVE
            if native and action == "verify" and platform in DESKTOP_CHECK_PLATFORMS:
                _verify_running.set()
                try:
                    _native_verify(root, platform)
                finally:
                    _verify_running.clear()
                return get_setup_status(root)
            if native or not install_mod.install_state(root).installed:
                return get_setup_status(root)
            if action == "restart_driver":
                # The owner's explicit retry after a launch block: ``restart``
                # clears the supervisor's latch, so the next start is tried.
                _supervisor(root).restart()
                _reset_backend()
                _update_progress(root, last_step="verify")
            else:
                _verify_running.set()
                try:
                    _verify(root)
                finally:
                    _verify_running.clear()
        return get_setup_status(root)
    except Exception as exc:  # noqa: BLE001
        logger.debug("computer-use setup action %s failed", action, exc_info=True)
        doc = get_setup_status(home)
        # The step failed even though the state it left may still read as ready:
        # say so through ``problem`` (an error notice), never as a "limitation".
        doc["problem"] = {
            "code": PROBLEM_ACTION_FAILED,
            "message": f"{action} failed: {exc}",
            "recoverable": True,
        }
        return doc


def _with_problem(root: Path, code: str, message: str) -> dict[str, Any]:
    """The document with *message* as why an action did not run.

    A problem the private desktop decided keeps its code and only its text changes, so
    the dialog keeps the private desktop's view rather than the driver's error view,
    whose Reset removes the open-source driver's install. *message* is the whole answer,
    its next step included, so the next step of the state the action left unchanged is
    dropped: the card and the dialog would add it after *message*.
    """
    doc = get_setup_status(root)
    shown = (doc.get("problem") or {}).get("code")
    if shown in private_setup.OUTCOME_PROBLEMS:
        code = shown
    doc["problem"] = {"code": code, "message": message, "recoverable": code not in _UNRECOVERABLE}
    doc["user_action"] = ""
    return doc


def _keystone_unreadable(root: Path, exc: Exception) -> dict[str, Any]:
    # Never overwrite it: the owner must repair the file first.
    return _with_problem(
        root, PROBLEM_KEYSTONE_UNREADABLE, f"{exc}; fix or remove it, then try again."
    )


def _private_action(root: Path, action: str) -> dict[str, Any]:
    """Start or stop the private desktop; the document, with why the action did not run."""
    from kiro_crew.config.loader_document import PendingEditBlocksSave

    if action == private_setup.ACTION_START and _verify_running.is_set():
        # The document shows the running check; Start is offered again once it ends.
        return get_setup_status(root)
    try:
        if action == private_setup.ACTION_START:
            refusal = private_setup.start(_keystone_for_update)
        else:
            private_setup.stop(_keystone_for_update)
            refusal = ""
    except KeystoneUnreadable as exc:
        return _keystone_unreadable(root, exc)
    except PendingEditBlocksSave as exc:
        # Only the owner's Apply or Discard writes a file with a hand edit pending.
        return _with_problem(root, PROBLEM_ACTION_FAILED, str(exc))
    except Exception as exc:  # noqa: BLE001 -- the document says why, as for every action
        logger.debug("computer-use setup action %s failed", action, exc_info=True)
        return _with_problem(root, PROBLEM_ACTION_FAILED, f"{action} failed: {exc}")
    if refusal:
        return _with_problem(root, PROBLEM_ACTION_FAILED, refusal)
    # The next tool call builds its backend for the driver the keystone names now.
    _reset_backend()
    return get_setup_status(root)


class KeystoneUnreadable(Exception):
    """``computer_use.json`` exists but cannot be read as a JSON object, so a
    rewrite would erase the operator's app restrictions. The message is model-safe."""


def _keystone_for_update() -> dict:
    """The keystone as the base of a rewrite: ``{}`` only when it is absent.

    Reads the same bytes :func:`enable_state.load_state` enforces (the
    gateway-endorsed copy where the sandbox seals the file), but an unreadable,
    non-JSON or non-object file raises instead of reading as empty: writing
    ``{"driver": ...}`` over it would silently delete ``allowed_apps`` and
    ``extra_denied_apps``.
    """
    from kiro_crew.computer_use import enable_state
    from kiro_crew.config import loosening_provenance

    try:
        raw = loosening_provenance.reconciled_bytes(
            loosening_provenance.LEAF_COMPUTER_USE, enable_state.computer_use_state_path()
        )
    except OSError as exc:
        raise KeystoneUnreadable(f"computer_use.json cannot be read ({exc})") from exc
    if raw is None:
        return {}
    try:
        loaded = loads_user_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise KeystoneUnreadable(f"computer_use.json is not valid JSON ({exc})") from exc
    if not isinstance(loaded, dict):
        raise KeystoneUnreadable("computer_use.json is not a JSON object")
    return loaded


def set_driver_choice(choice: str) -> None:
    """Persist the owner's driver choice in the keystone (owner-only callers).

    Raises :class:`KeystoneUnreadable` rather than overwrite a corrupt keystone.
    """
    from kiro_crew.computer_use import backend as backend_mod
    from kiro_crew.computer_use import enable_state

    if choice not in DRIVER_CHOICES:
        raise ValueError(f"driver must be one of {', '.join(DRIVER_CHOICES)}")
    state = _keystone_for_update()
    state[STATE_KEY_DRIVER] = choice
    enable_state.save_state(state)
    backend_mod.reset_shared_backend()


__all__ = [
    "ACTIONS",
    "DRIVER_AUTO",
    "STATES",
    "build_status",
    "effective_driver",
    "get_setup_status",
    "load_progress",
    "run_setup_action",
    "set_driver_choice",
]
