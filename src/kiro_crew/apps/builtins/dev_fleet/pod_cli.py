"""Dev Fleet's calls of the ``kirocrew pod`` CLI.

Pods belong to Kiro Crew, and the CLI is their public interface. This module runs it
as Dev Fleet's own child, through ``runtime._run_cmd`` (the backend SDK's sandboxed
spawn), or, for the reads and the pinned stop the sandboxed backend makes, as the
gateway's child through the backend's relay (:func:`install_relay`), and parses what
it prints. Each call is one CLI process, so a reader that runs
on every fleet refresh asks for everything it needs in one call.

A failed call raises :class:`PodCliError`: a non-zero exit, whose ``pod: <msg>``
refusal is kept, redacted; output that is not JSON; or JSON of another shape. A caller
never reads a failed call as "no pods". :func:`down` is the one call whose non-zero exit
still answers: ``pod down --json`` prints what its hold of the pod's lock did on every
exit, so it is read whole (:class:`DownReport`).

:func:`status` runs ``pod status``, and only a user action may call it. On Windows
every ``pod status --json`` process creates and deletes one scheduled task, because its
backend probe is remembered per process only, so a refresh that asked it once per
worktree would create a task per worktree on every poll.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew.apps.builtins.dev_fleet import _vendored, repository, runtime

#: How long one listing may run: a health probe per running pod, and the CLI's start.
_LIST_TIMEOUT_SECS = 30

#: ``outcome`` of ``pod down --json`` (level 76). The CLI exits 0 for :data:`STOPPED` and
#: :data:`RECLAIMED` alone: the pod was running and is stopped, or nothing ran under the
#: name; either way the home it left is deleted and verified gone and its pin cleared.
STOPPED = "stopped"
RECLAIMED = "reclaimed"
#: The stop finished, but a new pod claimed the name during the teardown, and its home
#: and pin were left untouched.
HANDED_OVER = "handed_over"
#: A guard refused before anything was stopped (``refused`` names it), or the stop did
#: not complete and the pod may still run or its home survive.
FAILED = "failed"
_DOWN_DONE = frozenset({STOPPED, RECLAIMED})
_DOWN_OUTCOMES = frozenset({*_DOWN_DONE, HANDED_OVER, FAILED})

#: ``refused`` of a :data:`FAILED` ``pod down``: ``--expect-checkout``'s pin compare, or
#: ``--expect-missing``'s "nothing is at the path" check.
REFUSED_EXPECT_CHECKOUT = "expect_checkout"
REFUSED_EXPECT_MISSING = "expect_missing"

#: ``pin`` of ``pod down --json``, read under the lock before anything is stopped: no env
#: file, an env file that pins no checkout, a pinned checkout, or an env file that could
#: not be read positively.
PIN_ABSENT = "absent"
PIN_UNSET = "unset"
PIN_PINNED = "pinned"
PIN_UNREADABLE = "unreadable"


class PodCliError(RuntimeError):
    """The pod CLI refused, failed, or printed something other than the answer asked.

    ``refused`` is true when the CLI ran and exited with a refusal of its own, and
    false when it gave no answer: it timed out, could not be started, or printed
    something unreadable.
    """

    def __init__(self, message: str, *, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused


@dataclass(frozen=True)
class DownReport:
    """One ``pod down --json`` answer: what one hold of the pod's name lock did.

    ``outcome`` is one of :data:`STOPPED`, :data:`RECLAIMED`, :data:`HANDED_OVER` and
    :data:`FAILED`. ``pin`` is the pin state read under the lock (``PIN_*``), ``refused``
    the guard that refused a :data:`FAILED` one before anything was stopped (``None``
    when the stop itself failed), ``had_home`` whether a home was there to reclaim
    (``None`` when a guard refused), and ``error`` the CLI's reason, redacted.
    """

    outcome: str
    pin: str | None
    refused: str | None
    had_home: bool | None
    error: str | None

    @property
    def done(self) -> bool:
        """Whether the pod is down and its home and pin are gone: the only answer to act on."""
        return self.outcome in _DOWN_DONE

    def describe(self) -> str:
        """The outcome, and the CLI's reason when it gave one, for a refusal's message."""
        return f"pod down ended {self.outcome}" + (f": {self.error}" if self.error else "")


@dataclass(frozen=True)
class PodListing:
    """One ``pod ls --json`` answer.

    ``pods`` maps each running pod's name to its row: ``port``, ``health`` (the CLI's
    identity-gated probe, so a port another process holds reads as foreign), ``unit``,
    ``home`` and the pod's limits. ``orphans`` is the ``--orphans`` rows (``name``,
    ``home``, ``age``, ``unused``), or ``None`` when they were not asked for or could not
    be read.
    """

    pods: dict[str, dict[str, Any]]
    orphans: tuple[dict[str, Any], ...] | None

    def orphan(self, name: str) -> dict[str, Any] | None:
        """The orphan row naming *name*, or ``None``; raise when the orphans are unknown."""
        if self.orphans is None:
            raise LookupError("the pod homes left behind are unknown")
        return next((row for row in self.orphans if row["name"] == name), None)


def pod_env() -> dict:
    """Environment for pod CLI subprocesses (allowlisted base + pod repo)."""
    return {**runtime._build_env(), "KIROCREW_POD_REPO": repository._repo()}


def is_pod_name(name: str) -> bool:
    """Whether the pod CLI takes *name*: for any other name no pod exists, and it refuses."""
    return _vendored.POD_NAME_RE.match(name) is not None


#: The flags each relayed read may carry, after its verb (and the pod name for ``status``).
_RELAY_LS_FLAGS = frozenset({"--json", "--orphans", "--usage"})
#: The longest a relayed call may ask to run.
_RELAY_MAX_TIMEOUT_SECS = 600
#: The most log lines one ``pod logs`` read may ask for: the page's own cap
#: (``http_api.api_dev_fleet_pod_logs``), so every read the page makes relays.
MAX_LOG_LINES = 1000
_DECIMAL_RE = re.compile(r"[1-9][0-9]*")

#: ``(args, timeout) -> (rc, stdout, stderr)``, installed by the sandboxed backend
#: (``server.main``) so the calls :func:`relayable` admits run in the gateway.
PodRelay = Callable[[list[str], int], Awaitable[tuple[int, str, str]]]
_relay: PodRelay | None = None


def install_relay(relay: PodRelay | None) -> None:
    """Route the calls :func:`relayable` admits through *relay*; ``None`` runs them here."""
    global _relay
    _relay = relay


def relayable(args: object, timeout: object) -> bool:
    """Whether *args* is one of the calls the backend asks the gateway to run.

    Each one reads pods, or stops one pinned to a checkout the call names, through the
    user service manager, which the sandboxed backend cannot reach: ``ls --json`` with
    ``--orphans`` / ``--usage``, ``status <pod> --json``, ``logs <pod> --json -n
    <count>`` with a count from 1 to :data:`MAX_LOG_LINES` written as the backend
    writes it, and ``down <pod> --json --expect-checkout <abs path>
    [--expect-missing]``. Starting a pod is not among them: that runs a checkout's
    code outside the sandbox, so only the owner's own request starts one
    (``gateway_routes``). The gateway redacts a relayed log before it answers.
    """
    if not (isinstance(timeout, int) and not isinstance(timeout, bool)):
        return False
    if not 0 < timeout <= _RELAY_MAX_TIMEOUT_SECS:
        return False
    if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
        return False
    verb, rest = args[0], args[1:]
    if verb == "ls":
        return "--json" in rest and len(set(rest)) == len(rest) and set(rest) <= _RELAY_LS_FLAGS
    if verb == "status":
        return len(rest) == 2 and is_pod_name(rest[0]) and rest[1] == "--json"
    if verb == "logs":
        return (
            len(rest) == 4
            and is_pod_name(rest[0])
            and rest[1:3] == ["--json", "-n"]
            and _is_log_line_count(rest[3])
        )
    if verb == "down":
        tail = rest[4:]
        return (
            len(rest) >= 4
            and is_pod_name(rest[0])
            and rest[1] == "--json"
            and rest[2] == "--expect-checkout"
            and os.path.isabs(rest[3])
            and tail in ([], ["--expect-missing"])
        )
    return False


def _is_log_line_count(value: str) -> bool:
    """Whether *value* is a ``-n`` count as the backend writes one: 1 to :data:`MAX_LOG_LINES`."""
    return (
        _DECIMAL_RE.fullmatch(value) is not None
        and len(value) <= len(str(MAX_LOG_LINES))
        and int(value) <= MAX_LOG_LINES
    )


#: The pod verbs that start, stop or read pod units, or read a unit's log, through the
#: user service manager.
_UNIT_VERBS = frozenset({"up", "restart", "down", "status", "ls", "logs"})


def keeps_session_services(args: list[str]) -> bool:
    """Whether ``kirocrew pod <args>`` drives pod units, and so needs the user manager.

    A call that also provisions runs the worktree's own pip and npm steps, which need no
    user manager, so it does not keep it.
    """
    return bool(args) and args[0] in _UNIT_VERBS and "--provision" not in args


async def spawn_here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
    """Run ``kirocrew pod <args>`` as this process's own child: ``(rc, stdout, stderr)``."""
    await runtime._warm_build_path()
    return await runtime._run_cmd(
        runtime._find_cli() + ["pod", *args],
        cwd=repository._repo(),
        env=pod_env(),
        timeout=timeout,
        keep_session_services=keeps_session_services(args),
    )


