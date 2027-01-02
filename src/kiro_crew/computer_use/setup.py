"""Computer Use setup: one state machine over the desktop session and a check.

The dashboard's setup route calls exactly two functions, both blocking, bounded
and never raising:

* :func:`get_setup_status` reads state (the keystone, the session, the desktop
  check's record) and never starts a check;
* :func:`run_setup_action` runs one owner action (``verify``, ``reset``,
  ``start_private_desktop``, ``stop_private_desktop``) and returns the same
  document. Any other action, such as one an older release offered, is refused
  with an ``action_failed`` problem.

Nothing here enables the feature. The keystone enable stays the existing
owner-only write. Each OS runs one driver, Kiro Crew's own, so the document never
offers a choice of driver or an install.

The built-in Linux and macOS drivers run a desktop check (:mod:`desktop_check`):
one permitted window's tree and one measured capture, recorded per desktop and
Kiro Crew version in ``<data-home>/computer-use/desktop-check.json``
(:mod:`check_record`). Their ``ready`` needs the keystone, a supported session and
a passed record for the desktop the session names now. On macOS that desktop is the
install running the check and the app macOS holds responsible for it
(``desktop_session.macos_check_identity``), the capture is measured in memory
(``capture_macos.measure_snapshot_image``), and the check is bounded by
:data:`MACOS_CHECK_TIMEOUT_SECS`, because a direct capture on macOS 15 and later can
wait while macOS asks whether the responsible app may capture the screen. The
built-in Windows driver has no desktop check yet: its ``ready`` means only that the
keystone is on and the desktop session is supported, and its ``verify`` step is
``not_applicable`` in every outcome. The check runs only on the owner's ``verify``
action, never on a status read. ``reset`` forgets the check's record and nothing
else.

On a Linux gateway with no desktop session the document also carries the private
desktop's block (:mod:`private_desktop_setup`), and its state decides the
document's until the desktop runs; from there the desktop check decides, as on any
desktop, and that check starts the desktop while the key is on. Only its two
actions write the key: Start turns it on and Stop turns it off. Stop also runs
under the organization's policy, as ``reset`` does.

Every driver walks ``verify``, ``ready``, and a session failure marks ``ready``
failed. The document carries no macOS grant readings: Settings shows the config
route's out-of-process probe. A status read never captures and never prompts: on
macOS its one framework call reads the session dictionary, and two libproc reads
name the app macOS holds responsible for this process; only the owner's check
captures. The dialog's permission steps, and its one restart after a Screen
Recording grant, show only where this document stands at the native macOS
``verify`` step (current or failed, so no check runs and none passed). A plain
``ready`` is a passed check for this install under the app that holds its grants
now, which no advisory grant reading overrides.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.computer_use import check_record, desktop_session
from kiro_crew.computer_use import private_desktop_setup as private_setup
from kiro_crew.computer_use.types import (
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_UNSUPPORTED,
    PLATFORM_WINDOWS,
)
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

# ── wire vocabulary (DECISIONS D5) ──

DISABLED = "disabled"
NOT_CONFIGURED = "not_configured"
VALIDATING = "validating"
READY = "ready"
TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
UNSUPPORTED = "unsupported"
ERROR = "error"

STATES: tuple[str, ...] = (
    DISABLED,
    NOT_CONFIGURED,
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
        TEMPORARILY_UNAVAILABLE,
        UNSUPPORTED,
        ERROR,
    }
)

PROBLEM_NO_NATIVE_DRIVER = "no_native_driver"
PROBLEM_NO_DESKTOP_SESSION = "no_desktop_session"
PROBLEM_UNSUPPORTED_SESSION = "unsupported_session"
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
    PROBLEM_NO_DESKTOP_SESSION,
    PROBLEM_UNSUPPORTED_SESSION,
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
        PROBLEM_UNSUPPORTED_SESSION,
        *private_setup.UNRECOVERABLE,
    }
)

ACTION_VERIFY = "verify"
ACTION_RESET = "reset"
ACTIONS: tuple[str, ...] = (ACTION_VERIFY, ACTION_RESET, *private_setup.ACTIONS)

#: The one driver kind the document names: Kiro Crew's own driver for this OS.
DRIVER_KIND_NATIVE = "native"

TEXT_TURN_ON = "Turn on Computer Use to let the agent use your desktop."

STEP_DONE = "done"
STEP_CURRENT = "current"
STEP_PENDING = "pending"
STEP_FAILED = "failed"
STEP_NA = "not_applicable"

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

_verify_running = threading.Event()


@dataclass(frozen=True)
class _MacosCheck:
    """The last macOS desktop check a click started.

    Its worker records the outcome under *settle*, then sets *finished*. A later
    click reads *finished* under the same lock, so a check that has recorded is
    never taken for one still waiting, though its thread has not ended yet. A
    ``reset`` while it still waits sets *dropped*, and then it records nothing.
    """

    finished: threading.Event
    settle: threading.Lock
    dropped: threading.Event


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


def _keystone() -> dict:
    from kiro_crew.computer_use import enable_state

    return enable_state.load_state()


#: Platforms with a built-in desktop driver.
NATIVE_DRIVER_PLATFORMS: frozenset[str] = frozenset(
    {PLATFORM_LINUX, PLATFORM_MACOS, PLATFORM_WINDOWS}
)


# ── the document ──


def _step(step_id: str, status: str) -> dict[str, Any]:
    return {"id": step_id, "status": status}


def build_status(
    *,
    platform: str,
    keystone_enabled: bool,
    locked: bool,
    session: desktop_session.SessionInfo,
    verifying: bool = False,
    check: "check_record.CheckEntry | None" = None,
    private: "private_setup.View | None" = None,
) -> dict[str, Any]:
    """The setup document from already-read inputs. Pure; every branch is unit-tested.

    *check* is the built-in driver's recorded desktop check (Linux, macOS) for the
    desktop *session* names, on this version, or ``None`` when it never ran there.
    *private* is the private desktop's view on a Linux gateway it applies to: the
    document then carries its block, and its state decides the document's unless the
    desktop runs, where the desktop check decides as on any desktop.
    """
    doc: dict[str, Any] = {
        "state": NOT_CONFIGURED,
        "platform": platform,
        "driver": {"kind": DRIVER_KIND_NATIVE, "installed": True},
        "session": session.as_dict(),
        "capabilities": dict(session.capabilities) or dict(desktop_session.NO_CAPS),
        "limitations": list(session.limitations),
        "steps": [],
        "user_action": "",
        "problem": None,
    }
    # Linux and macOS run a desktop check; on Windows the verify step does not apply in
    # any outcome. A failed session is the ready step's.
    checks = platform in DESKTOP_CHECK_PLATFORMS
    order = ["verify", "ready"]
    status_of = {"verify": STEP_PENDING if checks else STEP_NA, "ready": STEP_PENDING}
    #: Steps not yet done even though a later step is the current or failed one: a
    #: check that never passed here was never done, whatever comes after it.
    held: set[str] = set() if not checks or (check is not None and check.passed) else {"verify"}

    def finish(
        state: str,
        user_action: str = "",
        current: str = "",
        failed: str = "",
        *,
        problem: str = "",
        detail: str = "",
        no_window: bool = False,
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
            if no_window:
                # Sent only when true: the page asks for a window then, also while a
                # grant reads missing.
                doc["problem"]["no_window"] = True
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
        decided = None if locked else _private_outcome(private, keystone_enabled, session, check)
        if decided is not None:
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

    if platform not in NATIVE_DRIVER_PLATFORMS:
        # No built-in driver exists for an OS we do not know: the backend refuses every call.
        doc["driver"]["installed"] = False
        doc["capabilities"] = dict(desktop_session.NO_CAPS)
        return finish(
            UNSUPPORTED,
            "This operating system has no built-in driver.",
            failed="ready",
            problem=PROBLEM_NO_NATIVE_DRIVER,
        )
    if locked:
        return finish(DISABLED, "Computer use is turned off by your organization's policy.")
    if not session.supported:
        # No desktop session: the driver cannot work.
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
            from kiro_crew.computer_use import desktop_check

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
                    PROBLEM_VERIFY_WAITING if check.waiting else no_apps or PROBLEM_VERIFY_FAILED
                ),
                detail=check.detail,
                # A window list that was cut short adds a note to the detail, so it does
                # not match: a window may be open past the cut.
                no_window=check.detail == desktop_check.ERR_NO_TARGET,
            )
    if not keystone_enabled:
        return finish(DISABLED, TEXT_TURN_ON, current="ready")
    return finish(READY)


def _private_outcome(
    private: private_setup.View,
    keystone_enabled: bool,
    session: desktop_session.SessionInfo,
    check: "check_record.CheckEntry | None",
) -> "private_setup.Outcome | None":
    """The document's state as the private desktop decides it, or ``None``."""
    if private.on and not keystone_enabled:
        return private_setup.Outcome(DISABLED, TEXT_TURN_ON, current="ready")
    return private_setup.outcome(
        private,
        session_supported=session.supported,
        checked=check is not None and check.passed,
    )


