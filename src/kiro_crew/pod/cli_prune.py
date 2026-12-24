"""``kirocrew pod prune``: reclaim the HOMEs no pod uses, many names in one call.

The verb's own module, so the pod verb layer (:mod:`kiro_crew.pod.cli`, which binds
:func:`_prune` in its verb table and is the import path every caller and test uses) does
not grow with it. As :mod:`kiro_crew.pod.cli_down` does, it reads that layer's
``_audit`` and ``_stdout_to_stderr`` through :func:`_facade` at call time, so a test that
patches either on ``kiro_crew.pod.cli`` reaches this verb too. Every delete goes
through ``rt.stop_pod``, the same drain-and-verify path ``pod down`` uses.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from types import ModuleType

from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig


def _facade() -> ModuleType:
    """``kiro_crew.pod.cli``, read from ``sys.modules`` when called: the patch target.

    Looked up, never imported: the verb layer imports this module and is the only way
    into :func:`_prune`, so it is loaded before the verb runs.
    """
    return sys.modules["kiro_crew.pod.cli"]


# ``prune --older-than`` accepts a single count+unit token. Deliberately a tiny
# local grammar (no dependency): days/hours/minutes/seconds cover every horizon
# an orphan sweep needs. The digit cap bounds the arithmetic: an unbounded
# count over ~1e308 would overflow the float timestamp subtraction; 9 digits of
# days is ~2.7 million years, ample and safely finite.
_OLDER_THAN_RE = re.compile(r"^(\d{1,9})([dhms])$")
_OLDER_THAN_UNIT_SECS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def _parse_older_than(spec: str) -> float:
    """``"3d"`` → seconds. Raises :class:`rt.PodError` for anything else, so the
    caller can audit the refusal and the dispatch layer still renders the
    documented one-line ``pod: …`` message."""
    m = _OLDER_THAN_RE.fullmatch(spec.strip())
    if not m:
        raise rt.PodError(
            f"invalid --older-than {spec!r} "
            f"(expected <N>d, <N>h, <N>m or <N>s with at most 9 digits, e.g. 3d)"
        )
    return int(m.group(1)) * _OLDER_THAN_UNIT_SECS[m.group(2)]


def _prune(cfg: PodConfig, args: argparse.Namespace) -> None:
    """Bulk-reclaim orphaned pod HOMEs (the N-at-once form of `pod down <name>`).

    Enumerates the orphan set ``ls --json --orphans`` reports as unused (the text
    ``ls`` sets apart a HOME whose unit systemd still holds, and the delete-time
    recheck below refuses it), optionally keeps anything whose last activity is
    younger than ``--older-than``, and reclaims each survivor through the same
    safe delete path ``down`` uses. Per-name results,
    because a prune where three of nine names succeeded must say which three —
    one aggregate "done" line would hide partial failure.
    """
    # An unusable backend is ONE refusal, not N per-name failures — and a
    # refused bulk-destructive invocation must still reach the audit trail, so
    # every refusal path out of this verb (dead backend, malformed duration,
    # failed orphan enumeration) is recorded as denied before the dispatch
    # layer renders the documented one-line error.
    try:
        rt.require_backend()
        # Age-gated by DEFAULT (3d): a bare `prune` must not sweep the
        # minutes-old crash HOME an operator is still debugging — its logs and
        # sessions are the only postmortem evidence, and the delete is
        # unrecoverable. `--all` is the explicit opt-in for a full sweep.
        threshold: float | None = None
        if not getattr(args, "prune_all", False):
            threshold = time.time() - _parse_older_than(args.older_than)
        orphans = rt.orphan_homes(cfg)
    except rt.PodError as exc:
        _facade()._audit(
            "pod.prune", "denied", f"older_than={args.older_than or 'all'}", error=str(exc)[:120]
        )
        raise
    dry_run = bool(getattr(args, "dry_run", False))
    results: list[dict[str, str]] = []
    for name in orphans:
        if threshold is not None:
            # A HOME that cannot be statted cannot be proven old enough —
            # skip it and keep going rather than abort the whole prune.
            try:
                last_alive = read_json.last_alive(cfg, name)
            except OSError as exc:
                results.append({"name": name, "status": "skipped", "detail": f"stat failed: {exc}"})
                continue
            if last_alive > threshold:
                results.append(
                    {"name": name, "status": "kept", "detail": "younger than --older-than"}
                )
                continue
        if dry_run:
            # Apply the DETERMINISTIC classification so the preview matches a
            # real run: an invalid name is skipped either way. The liveness
            # rechecks are moment-in-time and stay out of the preview.
            try:
                rt.validate_name(name)
            except rt.PodError:
                results.append(
                    {"name": name, "status": "skipped", "detail": "not a valid pod name"}
                )
                continue
            results.append({"name": name, "status": "would-reclaim", "detail": ""})
            continue
        if args.json:
            with _facade()._stdout_to_stderr():
                row = _prune_one(cfg, name)
            results.append(row)
        else:
            results.append(_prune_one(cfg, name))
    counts = {
        s: sum(1 for r in results if r["status"] == s)
        for s in ("reclaimed", "would-reclaim", "kept", "skipped", "failed")
    }
    failed = counts["failed"]
    # Invocation-level audit: the per-name events say what each delete decided,
    # but a bulk destructive verb must be visible in the trail even when it
    # touched nothing (empty set, all kept, dry run).
    _facade()._audit(
        "pod.prune",
        "allowed",
        f"total={len(results)} reclaimed={counts['reclaimed']} kept={counts['kept']} "
        f"skipped={counts['skipped']} failed={failed} dry_run={int(dry_run)}",
    )
    if args.json:
        # prune owns its machine shape; `ls --json` stays live-pods-only.
        print(json.dumps(results))
    elif not results:
        print("no orphaned pod HOMEs to prune")
    else:
        for r in results:
            detail = f"  {r['detail']}" if r["detail"] else ""
            print(f"  {r['name']:<26} {r['status']}{detail}")
        if dry_run:
            print(
                f"dry run: {counts['would-reclaim']} would be reclaimed, "
                f"{counts['kept']} kept, {counts['skipped']} skipped"
            )
        else:
            print(
                f"pruned: {counts['reclaimed']} reclaimed, {counts['kept']} kept, "
                f"{counts['skipped']} skipped, {counts['failed']} failed"
            )
    if failed:
        sys.exit(1)


def _prune_one(cfg: PodConfig, name: str) -> dict[str, str]:
    """Reclaim ONE orphaned HOME through the safe delete path; never raises.

    Structured so the SEL audit CANNOT be skipped: every decision path returns
    through :func:`_prune_one_decide`, and the single audit call here is the
    only exit. A per-name permission decision on a bulk-destructive verb that
    does not reach the trail is invisible to the operator — adding a new
    return path to the decide helper keeps this property by construction.
    """
    status, detail, outcome, err = _prune_one_decide(cfg, name)
    _facade()._audit("pod.prune", outcome, f"name={name}", error=err)
    return {"name": name, "status": status, "detail": detail}


def _prune_one_decide(cfg: PodConfig, name: str) -> tuple[str, str, str, str]:
    """The decision half of :func:`_prune_one`: ``(status, detail, outcome, error)``.

    Every delete routes through :func:`rt.stop_pod` — the path that drains the
    unit's processes and verifies the HOME is really gone — NEVER through
    ``cleanup_home`` directly, which would race the pod's own surviving
    processes (the exact defect the hook-based teardown removal fixed).

    Liveness is re-checked HERE, under the per-name mutex, and it must be
    STRICTER than the enumeration's ``--state=active`` filter: a unit in the
    ``Restart=on-failure`` backoff window reports ``activating`` (not active),
    so both the orphan scan and a bare ``is_active`` call miss it — and a
    ``systemctl stop`` would cancel the pending restart and delete a pod the
    operator considers running. Only a terminal state (``inactive``/``failed``
    with no restart pending) may proceed; anything else is refused, the same
    fail-closed reading the macOS plist recheck gives mid-``up`` names. A
    failure on one name is reported and the prune continues — partial progress
    beats an aborted sweep.
    """
    try:
        # A stray directory that is not a valid pod name (spaces, over-long)
        # can never have a unit or be reclaimed by `down`; refuse it by name
        # rather than shelling a bogus systemctl stop and reporting a failure
        # that would make every future prune exit nonzero.
        try:
            rt.validate_name(name)
        except rt.PodError as exc:
            return "skipped", "not a valid pod name", "denied", str(exc)[:120]
        with rt.pod_name_mutex(cfg, name):
            if rt.is_active(cfg, name):
                return "skipped", "pod is now active", "denied", "pod is now active"
            state, restarts = rt.unit_state(cfg, name)
            if state not in ("inactive", "failed") or restarts > 0:
                return (
                    "skipped",
                    f"unit is {state} (mid-transition or restarting, not orphaned)",
                    "denied",
                    f"unit state {state} restarts={restarts}",
                )
            # macOS: a per-pod plist means "installed" (a name mid-`up`), not
            # orphaned — same predicate orphan_homes applies, re-checked at
            # delete time for writers that bypass the mutex. Windows: its
            # per-pod `.cmd` wrapper carries exactly the same meaning.
            if rt.IS_MACOS and rt.launchd.plist_path(cfg, name).exists():
                return "skipped", "pod is now installed", "denied", "pod is now installed"
            if rt.IS_WINDOWS and rt.win_backend.task_script_path(cfg, name).exists():
                return "skipped", "pod is now installed", "denied", "pod is now installed"
            cp = rt.stop_pod(cfg, name)
            if cp.returncode != 0:
                err = (cp.stderr or "").strip() or f"stop rc={cp.returncode}"
                return "failed", err, "failure", err[:120]
            if rt.RECLAIMED_MARKER in (cp.stdout or ""):
                # The name was claimed by a new pod mid-teardown; its env file
                # now pins the NEW pod's checkout — leave it alone.
                return "skipped", "name claimed by a new pod", "allowed", ""
            # Clear the pinned CHECKOUT= / SEED= so a later `up` re-resolves
            # cleanly — the same post-reclaim step `down` performs. missing_ok:
            # exists()-then-unlink is a TOCTOU against a concurrent `down`.
            cfg.env_file(name).unlink(missing_ok=True)
    except (rt.PodError, OSError, subprocess.SubprocessError) as exc:
        # One name must never abort the sweep: containment covers the pod
        # error type AND the raw filesystem/subprocess failures underneath it
        # (an unwritable env dir, a timed-out systemctl) — an escaped exception
        # here would hide every result already earned and strand the tail.
        return "failed", str(exc), "failure", str(exc)[:120]
    return "reclaimed", "", "allowed", ""