async def _spawn(args: list[str], *, timeout: int) -> tuple[int, str, str]:
    """``kirocrew pod <args>``: ``(rc, stdout, stderr)``, through the gateway when relayed.

    Kiro Crew's sandbox does not let a sandboxed process reach the user service
    manager, which pods run under, so the backend hands the calls :func:`relayable`
    admits to the gateway, which runs the same CLI as its own child. Every other call,
    and every call in the gateway itself (no relay installed), runs here.
    """
    if _relay is not None and relayable(args, timeout):
        return await _relay(list(args), timeout)
    return await spawn_here(args, timeout=timeout)


def _failure(args: list[str], rc: int, stdout: str, stderr: str) -> PodCliError:
    """The error for a call that did not answer: its output redacted, or its exit."""
    detail = runtime._redact((stderr or stdout or "").strip())
    # A spawn that never ran, or ran past its timeout, comes back as -1.
    return PodCliError(detail or f"pod {args[0]} exited {rc}", refused=rc > 0)


async def run(args: list[str], *, timeout: int) -> str:
    """``kirocrew pod <args>``'s standard output, or :class:`PodCliError`."""
    rc, stdout, stderr = await _spawn(args, timeout=timeout)
    if rc != 0:
        raise _failure(args, rc, stdout, stderr)
    return stdout