def _native_linux_session() -> desktop_session.SessionInfo:
    from kiro_crew.computer_use import linux_session

    return linux_session.setup_session_info()


def _session(platform: str) -> desktop_session.SessionInfo:
    """The desktop session on *platform* as its built-in driver claims it."""
    return desktop_session.detect(platform, linux=_native_linux_session)


def _product_version() -> str:
    """Kiro Crew's own version, which a recorded desktop check holds for."""
    import kiro_crew

    return kiro_crew.__version__


def _check_dir(root: Path) -> Path:
    return check_record.leaf_dir(root)


def _native_check(
    root: Path,
    platform: str,
    session: desktop_session.SessionInfo,
    private: "private_setup.View | None" = None,
) -> "check_record.CheckEntry | None":
    """The built-in driver's recorded check for the desktop *session* names, on this version.

    While the private desktop is on and waits, no session names it, so its own identity
    does: a check it passed on an earlier start still holds.
    """
    if platform not in DESKTOP_CHECK_PLATFORMS:
        return None
    identity = session.check_identity
    if not identity and private is not None and private.on:
        identity = private_setup.check_identity()
    if not identity:
        return None
    return check_record.lookup(_check_dir(root), identity, _product_version())


def macos_check_passed(home: "str | os.PathLike[str] | None" = None) -> bool:
    """Whether the owner's Run check ever passed for this install and who holds its grants.

    On any version of Kiro Crew: its capture made macOS ask what there is to ask, and an
    update asks nothing again. A new macOS major or another holder is another identity.
    """
    return check_record.ever_passed(_check_dir(_home(home)), desktop_session.macos_check_identity())


