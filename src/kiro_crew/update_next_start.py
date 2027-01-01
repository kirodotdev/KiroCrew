"""The update a person armed, and the error its last boot-time apply left.

A click on Update does not install anything: it ARMS the update here (decision
entry "updates never restart a running gateway"). The apply runs at the next
start, before the gateway serves or restores anything
(:mod:`kiro_crew.update_boot_apply`). The record is a small JSON file in the
data home so it outlives the process that wrote it; nothing here starts a
process, runs a command or restarts anything.

The record holds the armed version, when it was armed, how many boot-time
applies were started for it (a crash loop gives up), the version an apply that
worked installed until a start says whether it runs, and the error a failed apply
left for the dashboard to show.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

STATE_FILE = "update_next_start.json"

#: Boot-time applies started for one arm before it is given up as failed. A
#: process that dies mid-apply leaves the arm behind, so the next start retries;
#: this bounds that to a few tries.
MAX_BOOT_ATTEMPTS = 3

#: Longest one boot-time apply may run before it counts as failed. The apply
#: child is bounded by it, and a restart waiter extends its wait to it.
APPLY_BOUND_SECS = 900.0

#: Record of the apply running right now, in the data home.
APPLYING_FILE = "update_applying.json"

#: The longest error kept, so a noisy installer cannot grow the file or the frame.
_ERROR_MAX_CHARS = 600

_lock = threading.Lock()


@dataclass(frozen=True)
class NextStartState:
    """What is armed, and what the last boot-time apply said."""

    armed_version: str = ""
    armed_at: float = 0.0
    attempts: int = 0
    pending_apply_error: str = ""
    #: Commits the armed git checkout was behind its upstream. A git update can
    #: change the code without moving ``__version__``, so a positive count marks an
    #: arm whose version equals the running one but still has something to apply.
    armed_behind: int = 0
    #: The version this process ran when the apply failed, so a start on a
    #: different version can tell the error describes another install.
    error_version: str = ""
    #: The version a boot-time apply reported installed, kept for the start that
    #: follows it to compare with what runs then, and the version that applied it.
    #: Not an arm: no start applies it again.
    applied_version: str = ""
    applied_by: str = ""

    @property
    def armed(self) -> bool:
        """Whether an update waits for the next start."""
        return self.armed_at > 0.0


def _state_path() -> Path:
    from kiro_crew.config.paths import data_home

    return data_home() / STATE_FILE


def read() -> NextStartState:
    """The record, or an empty one when it is absent or unreadable.

    For display. A change to the record starts from :func:`_read_for_update`.
    """
    try:
        data = _state_path().read_bytes()
    except OSError:
        return NextStartState()
    return _parse(data)


def _read_for_update() -> NextStartState:
    """The record a change starts from: empty only when the file is absent.

    Any other read error propagates, after the Windows sharing-violation retry,
    so a change is abandoned instead of writing an empty record over the arm.
    Damaged content still parses as empty, as in :func:`read`: no retry can fix
    it, and refusing would leave the person unable to arm again.
    """
    from kiro_crew.atomic_write import read_bytes_with_retry

    try:
        data = read_bytes_with_retry(_state_path())
    except FileNotFoundError:
        return NextStartState()
    return _parse(data)


def _parse(data: bytes) -> NextStartState:
    try:
        raw = json.loads(data.decode("utf-8"))
    except ValueError:
        return NextStartState()
    if not isinstance(raw, dict):
        return NextStartState()
    version = raw.get("armed_version")
    armed_at = raw.get("armed_at")
    attempts = raw.get("attempts")
    error = raw.get("pending_apply_error")
    behind = raw.get("armed_behind")
    error_version = raw.get("error_version")
    applied = raw.get("applied_version")
    applied_by = raw.get("applied_by")
    return NextStartState(
        armed_version=version if isinstance(version, str) else "",
        armed_at=(
            float(armed_at)
            if isinstance(armed_at, (int, float)) and not isinstance(armed_at, bool)
            else 0.0
        ),
        attempts=attempts if isinstance(attempts, int) and not isinstance(attempts, bool) else 0,
        pending_apply_error=error if isinstance(error, str) else "",
        armed_behind=(
            behind if isinstance(behind, int) and not isinstance(behind, bool) and behind > 0 else 0
        ),
        error_version=error_version if isinstance(error_version, str) else "",
        applied_version=applied if isinstance(applied, str) else "",
        applied_by=applied_by if isinstance(applied_by, str) else "",
    )


def _write(state: NextStartState) -> None:
    from kiro_crew.atomic_write import atomic_write

    payload = {
        "armed_version": state.armed_version,
        "armed_at": state.armed_at,
        "attempts": state.attempts,
        "pending_apply_error": state.pending_apply_error,
        "armed_behind": state.armed_behind,
        "error_version": state.error_version,
        "applied_version": state.applied_version,
        "applied_by": state.applied_by,
    }
    atomic_write(_state_path(), json.dumps(payload, sort_keys=True), restrict_to_owner=True)


def arm(version: str, *, behind: int = 0, by: str = "-") -> NextStartState:
    """Arm the update to *version*, which must name a release.

    A blank *version* raises ``ValueError``: an arm without one is consumed by the
    next start without installing anything, and shows as armed until then.

    *behind* is the git checkout's commit distance behind its upstream (``0`` on
    every other route). Every call is a new request and stamps a fresh ``armed_at``,
    including a re-arm of the version already armed; the attempts already spent on
    it carry over. Arming clears the last apply's error: the person asked again.

    A record still unreadable after the sharing-violation retry does not stop the
    arm: the person asked for it, so it is armed afresh with its attempts at 0.

    *by* names who asked, for the log line, which also names the running version:
    ``dashboard``, ``desktop`` (the desktop app's own arm, its overnight restart
    included), ``cli`` or ``overnight``.
    """
    version = version.strip()
    if not version:
        raise ValueError("an armed update needs a version")
    behind = max(0, behind)
    with _lock:
        try:
            old = _read_for_update()
        except OSError:
            logger.warning(
                "Update record unreadable; arming %s with its attempt count reset",
                version,
                exc_info=True,
            )
            old = NextStartState()
        state = _arm_over(old, version, behind)
    _log_arm(version, by)
    return state


def _log_arm(version: str, by: str) -> None:
    from kiro_crew import __version__
    from kiro_crew.config.migration import GATEWAY_LOG_ONLY
    from kiro_crew.log_gate import info_past_default_gate

    # Kept off the terminal of ``kirocrew update``, which says it in its own words.
    info_past_default_gate(
        logger,
        "Update armed for the next start: version=%s from=%s by=%s",
        version,
        __version__,
        by,
        extra={GATEWAY_LOG_ONLY: True},
    )


def _arm_over(old: NextStartState, version: str, behind: int) -> NextStartState:
    """Write the arm of *version* over *old*; the caller holds ``_lock``."""
    if old.armed and old.armed_version == version:
        state = NextStartState(version, time.time(), old.attempts, "", behind)
    else:
        state = NextStartState(version, time.time(), 0, "", behind)
    _write(state)
    return state


def arm_if_unarmed(version: str, *, by: str = "-") -> NextStartState | None:
    """Arm *version* only when nothing is armed; ``None`` when an arm already stands.

    For an unattended caller (the overnight restart) that takes its arm back when
    its restart does not run: a stamp of its own on an arm a person made would let
    that take-back drop the person's request. The check and the write share one
    hold of the lock, so a person's arm cannot land between them. An unreadable
    record raises: an unattended caller must not arm over a request it cannot read.
    *by* is :func:`arm`'s.
    """
    version = version.strip()
    if not version:
        raise ValueError("an armed update needs a version")
    with _lock:
        old = _read_for_update()
        if old.armed:
            return None
        state = _arm_over(old, version, 0)
    _log_arm(version, by)
    return state


def disarm(armed_at: float | None = None) -> bool | None:
    """Drop the arm. ``True`` when one was armed.

    With *armed_at*, only the record stamped with it is dropped; a record armed
    since returns ``None`` and stays. Without it the cancel is unconditional.
    """
    with _lock:
        old = _read_for_update()
        if not old.armed:
            return False
        if armed_at is not None and old.armed_at != armed_at:
            return None
        _write(
            NextStartState(
                pending_apply_error=old.pending_apply_error, error_version=old.error_version
            )
        )
    logger.info("Update disarmed: the next start applies nothing")
    return True


def note_boot_attempt() -> NextStartState:
    """Count one boot-time apply against the arm, and return the record.

    Raises ``OSError`` when the record cannot be read, leaving it as it was.
    """
    with _lock:
        old = _read_for_update()
        state = NextStartState(
            old.armed_version, old.armed_at, old.attempts + 1, "", old.armed_behind
        )
        _write(state)
    return state


def finish(*, error: str = "", applied: str = "") -> None:
    """End the arm after a boot-time apply: cleared, with *error* kept when it failed.

    *applied* is the version an apply that worked should have brought in, kept for the
    start that follows.
    """
    from kiro_crew import __version__

    with _lock:
        _write(
            NextStartState(
                pending_apply_error=error[:_ERROR_MAX_CHARS],
                error_version=__version__ if error else "",
                applied_version=applied,
                applied_by=__version__ if applied else "",
            )
        )


def keep_error_unless_armed(error: str) -> None:
    """Keep *error* as the last apply's error, unless an update is armed.

    For the overnight update's check that refuses an update before it arms it:
    an arm a person made stands. The check and the write share one hold of the
    lock, as in :func:`arm_if_unarmed`.
    """
    from kiro_crew import __version__

    with _lock:
        if not _read_for_update().armed:
            _write(
                NextStartState(
                    pending_apply_error=error[:_ERROR_MAX_CHARS], error_version=__version__
                )
            )


def clear_error() -> None:
    """Forget the last apply's error (the person has seen it)."""
    with _lock:
        old = read()
        if old.pending_apply_error:
            _write(
                NextStartState(old.armed_version, old.armed_at, old.attempts, "", old.armed_behind)
            )


