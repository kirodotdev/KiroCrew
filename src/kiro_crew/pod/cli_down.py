"""``kirocrew pod down``: stop a pod and reclaim what it leaves, in one hold of its lock.

The verb's own module, so the pod verb layer (:mod:`kiro_crew.pod.cli`, which binds
:func:`_down` in its verb table and is the import path every caller and test uses) does
not grow with it. It reads that layer's ``_audit`` and ``_die`` through :func:`_facade`
at call time, so a test that patches either on ``kiro_crew.pod.cli`` reaches this verb
too.

With ``--json`` the verb prints one object naming what its hold of the lock did
(:class:`DownReport`), so a caller that acts after the stop, removing the worktree for
one, reads a named outcome instead of prose:

* :data:`STOPPED`: the pod was running; it is stopped, its home deleted and verified
  gone, and its pin cleared.
* :data:`RECLAIMED`: nothing ran under the name; the home it left, if any (``had_home``),
  is deleted and verified gone, and its pin cleared.
* :data:`HANDED_OVER`: the stop finished, but a new pod claimed the name during the
  teardown (a writer that took no pod lock, which the launchd and Task Scheduler
  teardowns detect), so that pod's home and pin were left untouched.
* :data:`FAILED`: a guard refused before anything was stopped (``refused`` names it), or
  the stop did not complete and the pod may still run or its home survive. The env file
  is left as it was either way.

The process exits 0 for :data:`STOPPED` and :data:`RECLAIMED` only, so neither the exit
code nor the outcome read alone takes a refusal, a hand-over or an incomplete teardown
for success. The text form reads and prints what it always has.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any, NoReturn

from kiro_crew import platform_compat
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

STOPPED = "stopped"
RECLAIMED = "reclaimed"
HANDED_OVER = "handed_over"
FAILED = "failed"

#: ``refused``: the guard that refused before anything was stopped.
EXPECT_CHECKOUT = "expect_checkout"
EXPECT_MISSING = "expect_missing"


def _facade() -> ModuleType:
    """``kiro_crew.pod.cli``, read from ``sys.modules`` when called: the patch target.

    Looked up, never imported: the verb layer imports this module and is the only way
    into :func:`_down`, so it is loaded before the verb runs, and this module depends on
    it by no import.
    """
    return sys.modules["kiro_crew.pod.cli"]


def missing_refusal(checkout: str) -> str | None:
    """Why ``--expect-missing`` refuses for *checkout*, or ``None`` when nothing is there.

    Absent means no entry at all answers the path: :func:`os.lstat` raises
    ``FileNotFoundError``, or ``NotADirectoryError`` because a component on the way is a
    file. An entry of any kind is present, a link included wherever it points, a
    dangling one too, since a caller that expects the checkout gone must not take a
    link standing at its path for its absence. Any other error, a parent the CLI cannot
    search for one, refuses: "could not look" is not "gone".

    The path is looked at as spelled and as :func:`os.path.normpath` spells it, and is
    absent only when neither answers: a trailing separator or a ``.`` or ``..``
    component makes the system follow a link at the path's last name, so the spelled
    form alone would read a dangling link there as gone, and the lexical form alone
    can miss what a ``..`` after a link really reaches.
    """
    if not checkout:
        return "no checkout was named to expect"
    for path in dict.fromkeys((checkout, os.path.normpath(checkout))):
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError) as exc:
            reason = getattr(exc, "strerror", None) or exc
            return f"cannot tell whether the expected checkout is on disk ({reason})"
        return "the expected checkout is still on disk"
    return None


@dataclass
class DownReport:
    """What one ``pod down --json`` pass knows about pod *name*, for its one object.

    ``pin`` is the :func:`read_json.pin` read taken under the lock before anything is
    stopped, the one ``--expect-checkout`` is judged against. ``was_up`` and ``had_home``
    are read after the guards pass and before the stop, so both stay ``None`` when a
    guard refused.
    """

    name: str
    pin: dict[str, str | None] = field(default_factory=dict)
    was_up: bool | None = None
    had_home: bool | None = None

    def document(
        self, outcome: str, *, refused: str | None = None, error: str | None = None
    ) -> dict[str, Any]:
        """The object to print: every key always present, ``null`` where it is not known."""
        return {
            "name": self.name,
            "outcome": outcome,
            "pin": self.pin.get("pin"),
            "checkout": self.pin.get("checkout"),
            "was_up": self.was_up,
            "had_home": self.had_home,
            "refused": refused,
            "error": error,
        }


def _end(report: DownReport | None, message: str, outcome: str, **fields: str | None) -> NoReturn:
    """End ``pod down`` short of success: under ``--json`` its object first, then the refusal."""
    if report is not None:
        print(json.dumps(report.document(outcome, **fields)))
    _facade()._die(message)
    # `_die` exits. Exit here too should a patch make it return: a refusal always ends.
    sys.exit(1)


def _down(cfg: PodConfig, args: argparse.Namespace) -> None:
    name = rt.validate_name(args.name)
    expected = getattr(args, "expect_checkout", None)
    expect_missing = getattr(args, "expect_missing", False)
    if expect_missing and expected is None:
        # A usage error, as argparse's own are: ignoring the flag would stop a pod the
        # caller asked to spare while its checkout is still there.
        print("pod: --expect-missing needs --expect-checkout PATH", file=sys.stderr)
        sys.exit(2)
    report = DownReport(name) if getattr(args, "json", False) else None
    # The stop, the state it is judged against, and the env-file removal all move
    # together under the per-name mutex: unlinking the env file after releasing
    # the lock let a concurrent `up` — which pins its checkout under the same
    # mutex — have its fresh pin deleted by this stale teardown. Sampling
    # was_up/had_home OUTSIDE the lock had the same shape: a concurrent `up`
    # holding the lock meant we sampled "not running, nothing to reclaim", waited,
    # and then judged a REAL failure against that stale answer — swallowing it and
    # deleting the live pod's checkout pin.
    with rt.pod_name_mutex(cfg, name):
        pinned: dict[str, str | None] | None = None
        if report is not None:
            pinned = report.pin = read_json.pin(cfg, name)
        if expected is not None:
            # Both guards run here, under the lock and before the stop, so no `pod up`
            # can pin or start the name between a check and the teardown.
            guard = EXPECT_CHECKOUT
            refusal = read_json.pin_refusal(cfg, name, expected, pinned)
            if not refusal and expect_missing:
                guard = EXPECT_MISSING
                refusal = missing_refusal(expected)
            if refusal:
                _facade()._audit("pod.down", "denied", f"name={name}", error=refusal)
                _end(
                    report,
                    f"{name}: {refusal}; nothing was stopped",
                    FAILED,
                    refused=guard,
                    error=refusal,
                )
        was_up = rt.is_active(cfg, name)
        # Whether there is residue to reclaim is a separate question from whether
        # the pod is running: `down` is also the documented way to reclaim an
        # orphaned HOME left by a pod that went away without one.
        had_home = cfg.home_dir(name).exists()
        if report is not None:
            report.was_up, report.had_home = was_up, had_home
        # The teardown prints its diagnostics to stdout, which `--json` keeps for the
        # one object.
        quiet = _facade()._stdout_to_stderr() if report is not None else contextlib.nullcontext()
        with quiet:
            cp = rt.stop_pod(cfg, name)
        # A nonzero stop means the pod may still be live, or its HOME survived —
        # don't claim success or delete the env file. Gated on there being
        # something at stake: an inactive Linux name with no HOME left behind has
        # nothing to lose, and `systemctl stop` on an instance of a template that
        # was never installed reports "unit not loaded" — swallowing that keeps
        # `pod down <never-used-name>` the documented no-op it has always been.
        # When the pod WAS up, or a HOME is there to reclaim, the failure is
        # fatal: a reclaim that could not finish must not report success.
        # On macOS it is always fatal, because a loaded-but-dead agent has no pid
        # (was_up False) yet still needs its unload CONFIRMED before anything is
        # torn down. Windows is the same shape: a task whose gateway already died
        # leaves no supervised pid, so `was_up` is False while the task itself is
        # still registered and must be deleted before the HOME is reclaimed.
        # `--json` reports every failed stop, that no-op included, as `failed`: a
        # caller that acts on the outcome must never read an unconfirmed stop as done.
        # A detached stop of a name with no run record succeeds, so its failure is real.
        if cp.returncode != 0 and (
            report is not None
            or was_up
            or had_home
            or rt.IS_MACOS
            or rt.IS_WINDOWS
            or rt.detached.selected()
        ):
            _facade()._audit(
                "pod.down", "failure", f"name={name}", error=f"stop rc={cp.returncode}"
            )
            detail = (cp.stderr or "").strip()
            if rt.IS_WINDOWS and rt.HOME_IN_USE_MARKER not in (cp.stdout or ""):
                # The refusal names what could not be proven; this names the way out.
                # A HOME still in use names its own, and the procedure deletes it.
                detail = f"{detail} {rt.win_backend.MANUAL_RETIREMENT_POINTER}"
            _end(
                report,
                f"stopping pod {name} failed: {detail}",
                FAILED,
                error=detail or f"stop rc={cp.returncode}",
            )
        if rt.RECLAIMED_MARKER in (cp.stdout or ""):
            # Defense-in-depth for writers that bypass the mutex: a new pod
            # claimed this name mid-teardown. The old pod is gone, but the env
            # file now pins the NEW pod's checkout — leave it alone.
            _facade()._audit("pod.down", "allowed", f"name={name} was_up={was_up} reclaimed=1")
            handed_over = (
                f"pod '{name}' stopped — the name was immediately reclaimed by a new "
                "pod, whose state was left untouched"
            )
            if report is not None:
                _end(
                    report,
                    handed_over,
                    HANDED_OVER,
                    error=(
                        "a new pod claimed the name during the teardown; its home "
                        "and pin were left untouched"
                    ),
                )
            print(handed_over)
            return
        # Clear the pinned CHECKOUT= / SEED= so the next `up` re-resolves cleanly.
        with contextlib.suppress(FileNotFoundError):
            platform_compat.remove_with_retry(
                cfg.env_file(name),
                retry_hint="Delete it by hand once nothing has it open.",
                file_only=True,
            )
    _facade()._audit("pod.down", "allowed", f"name={name} was_up={was_up}")
    if report is not None:
        print(json.dumps(report.document(STOPPED if was_up else RECLAIMED)))
        return
    if was_up:
        print(f"pod '{name}' stopped — isolated HOME nuked (zero residue), live plane untouched")
    elif had_home:
        print(f"pod '{name}' was not running — reclaimed the isolated HOME it left behind")
    else:
        print(f"pod '{name}' was not running (nothing to stop)")