async def run_json(args: list[str], *, timeout: int) -> Any:
    """``kirocrew pod <args>``'s parsed JSON output, or :class:`PodCliError`."""
    stdout = await run(args, timeout=timeout)
    try:
        return json.loads(stdout)
    except ValueError as exc:
        raise PodCliError(f"pod {args[0]} returned unparseable JSON") from exc


async def status(name: str) -> dict[str, Any]:
    """``pod status <name> --json``, for a user action only; a backend it cannot ask raises."""
    doc = await run_json(["status", name, "--json"], timeout=_LIST_TIMEOUT_SECS)
    if not (
        isinstance(doc, dict)
        and isinstance(doc.get("backend_present"), bool)
        and doc.get("status") in ("up", "down")
    ):
        raise PodCliError("pod status returned an unexpected shape")
    return doc


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


async def down(
    name: str, expected_checkout: str, *, expect_missing: bool = False, timeout: int
) -> DownReport:
    """``pod down <name> --json --expect-checkout <path> [--expect-missing]``, read whole.

    Under the pod's name lock and before anything is stopped, the CLI compares the pin
    with *expected_checkout* and, with *expect_missing*, refuses while anything is at
    that path; then it stops the pod and reclaims its home. It prints one object on
    every exit, a refusal's and a hand-over's included, and exits 0 for
    :data:`STOPPED` and :data:`RECLAIMED` alone. An object whose outcome is unknown,
    or whose outcome and exit disagree, and a call that printed none raise
    :class:`PodCliError`: nothing is then known about what the call did.
    """
    args = ["down", name, "--json", "--expect-checkout", expected_checkout]
    if expect_missing:
        args.append("--expect-missing")
    rc, stdout, stderr = await _spawn(args, timeout=timeout)
    try:
        doc = json.loads(stdout)
    except ValueError:
        if rc != 0:
            raise _failure(args, rc, stdout, stderr) from None
        raise PodCliError("pod down returned unparseable JSON") from None
    outcome = doc.get("outcome") if isinstance(doc, dict) else None
    if outcome not in _DOWN_OUTCOMES or (rc == 0) != (outcome in _DOWN_DONE):
        raise PodCliError(f"pod down returned an unexpected answer (exit {rc})", refused=rc > 0)
    error = _text_or_none(doc.get("error"))
    had_home = doc.get("had_home")
    return DownReport(
        outcome=outcome,
        pin=_text_or_none(doc.get("pin")),
        refused=_text_or_none(doc.get("refused")),
        had_home=had_home if isinstance(had_home, bool) else None,
        error=runtime._redact(error) if error else None,
    )


def _named_rows(value: object, what: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(
        isinstance(row, dict) and isinstance(row.get("name"), str) for row in value
    ):
        raise PodCliError(f"pod ls returned an unexpected {what} shape")
    return value


async def listing(*, orphans: bool = False, usage: bool = False) -> PodListing:
    """The running pods, and with *orphans* the pod homes left behind, from one call.

    With *usage* each row also carries ``usage`` (level 76), the unit's live readout
    from one service-manager query, or ``None`` where there is none.

    ``pod ls --json --orphans`` refuses whole when the pod root cannot be listed, but
    the running pods are still knowable then, so a refusal is followed by a plain
    ``pod ls --json`` and the orphans read as unknown. A call that gave no answer is not
    repeated: a second one would wait as long. Every other failure raises.
    """
    flags = ["--usage"] if usage else []
    if not orphans:
        doc = await run_json(["ls", "--json", *flags], timeout=_LIST_TIMEOUT_SECS)
        rows = _named_rows(doc, "row")
        return PodListing({row["name"]: row for row in rows}, None)
    try:
        doc = await run_json(["ls", "--json", "--orphans", *flags], timeout=_LIST_TIMEOUT_SECS)
    except PodCliError as exc:
        if not exc.refused:
            raise
        runtime.logger.warning("dev-fleet: pod homes left behind are unknown: %s", exc)
        return await listing(usage=usage)
    if not isinstance(doc, dict):
        raise PodCliError("pod ls --orphans returned an unexpected shape")
    rows = _named_rows(doc.get("pods"), "row")
    left = _named_rows(doc.get("orphans"), "orphan")
    return PodListing({row["name"]: row for row in rows}, tuple(left))