def installed_version() -> str | None:
    """The version a start from this install would run, or ``None`` when unknown.

    A managed venv answers with the tree its stable link resolves to
    (``crew-venv-<version>``); any other install with the metadata version of
    the distribution it installs as (``kirocrew``, or ``kirocrew-lts`` for an
    LTS build), read fresh from disk by
    :func:`kiro_crew.release_channel.distribution_version`. A policy-command
    install that cannot be read answers ``None``, and the caller treats that as
    "not known to differ".
    """
    try:
        from kiro_crew.platform import wheel_engine

        layout = wheel_engine.managed_venv_layout()
        if layout.is_managed_tree(layout.stable_link):
            # Only the directory is resolved: a venv's ``bin/python3`` links to
            # the base interpreter, outside the tree.
            tree = Path(os.path.realpath(Path(wheel_engine.respawn_executable()).parent.parent))
            prefix = f"{layout.legacy.name}-"
            if tree.name.startswith(prefix):
                return tree.name[len(prefix) :]
    except Exception:
        logger.debug("managed venv version unreadable", exc_info=True)
    from kiro_crew.release_channel import distribution_version

    return distribution_version()


def status_fields() -> dict[str, object]:
    """The status-frame fields (S3): what is armed and the last apply's error."""
    state = read()
    return {
        "update_armed_version": state.armed_version if state.armed else None,
        "update_armed_at": state.armed_at if state.armed else None,
        "pending_apply_error": state.pending_apply_error or None,
    }


