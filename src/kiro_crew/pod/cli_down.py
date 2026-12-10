"""``kirocrew pod down``: stop a pod and reclaim what it leaves, in one hold of its lock.

The verb's own module, so the pod verb layer (:mod:`kiro_crew.pod.cli`, which binds
:func:`_down` in its verb table and is the import path every caller and test uses) does
not grow with it. It reads that layer's ``_audit`` and ``_die`` through :func:`_facade`
at call time, so a test that patches either on ``kiro_crew.pod.cli`` reaches this verb
too.
"""

from __future__ import annotations

import argparse
import sys
from types import ModuleType

from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig


def _facade() -> ModuleType:
    """``kiro_crew.pod.cli``, read from ``sys.modules`` when called: the patch target.

    Looked up, never imported: the verb layer imports this module and is the only way
    into :func:`_down`, so it is loaded before the verb runs, and this module depends on
    it by no import.
    """
    return sys.modules["kiro_crew.pod.cli"]


def _down(cfg: PodConfig, args: argparse.Namespace) -> None:
    name = rt.validate_name(args.name)
    # The stop, the state it is judged against, and the env-file removal all move
    # together under the per-name mutex: unlinking the env file after releasing
    # the lock let a concurrent `up` — which pins its checkout under the same
    # mutex — have its fresh pin deleted by this stale teardown. Sampling
    # was_up/had_home OUTSIDE the lock had the same shape: a concurrent `up`
    # holding the lock meant we sampled "not running, nothing to reclaim", waited,
    # and then judged a REAL failure against that stale answer — swallowing it and
    # deleting the live pod's checkout pin.
    with rt.pod_name_mutex(cfg, name):
        expected = getattr(args, "expect_checkout", None)
        if expected is not None:
            refusal = read_json.pin_refusal(cfg, name, expected)
            if refusal:
                _facade()._audit("pod.down", "denied", f"name={name}", error=refusal)
                _facade()._die(f"{name}: {refusal}; nothing was stopped")
        was_up = rt.is_active(cfg, name)
        # Whether there is residue to reclaim is a separate question from whether
        # the pod is running: `down` is also the documented way to reclaim an
        # orphaned HOME left by a pod that went away without one.
        had_home = cfg.home_dir(name).exists()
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
        if cp.returncode != 0 and (was_up or had_home or rt.IS_MACOS or rt.IS_WINDOWS):
            _facade()._audit(
                "pod.down", "failure", f"name={name}", error=f"stop rc={cp.returncode}"
            )
            detail = (cp.stderr or "").strip()
            if rt.IS_WINDOWS:
                # The refusal names what could not be proven; this names the way out.
                detail = f"{detail} {rt.win_backend.MANUAL_RETIREMENT_POINTER}"
            _facade()._die(f"stopping pod {name} failed: {detail}")
        if rt.RECLAIMED_MARKER in (cp.stdout or ""):
            # Defense-in-depth for writers that bypass the mutex: a new pod
            # claimed this name mid-teardown. The old pod is gone, but the env
            # file now pins the NEW pod's checkout — leave it alone.
            _facade()._audit("pod.down", "allowed", f"name={name} was_up={was_up} reclaimed=1")
            print(
                f"pod '{name}' stopped — the name was immediately reclaimed by a new "
                "pod, whose state was left untouched"
            )
            return
        # Clear the pinned CHECKOUT= / SEED= so the next `up` re-resolves cleanly.
        env_file = cfg.env_file(name)
        if env_file.exists():
            env_file.unlink()
    _facade()._audit("pod.down", "allowed", f"name={name} was_up={was_up}")
    if was_up:
        print(f"pod '{name}' stopped — isolated HOME nuked (zero residue), live plane untouched")
    elif had_home:
        print(f"pod '{name}' was not running — reclaimed the isolated HOME it left behind")
    else:
        print(f"pod '{name}' was not running (nothing to stop)")
