"""Tracked background jobs for the explicit "Update remote" action.

``POST /api/instances/{id}/update`` runs a remote crew's own ``kirocrew update``
and, when that succeeds, ``kirocrew restart``, then reads the crew's version
again to learn whether anything was installed. An update downloads and installs
a build, so it outlives any HTTP request: the route starts a job here and
returns at once, and the dashboard polls the job's state.

This module owns only the bookkeeping -- one latest job per instance, its phase
and outcome, and the task refs that keep a running job from being collected.
What the job runs, and on which transport, is
:meth:`SshTunnelManager._update_then_restart`'s business.

While the crew is busy the job keeps its counts and, best-effort, the work the
crew's CLI named on the line before its busy marker (:func:`read_gate_answer`).
Those names reach only the route's answer to the hub's owner: no log line and
no error sentence carries one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from kiro_crew.instances.constants import MINT_TIMEOUT_CEILING_SECS
from kiro_crew.update_next_start import APPLY_BOUND_SECS
from kiro_crew.work_holders import read_payload

logger = logging.getLogger(__name__)

#: Budget for the remote ``kirocrew update`` itself: a release-feed check, a
#: wheel download and an install over a possibly slow link. Far above the
#: restart budget, and still bounded, so a remote that hangs reports a timeout.
REMOTE_UPDATE_TIMEOUT_SECS = 600.0

#: The restart command's own ceilings, mirrored from ``kiro_crew.cli_server_restart``
#: (a test pins each to its own): how long it waits for the old gateway to exit,
#: and the clamp ceiling of its wait for the new one to serve
#: (``KIROCREW_RESTART_READY_TIMEOUT``).
_RESTART_STOP_TIMEOUT_SECS = 30.0
_RESTART_READY_TIMEOUT_MAX_SECS = 180.0

#: Budget for a remote command that restarts the gateway: the bare ``restart``
#: and the idle-gated :data:`RESTART_WHEN_IDLE_SUBCOMMAND`, which is one command
#: whether it answers busy or restarts. The transport connect at the operator's
#: ceiling (:data:`MINT_TIMEOUT_CEILING_SECS`, the runner's ``connect_timeout_secs``
#: at most; over ssh 30 s by default, so the rest of that term is margin), then
#: the restart command's stop and boot waits, so the hub reads the command's
#: own verdict instead of timing out first: the runners' defaults are sized for
#: a token mint, cover the connect and a restart of about a minute with no
#: margin, and their timeout reads as a failed restart of a crew that did come
#: back. A busy answer returns at once whatever the budget. The margin absorbs
#: the command's short loopback asks (the idle check, the in-place ask, the
#: token print) and the service path, whose stop budget is shorter. A crew
#: that reports an update armed on it gets
#: :data:`REMOTE_RESTART_APPLY_TIMEOUT_SECS` instead.
REMOTE_RESTART_TIMEOUT_SECS = (
    MINT_TIMEOUT_CEILING_SECS + _RESTART_STOP_TIMEOUT_SECS + _RESTART_READY_TIMEOUT_MAX_SECS
)

#: Budget for a restart of a crew that reports an update armed on it: its new
#: gateway applies that update before it serves, so a foreground or in-place
#: restart there waits the apply bound and then its ready window again
#: (``cli_server_restart._poll_until_serving``).
REMOTE_RESTART_APPLY_TIMEOUT_SECS = REMOTE_RESTART_TIMEOUT_SECS + APPLY_BOUND_SECS

#: How long the job waits for the restarted crew to answer with its version,
#: and how often it asks. The tunnel self-heals after the restart, which takes
#: a probe interval or two.
REMOTE_UPDATE_VERIFY_SECS = 180.0
REMOTE_UPDATE_VERIFY_INTERVAL_SECS = 5.0

STATE_RUNNING = "running"
#: The crew came back on a different version than before the update.
STATE_SUCCEEDED = "succeeded"
#: ``update`` and ``restart`` both exited 0, but the crew came back on the
#: version it had: its updater installed nothing (already on its channel's
#: newest build, or an install it does not update itself).
STATE_UNCHANGED = "unchanged"
#: Both commands exited 0, but the crew did not answer with a version in time,
#: or its version from before the update could not be read to compare with.
STATE_UNVERIFIED = "unverified"
STATE_FAILED = "failed"

PHASE_UPDATING = "updating"
#: The update is installed and the crew still runs work a restart would stop:
#: the job asks again until it is idle. ``waiting`` carries the last counts
#: and the work the crew named.
PHASE_WAITING_FOR_IDLE = "waiting_for_idle"
PHASE_RESTARTING = "restarting"
PHASE_VERIFYING = "verifying"
PHASE_DONE = "done"

#: How long a job waits for the crew to go idle before it gives up without
#: restarting. A test pins it equal to the CLI's own ``--when-idle`` default.
REMOTE_UPDATE_IDLE_WAIT_SECS = 600.0
#: How often a busy crew is asked again. Each ask is one remote command.
REMOTE_UPDATE_IDLE_POLL_SECS = 15.0

#: ``code`` of a failed job that stopped short of the restart. ``still_busy``:
#: the crew was still running work when the wait ran out. ``peer_cannot_wait``:
#: the crew runs a build with no idle check. Both are retried with ``force``.
FAIL_STILL_BUSY = "still_busy"
FAIL_PEER_CANNOT_WAIT = "peer_cannot_wait"
#: The crew could not establish that it is idle (its check failed, or a restart
#: there would reach more than the gateway it checked). Retried with ``force``.
FAIL_IDLE_CHECK_FAILED = "idle_check_failed"

#: The ``code`` values with which ``restart_remote`` refuses without restarting;
#: the route answers them 409, each retried with ``force``.
RESTART_REFUSAL_CODES = frozenset({"busy", FAIL_PEER_CANNOT_WAIT, FAIL_IDLE_CHECK_FAILED})

#: The remote command that checks once and restarts only if the crew is idle.
RESTART_WHEN_IDLE_SUBCOMMAND = "restart --when-idle --max-wait 0"

#: What ``kirocrew restart --when-idle`` reports on the crew
#: (``kiro_crew.cli_restart_idle``; a test pins these to its own).
_GATE_EXIT_BUSY = 75
_GATE_EXIT_UNSUPPORTED = 69
_GATE_EXIT_REFUSED = 78
_GATE_REFUSED_MARKER = "kirocrew-restart-gate-refused"
#: The busy marker is this prefix, one space, then a JSON object with the
#: counts: ``kirocrew-restart-busy {"turns":2,"background":1}``.
_GATE_BUSY_MARKER = "kirocrew-restart-busy"
#: The line just before the busy marker on stdout names the work, best-effort:
#: this prefix, one space, then ``{"holders":[...],"holders_more":N}``.
_GATE_HOLDERS_MARKER = "kirocrew-restart-holders"
#: Where the runner joins the stdout tail onto the stderr head
#: (``token_mint._with_stdout_tail``).
_STDOUT_TAIL_JOIN = " | stdout tail: "
#: argparse's exit status for an unknown flag: a crew whose CLI predates
#: ``--when-idle``. Nothing else ``kirocrew restart`` does exits 2. It is also
#: how the hub learns a crew's CLI predates ``update --release`` (nothing on
#: ``kirocrew update``'s path exits 2).
_ARGPARSE_USAGE_EXIT = 2


@dataclass(frozen=True)
class GateAnswer:
    """What one ``restart --when-idle --max-wait 0`` on the crew came back with."""

    #: ``restarted``, ``busy``, ``unsupported``, ``refused`` or ``failed``.
    outcome: str
    turns: int = 0
    background: int = 0
    #: The work a busy crew named (``work_holders.payload`` entries), and how
    #: many it left out. Best-effort: empty whenever the line was unreadable.
    holders: tuple[dict[str, object], ...] = ()
    holders_more: int = 0


def _read_busy_counts(err: str) -> tuple[int, int] | None:
    """The ``(turns, background)`` of the busy marker ending *err*, or ``None``.

    The marker is the CLI's last line: the last stdout line when the runner
    added a stdout tail, else the last stderr line. That line must be exactly
    the marker, a space and a JSON object whose ``turns`` and ``background``
    are non-negative integers; anything else is unreadable.
    """
    lines = (err or "").strip().splitlines()
    if not lines:
        return None
    last = lines[-1].rpartition(_STDOUT_TAIL_JOIN)[2].strip()
    prefix = _GATE_BUSY_MARKER + " "
    if not last.startswith(prefix):
        return None
    try:
        body = json.loads(last[len(prefix) :])
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    turns = body.get("turns")
    background = body.get("background")
    # ``type(...) is int`` and not ``isinstance``: JSON ``true`` reads as a bool,
    # which is an int subclass and no count.
    if type(turns) is not int or type(background) is not int:
        return None
    if turns < 0 or background < 0:
        return None
    return turns, background


def _read_busy_holders(err: str) -> tuple[list[dict[str, object]], int] | None:
    """The holders named on the line just before the busy marker, or ``None``.

    Read only from the stdout tail (after the runner's join): a line before it
    is stderr, which a login banner or a proxy controls. The line must be
    exactly the prefix, a space and one JSON object whose entries
    ``work_holders.read_payload`` accepts; it re-cleans each kind and name and
    keeps at most ``work_holders.LIST_CAP`` entries.
    """
    _, join, tail = (err or "").rpartition(_STDOUT_TAIL_JOIN)
    if not join:
        return None
    lines = tail.strip().splitlines()
    if len(lines) < 2:
        return None
    line = lines[-2].strip()
    prefix = _GATE_HOLDERS_MARKER + " "
    if not line.startswith(prefix):
        return None
    try:
        body = json.loads(line[len(prefix) :])
    except ValueError:
        return None
    if not isinstance(body, dict) or set(body) != {"holders", "holders_more"}:
        return None
    return read_payload(body["holders"], body["holders_more"])


def read_gate_answer(rc: int, err: str) -> GateAnswer:
    """Classify the exit status and message of a remote idle-gated restart.

    *err* is the runner's message with its stdout tail (``stdout_tail=True``):
    the marker is the CLI's last stdout line, so an SSH banner that fills the
    head of stderr cannot hide it. A busy exit whose marker cannot be read is
    ``refused``: the crew restarted nothing, and its counts are unknown. The
    names before the marker never change the outcome: unreadable ones are none.
    """
    if rc == 0:
        return GateAnswer("restarted")
    if rc == _GATE_EXIT_BUSY:
        counts = _read_busy_counts(err)
        if counts is None:
            return GateAnswer("refused")
        named = _read_busy_holders(err)
        holders, more = named if named is not None else ([], 0)
        return GateAnswer("busy", counts[0], counts[1], tuple(holders), more)
    if rc in (_GATE_EXIT_UNSUPPORTED, _ARGPARSE_USAGE_EXIT):
        return GateAnswer("unsupported")
    if rc == _GATE_EXIT_REFUSED and _GATE_REFUSED_MARKER in (err or ""):
        return GateAnswer("refused")
    return GateAnswer("failed")


def read_force_flag(body: object) -> bool | None:
    """``force`` from an update or restart request body, or ``None`` if malformed.

    No body (``None``) and ``{}`` both mean ``False``. Only a JSON object with an
    optional boolean ``force`` is accepted; nothing in it reaches a remote
    command: on an update it skips the update step and restarts without waiting
    for idle, and on a restart it skips the idle wait.
    """
    if body is None:
        return False
    if not isinstance(body, dict) or set(body) - {"force"}:
        return None
    force = body.get("force", False)
    return force if isinstance(force, bool) else None


#: Longest error tail a job keeps. The runners already cap and redact their
#: own tails; this bounds the combined stderr + stdout message.
_ERROR_MAX_CHARS = 700

#: A version string a job may record: the shape a release or build id has.
#: Anything else from the peer is dropped rather than echoed.
_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}")


def clean_version(value: object) -> str:
    """*value* if it has a version's shape, else ``""``."""
    if isinstance(value, str) and _VERSION_RE.fullmatch(value):
        return value
    return ""


#: The update a crew whose CLI predates ``--release`` runs, and the one every
#: non-release hub sends.
UPDATE_SUBCOMMAND = "update"


def update_subcommand(version: str | None = None) -> str:
    """The ``kirocrew`` update subcommand this hub sends a crew.

    A release build sends ``update --release <its own version>``, so a crew
    cloned from a release tag (``kirocrew cloud launch``) moves to this hub's
    release tag instead of origin's main branch. Any other build (a nightly, an
    unparseable version) sends the bare ``update``. *version* is this hub's
    ``__version__``, never request input, and :func:`clean_version` keeps it to
    characters a remote shell reads literally.
    """
    from kiro_crew import __version__
    from kiro_crew.release_channel import release_refs

    v = __version__ if version is None else version
    if clean_version(v) and release_refs(v):
        return f"{UPDATE_SUBCOMMAND} --release {v}"
    return UPDATE_SUBCOMMAND


def predates_option(rc: int) -> bool:
    """Whether *rc* is argparse refusing an option the crew's CLI does not have."""
    return rc == _ARGPARSE_USAGE_EXIT


@dataclass
class RemoteUpdateJob:
    """One update of one remote crew, from the click to its outcome."""

    started_at: float
    state: str = STATE_RUNNING
    phase: str = PHASE_UPDATING
    finished_at: float | None = None
    error: str = ""
    version_before: str = ""
    version_after: str = ""
    #: Why a failed job stopped (``FAIL_*``), or ``""``.
    code: str = ""
    #: The crew's last in-flight counts while ``waiting_for_idle``.
    waiting_turns: int = 0
    waiting_background: int = 0
    #: The work the crew named behind those counts, and how many it left out.
    waiting_holders: tuple[dict[str, object], ...] = ()
    waiting_holders_more: int = 0
    #: Whether this job restarts without waiting for the crew to go idle.
    force: bool = False

    @property
    def running(self) -> bool:
        return self.state == STATE_RUNNING

    def advance(self, phase: str) -> None:
        if self.running:
            self.phase = phase

    def wait_for_idle(
        self,
        turns: int,
        background: int,
        holders: tuple[dict[str, object], ...] = (),
        holders_more: int = 0,
    ) -> None:
        """Record that the crew is still busy, with what it reported."""
        if self.running:
            self.phase = PHASE_WAITING_FOR_IDLE
            self.waiting_turns = max(0, turns)
            self.waiting_background = max(0, background)
            self.waiting_holders = tuple(holders)
            self.waiting_holders_more = max(0, holders_more)

    def finish(self, state: str, *, version_after: str = "") -> None:
        """End the job in a non-failed outcome (succeeded/unchanged/unverified)."""
        if self.running:
            self.state = state
            self.phase = PHASE_DONE
            self.version_after = version_after
            self.finished_at = time.time()

    def fail(self, error: str, *, code: str = "") -> None:
        """End the job failed, keeping a clamped error tail.

        Every *error* is a literal from the job body or a tail the transport
        runner already redacted (:func:`run_remote_kirocrew`,
        :func:`run_remote_kirocrew_ssm`), so this only bounds its length. The
        phase is left where the failure happened, so the dashboard can say
        whether the update or the restart after it failed.
        """
        if self.running:
            self.state = STATE_FAILED
            self.error = (error or "")[-_ERROR_MAX_CHARS:]
            self.code = code
            self.finished_at = time.time()

    def to_dict(self) -> dict:
        end = self.finished_at if self.finished_at is not None else time.time()
        return {
            "state": self.state,
            "phase": self.phase,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_secs": max(0, round(end - self.started_at)),
            "error": self.error,
            "version_before": self.version_before,
            "version_after": self.version_after,
            "code": self.code,
            "waiting": {
                "turns": self.waiting_turns,
                "background": self.waiting_background,
                "holders": [dict(h) for h in self.waiting_holders],
                "holders_more": self.waiting_holders_more,
            },
            "force": self.force,
        }


class RemoteUpdateJobs:
    """The latest update job per instance, and the tasks running them."""

    def __init__(self) -> None:
        self._jobs: dict[str, RemoteUpdateJob] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def get(self, instance_id: str) -> RemoteUpdateJob | None:
        return self._jobs.get(instance_id)

    def start(
        self,
        instance_id: str,
        body: Callable[[RemoteUpdateJob], Awaitable[None]],
    ) -> RemoteUpdateJob | None:
        """Start *body* as *instance_id*'s job, or return ``None`` if one is running.

        Must be called on the event loop. *body* advances and ends the job it
        is handed; an exception it raises fails the job with the exception's
        type name only, so no message text it carries reaches the dashboard.
        """
        current = self._jobs.get(instance_id)
        if current is not None and current.running:
            return None
        job = RemoteUpdateJob(started_at=time.time())
        self._jobs[instance_id] = job

        async def _run() -> None:
            try:
                await body(job)
            except asyncio.CancelledError:
                job.fail("update cancelled: the gateway shut down")
                raise
            except Exception as e:  # the job reports it; nothing awaits this task
                logger.warning("Remote update job for %s raised", instance_id, exc_info=True)
                job.fail(f"update failed: {type(e).__name__}")
            if job.running:
                job.fail("update ended without an outcome")

        task = asyncio.get_running_loop().create_task(_run())
        self._tasks.add(task)

        def _on_done(t: "asyncio.Task[None]") -> None:
            self._tasks.discard(t)
            # A cancel delivered before ``_run``'s first step -- e.g.
            # ``cancel_all`` during shutdown while the task is still queued --
            # raises ``CancelledError`` into a coroutine that never entered its
            # ``try``, so the handler above never runs and the job would stay
            # ``running`` forever, wedging the instance (``start`` refuses while
            # a job is running). Settle it here. On every other path the body
            # has already ended the job, so ``job.running`` is False and this is
            # a no-op -- no double-fail.
            if t.cancelled() and job.running:
                job.fail("update cancelled: the gateway shut down")

        task.add_done_callback(_on_done)
        return job

    def cancel_all(self) -> None:
        """Cancel every running job's task (gateway shutdown)."""
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