def get_setup_status(home: "str | os.PathLike[str] | None" = None) -> dict[str, Any]:
    """The D5 setup document. Never raises; never runs a check."""
    try:
        root = _home(home)
        from kiro_crew.computer_use import enable_state

        keystone = _keystone()
        platform = _platform()
        session = _session(platform)
        private = private_setup.view(keystone)
        return build_status(
            platform=platform,
            keystone_enabled=enable_state.is_enabled(keystone),
            locked=enable_state.locked_by_policy(),
            session=session,
            verifying=_verify_running.is_set(),
            check=_native_check(root, platform, session, private),
            private=private,
        )
    except Exception as exc:  # noqa: BLE001 - the handler must always get a document
        logger.debug("computer-use setup status failed", exc_info=True)
        return {
            "state": ERROR,
            "platform": _platform(),
            "driver": {"kind": "", "installed": False},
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
        }


# ── actions ──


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
                # replaces this one, also after a reset, since the owner asks again.
                earlier.dropped.clear()
                _record_check(root, session, False, ERR_MACOS_CHECK_STILL_WAITING, waiting=True)
                return
    settle = threading.Lock()
    finished = threading.Event()
    dropped = threading.Event()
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
                if not dropped.is_set():
                    _record_check(root, session, passed, detail)
            except Exception as exc:  # noqa: BLE001 - raised by the action that waits
                unrecorded.append(exc)
            finally:
                finished.set()

    worker = threading.Thread(target=work, name="cu-macos-desktop-check", daemon=True)
    worker.start()
    _macos_check = _MacosCheck(finished=finished, settle=settle, dropped=dropped)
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


def _forget_check(root: Path) -> bool:
    """Remove the check's record; whether there was one. A macOS check still waiting on
    a question macOS shows then records nothing when it ends."""
    waiting = _macos_check
    if waiting is None:
        return check_record.forget(_check_dir(root))
    with waiting.settle:
        if not waiting.finished.is_set():
            waiting.dropped.set()
        return check_record.forget(_check_dir(root))


def _reset_backend() -> None:
    from kiro_crew.computer_use import backend as backend_mod

    backend_mod.reset_shared_backend()


def _unknown_action(root: Path, action: str) -> dict[str, Any]:
    doc = get_setup_status(root)
    doc["problem"] = {
        "code": PROBLEM_ACTION_FAILED,
        "message": f"unknown setup action {action!r}",
        "recoverable": True,
    }
    return doc


def run_setup_action(action: str, home: "str | os.PathLike[str] | None" = None) -> dict[str, Any]:
    """Run one owner setup action and return the new document. Never raises."""
    try:
        root = _home(home)
        if action not in ACTIONS:
            return _unknown_action(root, action)
        from kiro_crew.computer_use import enable_state

        if (
            action not in (ACTION_RESET, private_setup.ACTION_STOP)
            and enable_state.locked_by_policy()
        ):
            # The organization's ceiling turns computer use off: no check runs and no
            # desktop starts. Forgetting the check, and stopping the private desktop,
            # stay allowed.
            return get_setup_status(root)
        if action in private_setup.ACTIONS:
            return _private_action(root, action)
        if action == ACTION_RESET:
            # Start over: forget the desktop check's record, and nothing else.
            if _forget_check(root):
                logger.info("computer-use setup reset: the desktop check record was removed")
        else:
            # ``verify``: the built-in Linux and macOS drivers run their desktop check.
            # Windows has none, so its document is the answer.
            platform = _platform()
            if platform in DESKTOP_CHECK_PLATFORMS:
                _verify_running.set()
                try:
                    _native_verify(root, platform)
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
    whose Reset forgets the desktop check. *message* is the whole answer,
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
    # The next tool call builds its backend over the keystone as it is now.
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
    ``{"virtual_desktop": ...}`` over it would silently delete ``allowed_apps`` and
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


__all__ = [
    "ACTIONS",
    "STATES",
    "build_status",
    "get_setup_status",
    "macos_check_passed",
    "run_setup_action",
]