def _applying_path() -> Path:
    from kiro_crew.config.paths import data_home

    return data_home() / APPLYING_FILE


def mark_applying() -> None:
    """Record that this process is applying an update, for a restart waiter to read.

    The gateway binds nothing while it applies, so a waiter probing the port
    sees no answer; this record is how it tells a slow apply from a wedged boot.
    """
    from kiro_crew.atomic_write import atomic_write

    payload = {"pid": os.getpid(), "started": time.time()}
    try:
        atomic_write(_applying_path(), json.dumps(payload), restrict_to_owner=True)
    except OSError:
        logger.debug("could not record the running apply", exc_info=True)


def mark_handed_off(helper_pid: int) -> None:
    """Record that this process handed its apply to *helper_pid* and is about to exit.

    A Windows desktop install is replaced by its installer, which cannot run while
    this process holds the install's files, so the starting gateway exits and a
    detached helper installs and starts the gateway again. A restart waiter reads
    this to keep waiting for the port instead of reporting that the replacement
    died. The next start clears it (:func:`clear_applying`).
    """
    from kiro_crew.atomic_write import atomic_write

    payload = {"pid": os.getpid(), "started": time.time(), "helper_pid": int(helper_pid)}
    try:
        atomic_write(_applying_path(), json.dumps(payload), restrict_to_owner=True)
    except OSError:
        logger.debug("could not record the hand-off", exc_info=True)


def wall_clock() -> float:
    """The clock the records here are stamped with, for a caller comparing against them."""
    return time.time()


def handed_off(pid: int | None, *, since: float | None = None, now: float | None = None) -> bool:
    """Whether a start handed its apply to a helper and exited, within the bound.

    The record names the process that wrote it. A waiter that started the
    gateway through a launcher shim (``kirocrew.cmd``) holds the shim's pid, not
    the gateway's, so *since* also accepts a record written after that moment.
    """
    try:
        raw = json.loads(_applying_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict) or "helper_pid" not in raw:
        return False
    started = raw.get("started")
    if not isinstance(started, (int, float)) or isinstance(started, bool):
        return False
    current = time.time() if now is None else now
    if not 0 <= current - started <= APPLY_BOUND_SECS + 60.0:
        return False
    if pid is not None and raw.get("pid") == pid:
        return True
    return since is not None and started >= since


def handed_off_helper() -> tuple[int, float] | None:
    """``(pid, when)`` of the process the last hand-off left to start the gateway."""
    try:
        raw = json.loads(_applying_path().read_text(encoding="utf-8"))
        return int(raw["helper_pid"]), float(raw["started"])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def clear_applying() -> None:
    """Drop the running-apply record."""
    try:
        _applying_path().unlink()
    except OSError:
        pass


def applying_started(
    pid: int | None, *, since: float | None = None, now: float | None = None
) -> float | None:
    """When *pid* began applying an update, or ``None`` if it is not applying.

    A record older than the apply bound is stale: the apply child is killed at
    that bound, so a process still marked after it is not applying. With
    *since*, a record another pid wrote at or after that moment counts too: a
    restart waiter that started the gateway through a launcher shim holds the
    shim's pid, not the gateway's.
    """
    try:
        raw = json.loads(_applying_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    started = raw.get("started")
    if not isinstance(started, (int, float)) or isinstance(started, bool):
        return None
    if raw.get("pid") != pid and (since is None or started < since):
        return None
    current = time.time() if now is None else now
    if current - started > APPLY_BOUND_SECS + 60.0:
        return None
    return float(started)
