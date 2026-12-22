"""``kirocrew pod <verb>`` — kubectl-style control of worktree test pods.

Thin verb layer over :mod:`kiro_crew.pod.runtime` / :mod:`kiro_crew.pod.unit`.
Dispatched from :func:`kiro_crew.cli_commands_pod._pod`. ``pod down`` is defined in
:mod:`kiro_crew.pod.cli_down` and bound in the verb table here.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterator, NoReturn

from kiro_crew import platform_compat, pod_host_sign_in
from kiro_crew.pod import env_overrides as pod_env_overrides
from kiro_crew.pod import home_liveness
from kiro_crew.pod import limits as pod_limits
from kiro_crew.pod import provision as prov
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import teardown_notice
from kiro_crew.pod.cli_down import _down
from kiro_crew.pod.config import POD_HEALTH_WAIT_SECS_DEFAULT, PodConfig
from kiro_crew.sel import sel
from kiro_crew.shell_quoting import shell_quoted
from kiro_crew.tips_text import truncate_summary

logger = logging.getLogger(__name__)
_SCENARIOS_TABLE_WIDTH = 100

# A verb handler: (config, parsed args) -> None.
PodHandler = Callable[[PodConfig, argparse.Namespace], None]


def _audit(operation: str, outcome: str, resources: str = "", error: str = "") -> None:
    """Emit a security-event-log (SEL) entry for a security-relevant pod operation
    (service start/stop, token mint, isolated-gateway boot). Best-effort — never
    let an audit failure break the verb, but LOG the failure so operators can
    detect audit gaps (a silently-dropped audit event defeats the purpose)."""
    try:
        sel().log_api_access(
            caller="cli",
            operation=operation,
            outcome=outcome,
            source="cli",
            resources=resources,
            error=error,
        )
    except Exception as exc:
        logger.warning("SEL audit failed for %s: %s", operation, exc)


def _die(msg: str) -> NoReturn:
    print(f"pod: {msg}", file=sys.stderr)
    sys.exit(1)


@contextlib.contextmanager
def _stdout_to_stderr() -> Iterator[None]:
    """Re-print on stderr whatever the block prints on stdout, for a ``--json`` verb.

    The delete path a verb runs in-process (``stop_pod`` -> ``cleanup_home``) prints
    its diagnostics to stdout; interleaved with the verb's one JSON document they
    would corrupt it. They stay visible on stderr, never parsed, and nothing is
    dropped, also when the block raises.
    """
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            yield
    finally:
        if buf.getvalue():
            print(buf.getvalue(), file=sys.stderr, end="")


@contextlib.contextmanager
def _provision_lock(cfg: PodConfig, name: str) -> Iterator[None]:
    """Exclude overlapping builds without holding the pod's lifecycle mutex."""
    cfg.pods_dir.mkdir(parents=True, exist_ok=True)
    # Keep the file: unlinking it lets contenders lock different inodes.
    with platform_compat.open_lock_file(cfg.pods_dir / f"{name}.provision.lock") as fd:
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(platform_compat.file_lock(fd, exclusive=True, wait=False))
            except BlockingIOError:
                message = (
                    f"another provision of {name} is already running; "
                    "wait for it to finish, then run it again"
                )
                _audit("pod.provision", "denied", f"name={name}", error=message)
                _die(message)
            yield


# The default health-wait budget for `pod up` is POD_HEALTH_WAIT_SECS_DEFAULT
# (pod.config). Override per-run with `pod up --wait-secs` or the env var below.
POD_HEALTH_WAIT_SECS_ENV = "KIROCREW_POD_HEALTH_SECS"
# Floor so a misconfigured tiny value cannot make every boot fail before the
# gateway has any chance to answer; ceiling so an absurd value cannot wedge
# `pod up` for hours or overflow float arithmetic on the deadline.
_POD_HEALTH_WAIT_FLOOR_SECS = 5
_POD_HEALTH_WAIT_CEIL_SECS = 3600
#: :func:`_wait_healthy` verdict: the pod was still serving when the budget expired,
#: having published no internal-API credential. Two causes reach it (a failed
#: credential write, or one that landed after the budget), so the message names both
#: the journal and the budget. Negative because the caller's success test is
#: membership in ``(200, 401, 403)``.
#:
#: Derived from ``rt.HEALTH_FOREIGN`` rather than a literal, and pinned distinct by a
#: test: the sentinels share one return channel, so a collision would route this
#: verdict into the foreign-port branch.
HEALTH_NO_CREDENTIAL = rt.HEALTH_FOREIGN - 1
#: The budget expired while the gateway WAS serving on the final poll, but not for
#: long enough to blame the credential write. Its own verdict because ``last_http``
#: is 0 here, which reads as "nothing ever answered", and the unit's ``restarts``
#: cannot tell either (it is nonzero for any pod that ever auto-restarted); the
#: remedy is a bigger budget. Derived from its sibling for the same reason.
HEALTH_SERVING_TOO_BRIEFLY = HEALTH_NO_CREDENTIAL - 1
#: The boot THIS command started recorded a terminal refusal (its ``.refused`` note
#: changed after the start). Nothing will ever answer the port, so the wait stops at
#: once instead of running out the budget: on macOS a refusal exits 0 so launchd does
#: not restart it, which leaves no failure in the unit state for the crash check to
#: see. Derived from its sibling for the same no-collision reason as above.
HEALTH_BOOT_REFUSED = HEALTH_SERVING_TOO_BRIEFLY - 1
#: How long a pod must have been CONTIGUOUSLY serving before the exhausted budget
#: is attributed to its credential write rather than to a slow boot: one poll
#: interval, the smallest span in which a gateway had a chance to publish.
_MIN_SERVING_SPAN_SECS = 1.0


def _refusal_stamp(cfg: PodConfig, name: str) -> tuple[int, ...]:
    """Identity of the pod's refusal note right now; ``()`` when there is none.

    Taken before ``start_pod`` and compared during the wait, so only a note THIS
    start wrote ends the wait: an earlier boot's note survives until a boot gets
    past every refusal, and must not be read as this one's. ``lstat`` never follows
    a link, and nothing here reads the note's contents.
    """
    try:
        st = os.lstat(cfg.refusal_file(name))
    except OSError:
        return ()
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _health_wait_secs(args: argparse.Namespace) -> int:
    """Resolve the `pod up` health-wait budget in seconds: flag > env > default.

    The env var must parse as a positive integer; a malformed value warns on
    stderr and falls back to the default rather than raising, so a typo in a
    profile cannot make `pod up` unbootable. The result is clamped to a small
    floor for the same reason in the other direction.
    """
    secs = getattr(args, "wait_secs", None)
    if secs is not None:
        if secs <= 0:
            # The warning promises the default, so the default is what applies:
            # an invalid explicit flag does not fall through to the env var.
            print(
                f"pod: ignoring --wait-secs {secs} (not a positive integer); "
                f"using the default {POD_HEALTH_WAIT_SECS_DEFAULT}s",
                file=sys.stderr,
            )
            secs = POD_HEALTH_WAIT_SECS_DEFAULT
    else:
        raw = os.environ.get(POD_HEALTH_WAIT_SECS_ENV, "").strip()
        if raw:
            try:
                secs = int(raw)
                if secs <= 0:
                    raise ValueError(raw)
            except ValueError:
                print(
                    f"pod: ignoring {POD_HEALTH_WAIT_SECS_ENV}={raw!r} (not a "
                    f"positive integer); using the default "
                    f"{POD_HEALTH_WAIT_SECS_DEFAULT}s",
                    file=sys.stderr,
                )
                secs = POD_HEALTH_WAIT_SECS_DEFAULT
    if secs is None:
        secs = POD_HEALTH_WAIT_SECS_DEFAULT
    return min(max(secs, _POD_HEALTH_WAIT_FLOOR_SECS), _POD_HEALTH_WAIT_CEIL_SECS)


def _retire_hint(name: str, *, deliberately: bool = False) -> str:
    """The one sentence that tells an operator how to retire a pod `up` left behind.

    Truthful on Windows, where `pod down` itself can refuse: a run whose producer
    cannot be proven gone (a boot that never claimed its reservation, a supervisor
    that died with a serving gateway) is preserved rather than reclaimed, and the
    operator must then follow the README's manual retirement instead of retrying a
    command that will keep refusing. The backend's refusal text never carries that
    pointer; this CLI is its only speaker, so it appears once.
    """
    verb = "Retire it deliberately" if deliberately else "Retire it"
    hint = f"{verb} with `kirocrew pod down {name}`."
    if rt.IS_WINDOWS:
        hint += " " + rt.win_backend.MANUAL_RETIREMENT_POINTER
    return hint


def _wait_healthy(
    cfg: PodConfig,
    name: str,
    port: int,
    tries: int = POD_HEALTH_WAIT_SECS_DEFAULT,
    superseded: str = "",
    refusal_mark: tuple[int, ...] | None = None,
    owner_proof: bool = False,
) -> int:
    """Poll until the pod is USABLE (serving 200/401/403 *and* credentialled), or
    bail fast on failure.

    *superseded* is the credential on disk BEFORE this command started the gateway;
    readiness requires a different one. A pod home survives a crash (``clear_marker``
    runs only on graceful shutdown), so a rebooted pod would otherwise read its
    predecessor's secret on the first poll. ``""`` when nothing is superseded: an
    ALREADY active pod's current credential is the right one.

    *owner_proof*, set for a pod this command started, makes a ready pod also wait,
    within the same budget, for the mint's ownership proof (``port_owner``
    answering ``OWNER_POD``): that proof reads the gateway's pid record, which the
    gateway writes before its credential, best-effort; when that early write is
    skipped (the lock was busy or the write failed), ``write_marker`` may write it
    after readiness, so it can still land after the credential.
    A pod whose ownership is still unproven when the budget ends is returned as
    ready, and the mint says why.

    Returns the HTTP code on success, or a negative sentinel on early failure:
      -1 = the unit's gateway crashed / is crash-looping (a broken worktree build
           — the thing under test won't boot, so there's nothing to wait for). The
           caller surfaces the gateway's own journal as the cause.
      ``rt.HEALTH_FOREIGN`` = the port answers, but another process owns it, so
           this pod's gateway cannot have bound it.
      :data:`HEALTH_NO_CREDENTIAL` = the pod was STILL serving when the budget
           expired, having published no internal-API credential for long enough to
           rule out a gateway that had only just bound, so the mint that follows
           this wait could never have succeeded.
      :data:`HEALTH_SERVING_TOO_BRIEFLY` = the pod was serving on the final poll but
           for less than that span, so the budget is what ran out rather than the
           credential write. The caller reports a slow boot and names the budget.
      :data:`HEALTH_BOOT_REFUSED` = the boot recorded a terminal refusal after
           *refusal_mark* (a :func:`_refusal_stamp` taken before the start), so
           the gateway will never answer. Not checked when *refusal_mark* is None,
           which is the case for a pod this command did not start.

    The credential is part of the success condition because a gateway publishes it
    only after its listener is bound: the port answers before the credential
    exists, and ``up`` mints immediately after this wait returns.

    ``tries`` is the WALL-CLOCK budget in seconds, enforced by a monotonic deadline
    (``pod up --wait-secs`` or ``KIROCREW_POD_HEALTH_SECS``). Polls run about once
    per second; a slow probe shortens the remaining sleeps, so the overrun is at
    most one probe. The credential check shares that budget. The exhausted-budget
    return is 0 only when NOTHING ever answered the port; otherwise it is the last
    real HTTP status seen.

    A foreign responder does NOT end the wait on sight: the pod's own gateway may
    still win the port back. It changes the ATTRIBUTION: a port held by somebody
    else is reported ahead of the generic crash verdict, whose journal would only
    say "address already in use".
    """
    saw_foreign = False
    last_http = 0
    serving_since = None
    deadline = time.monotonic() + max(tries, 1)
    while True:
        code = rt.health(cfg, name, port)
        # Timestamped AFTER the probe returns: `health` does real I/O, and crediting
        # its latency as serving time would let one slow 200 satisfy the serving
        # span on its own, reporting a slow boot as a credential failure.
        observed = time.monotonic()
        serving = code in (200, 401, 403)
        # Contiguous, so a gateway that served, dropped and came back is timed from
        # the comeback rather than credited with the gap.
        if not serving:
            serving_since = None
        elif serving_since is None:
            serving_since = observed
        live = rt.published_credential(cfg, name, port)
        if serving and live and live != superseded:
            # Ready. The proof wait below only delays this success, never turns it
            # into a failure verdict.
            while owner_proof and rt.port_owner(cfg, name, port) != rt.OWNER_POD:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(1.0, remaining))
            return code
        if code == rt.HEALTH_FOREIGN:
            saw_foreign = True
        elif serving:
            # Cleared only on POSITIVE proof of ownership, which a serving code is
            # not: `health` returns the status unchanged for ``OWNER_UNPROVEN`` (a
            # failed listener lookup), and "not provably foreign" is not "ours".
            # `port_owner` is asked only while the latch is set, so a normal boot
            # pays nothing.
            if saw_foreign and rt.port_owner(cfg, name, port) == rt.OWNER_POD:
                saw_foreign = False
        elif code > 0:
            # Any real HTTP answer is remembered: a gateway that served an error
            # and went silent DID answer, so 0 would misreport it as a slow boot.
            # Only NON-serving codes may land here: a remembered 200 would let the
            # exhausted-budget return report success for a pod with no credential.
            last_http = code
        state, restarts = rt.unit_state(cfg, name)
        # failed = exited non-zero and not restarting; restarts>0 = crash-looping.
        #
        # Not consulted while the port is SERVING: ``restarts`` is the unit's
        # CUMULATIVE NRestarts, never reset, so a recovered pod still waiting for
        # its credential would take the crash verdict and the caller would delete
        # its home. While serving, the only outcomes are success and the
        # credential verdict below.
        if not serving and refusal_mark is not None:
            # Ahead of the crash check: a refusal is positive knowledge of WHY the
            # gateway is not coming up, and on macOS it is the only signal there is
            # (the refusal exits 0, so the unit never reads as failed). A note that
            # is present AND differs from the pre-start stamp was written by this
            # start; an earlier boot's note is left alone, and one that vanished
            # means a boot cleared it on its way past every refusal.
            stamp = _refusal_stamp(cfg, name)
            if stamp and stamp != refusal_mark:
                return HEALTH_BOOT_REFUSED
        if not serving and (state == "failed" or restarts > 0):
            return rt.HEALTH_FOREIGN if saw_foreign else -1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            # Re-read before attributing anything: the credential read at the top
            # predates this iteration's I/O, and a credential published meanwhile
            # would otherwise be reported as missing, and the caller tears down
            # the pod on that verdict.
            live = rt.published_credential(cfg, name, port)
            if serving and live and live != superseded:
                return code
            if saw_foreign:
                return rt.HEALTH_FOREIGN
            # Ahead of the bare status: a pod STILL serving at the deadline with no
            # credential is not a slow boot, and its 200 would send the caller to a
            # mint that cannot succeed. Keyed on the contiguous serving span ending
            # at this LAST poll, not a sticky "ever served" flag, so a gateway that
            # served once and then died is not reported as healthy, and one that
            # bound in the final second reads as a slow boot.
            if (
                serving_since is not None
                and (time.monotonic() - serving_since) >= _MIN_SERVING_SPAN_SECS
            ):
                return HEALTH_NO_CREDENTIAL
            if serving:
                # Serving too briefly to blame the credential write. Neither its
                # code (a success code) nor ``last_http`` (0, "nothing answered")
                # describes it.
                return HEALTH_SERVING_TOO_BRIEFLY
            return code or last_http
        time.sleep(min(1.0, remaining))


def _wait_escalation_hint(name: str, wait_secs: int) -> str:
    """How to give a slow pod more time, or why there is no more to give.

    ``_health_wait_secs`` clamps to :data:`_POD_HEALTH_WAIT_CEIL_SECS`, so below the
    ceiling the advice names the smaller of double and the ceiling; at the ceiling
    there is nothing more to ask for. Shared by both exhausted-budget verdicts.
    """
    if wait_secs >= _POD_HEALTH_WAIT_CEIL_SECS:
        return (
            f"The budget is already at its {_POD_HEALTH_WAIT_CEIL_SECS}s ceiling, so a "
            f"longer wait cannot be requested -- this is the worktree's own boot time "
            f"to fix."
        )
    raised = min(wait_secs * 2, _POD_HEALTH_WAIT_CEIL_SECS)
    return (
        f"Raise the wait with `kirocrew pod up {name} --wait-secs {raised}` or "
        f"{POD_HEALTH_WAIT_SECS_ENV}={raised}."
    )


def _resolve_or_die(cfg: PodConfig, name: str) -> Path:
    try:
        return rt.resolve_checkout(cfg, name, cwd=Path.cwd())
    except rt.PodError as exc:
        _die(str(exc))


def _checkout_arg_or_die(raw: str) -> Path:
    """The checkout ``pod up --checkout`` boots: *raw* resolved once to its real path.

    Every link on the way is followed here and never again: this one path is the one
    provisioned, compared with the pin, pinned and booted, so a link swapped in after
    the check cannot change which checkout the pod runs. A path that does not resolve,
    or resolves to something other than a directory, refuses before anything is written.
    """
    if not raw:
        _die("--checkout names no path")
    try:
        real = Path(os.path.realpath(Path(raw).expanduser(), strict=True))
        is_dir = real.is_dir()
    except (OSError, RuntimeError, ValueError) as exc:
        _die(f"--checkout {raw!r} does not resolve ({exc}); nothing was started")
    if not is_dir:
        _die(f"--checkout {raw!r} resolves to {str(real)!r}, which is not a directory")
    return real


def _refuse_a_repin(cfg: PodConfig, name: str, checkout: Path) -> None:
    """Exit with a ``pod.up`` denial row when *name* must not be pinned to *checkout*."""
    refusal = read_json.repin_refusal(cfg, name, str(checkout))
    if refusal:
        _audit("pod.up", "denied", f"name={name}", error=refusal)
        _die(f"{name}: {refusal}; nothing was started")


# verbs
def _home_holds_state(cfg: PodConfig, name: str) -> bool:
    """Return whether the pod home already contains state or is unusable."""
    home = cfg.home_dir(name)
    try:
        return home.exists() and (not home.is_dir() or any(home.iterdir()))
    except OSError:
        return True


def _verify_seed_landed(cfg: PodConfig, name: str, scenario: str, home_was_populated: bool) -> None:
    """Refuse to report success when a requested scenario did not reach the home."""
    landed = rt.seeded_scenario_in_home(cfg, name)
    if home_was_populated:
        held = f"scenario {landed!r}" if landed else "state from an earlier boot"
        _audit(
            "pod.up",
            "failure",
            f"name={name} seed={scenario}",
            error="populated home seed request refused before start",
        )
        _die(
            f"{name!r} already held {held}, so --seed {scenario} was NOT applied — "
            "a populated home is never re-seeded. The pod was not started, because "
            "cleanup after a failed start would otherwise be allowed to delete that "
            "existing state. To restart it unchanged: "
            f"kirocrew pod up {name}. To boot it fresh: "
            f"kirocrew pod down {name}, then kirocrew pod up {name} --seed {scenario}"
        )
    if landed == scenario:
        return
    _audit("pod.up", "failure", f"name={name} seed={scenario}", error="seed did not land")
    found = f"it holds scenario {landed!r} instead" if landed else "its home holds no fixture"
    _die(
        f"{name}: the pod is up, but --seed {scenario} did NOT land — {found}.\n"
        f"  The per-pod boot override should point systemd at this checkout: "
        f"{rt.unit_mod.dropin_path(cfg, name)}.\n"
        f"  Its boot log: kirocrew pod logs {name}\n"
        f"  Then retry:   kirocrew pod down {name}\n"
        f"                kirocrew pod up {name} --seed {scenario}"
    )


def _require_up_user_bus(name: str, verb: str = "up") -> None:
    """Diagnose Linux user-bus reachability before pod-up preparation.

    launchd and Task Scheduler keep their established gates at the operations
    that use them. Running those capability probes here would mutate host
    service state before pod-up reaches its platform-specific seam. *verb* names
    the operation in the audit record, so a refused restart is logged as
    ``pod.restart`` rather than ``pod.up``.
    """
    if not rt.IS_LINUX:
        return
    try:
        rt.require_backend()
    except rt.PodError as exc:
        _audit(f"pod.{verb}", "failure", f"name={name}", error=str(exc)[:120])
        raise


def _limit_updates(name: str, args: argparse.Namespace) -> dict[str, str]:
    """``MEMORY=`` / ``CPU=`` env-file updates from ``--memory`` / ``--cpu``.

    Validated and normalised here, before anything is provisioned or started, so
    a bad value is refused with nothing changed. Platforms that cannot enforce a
    ceiling still record it, so the pod keeps it if the checkout later moves to a
    host that can; the note says it is not enforced here.
    """
    updates: dict[str, str] = {}
    try:
        raw_mem = getattr(args, "memory", None)
        if raw_mem:
            updates[pod_limits.MEMORY_KEY] = pod_limits.normalize_memory(raw_mem)
        raw_cpu = getattr(args, "cpu", None)
        if raw_cpu:
            updates[pod_limits.CPU_KEY] = pod_limits.normalize_cpu(raw_cpu)
    except pod_limits.LimitError as exc:
        verb = getattr(args, "pod_action", None) or "up"
        _audit(f"pod.{verb}", "denied", f"name={name}", error="invalid ceiling")
        _die(str(exc))
    if rt.IS_MACOS and updates:
        print(
            "pod: note: launchd has no cgroups, so --memory and --cpu are recorded "
            "but not enforced on macOS.",
            file=sys.stderr,
        )
    elif rt.IS_WINDOWS and updates:
        print(
            "pod: note: --memory and --cpu are recorded but not enforced on Windows; "
            "the pod's Job object keeps the resource_limits ceilings.",
            file=sys.stderr,
        )
    return updates


def _env_overrides(name: str, args: argparse.Namespace) -> dict[str, str]:
    """Checked ``--env`` overrides, refused before anything changes."""
    try:
        return pod_env_overrides.parse_assignments(getattr(args, "env", None) or [])
    except pod_env_overrides.EnvOverrideError as exc:
        _audit("pod.up", "denied", f"name={name}", error="invalid env override")
        _die(str(exc))


def _up(cfg: PodConfig, args: argparse.Namespace) -> None:
    name = rt.validate_new_name(args.name)
    _require_up_user_bus(name)
    limit_updates = _limit_updates(name, args)
    env_overrides = _env_overrides(name, args)
    explicit_checkout = getattr(args, "checkout", None)
    if explicit_checkout is None:
        checkout = _resolve_or_die(cfg, name)
    else:
        checkout = _checkout_arg_or_die(explicit_checkout)
        # Before any build, so a pod pinned elsewhere costs no provisioning; the
        # check under the lock below is the one that decides.
        _refuse_a_repin(cfg, name, checkout)

    scenario = ""
    if args.seed and rt.is_scenario_ref(args.seed):
        try:
            rt.resolve_seed_scenario(args.seed)
        except rt.PodError as exc:
            _audit("pod.up", "denied", f"name={name}", error="unknown seed scenario")
            _die(str(exc))
        scenario = args.seed

    # Graduated, teaching errors + auto-provisioning. The venv is cheap and
    # idempotent so we build it on demand; the dist is the slow SPA build, so we
    # only run it under explicit --provision consent and otherwise fail loud.
    if getattr(args, "provision", False):
        with _provision_lock(cfg, name):
            if not prov.provision(checkout, build=True):
                _die(f"provisioning {name!r} failed (see output above)")
    else:
        if not prov.has_venv(checkout) and not prov.ensure_venv(checkout):
            _die(f"could not build venv for {name!r} (see output above)")
        if not prov.has_dist(checkout):
            _die(
                f"no built dist for {name!r}.\n"
                f"  Build it (slow, one-time):  cd {shell_quoted(checkout / 'website')}\n"
                f"                              npm run build\n"
                f"  Or let pod do the full chain: kirocrew pod up {name} --provision"
            )

    # With the checkout's venv in place: an engine root its own resolver would skip or
    # shadow is refused here, before anything changes, not ignored at boot.
    engine_root = env_overrides.get(pod_env_overrides.KAS_ENGINE_DIR_KEY)
    if engine_root:
        why = pod_env_overrides.engine_root_refusal(
            engine_root,
            checkout,
            cfg.home_dir(name),
            pod_env_overrides.pod_engine_env(cfg, name, os.environ),
        )
        if why:
            _audit("pod.up", "denied", f"name={name}", error="invalid env override")
            _die(why)

    port = rt.derive_port(cfg, name)
    if port == cfg.live_port:
        _audit("pod.up", "denied", f"name={name}", error="derived port is the live plane")
        _die(f"refusing: derived port is the live plane :{cfg.live_port}")

    # Pin the resolved checkout BEFORE starting the unit so the service-booted
    # gateway (and any Restart= re-exec) resolves it without shelling git from a
    # clean environment. SEED (if any) is merged in without clobbering the pin.
    # The whole pin -> start transaction holds the per-name mutex: without it, a
    # concurrent `down` finishing its sweep after our pin would delete the pin we
    # just wrote and this pod would crash-loop on boot. The pod's own boot
    # (`pod _run`) deliberately takes no lock, so holding this across the health
    # wait cannot deadlock against the process we are waiting for.
    with rt.pod_name_mutex(cfg, name):
        if explicit_checkout is not None:
            _refuse_a_repin(cfg, name, checkout)
        rt.pin_checkout(cfg, name, checkout)
        # Boot-time settings, merged into a single env-file write. ``boot`` reads
        # them once at start, so recording one against a live pod would look
        # applied and change nothing until a restart -- hence the note below.
        # Read defensively, as ``provision`` above is: hand-built Namespaces in
        # tests (and older callers) may not carry every key.
        env_updates: dict[str, str] = {}
        boot_flags: list[str] = []
        if args.seed:
            env_updates["SEED"] = args.seed
        approval = getattr(args, "approval", None)
        if approval:
            env_updates["APPROVAL"] = approval
            boot_flags.append(f"--approval {approval}")
        crons = bool(getattr(args, "crons", False))
        if crons:
            env_updates["CRONS"] = "1"
            boot_flags.append("--crons")
        no_embeddings = bool(getattr(args, "no_embeddings", False))
        if no_embeddings:
            env_updates["EMBEDDINGS"] = "0"
            boot_flags.append("--no-embeddings")
        env_updates.update(limit_updates)
        boot_flags.extend(f"--{k.lower()} {v}" for k, v in limit_updates.items())
        override_updates = pod_env_overrides.env_file_updates(
            env_overrides, rt.read_env_file(cfg, name)
        )
        env_updates.update(override_updates)
        # A cleared override is a boot setting too: on a running pod it takes
        # effect only at the next boot, so it must reach the note below.
        boot_flags.extend(f"--env {k}={v}" for k, v in override_updates.items())

        # Read the unit's state BEFORE choosing a port, and inside the mutex: the
        # two questions are one decision. An `up` against an already-active pod is
        # a restart, and that pod's port is legitimately busy BECAUSE IT OWNS IT --
        # probing would find it taken and move a running pod out from under every
        # reader. Only a pod that is not running is choosing a port at all.
        was_active = rt.is_active(cfg, name)
        if not was_active and rt.IS_WINDOWS and rt.win_backend.pid_record_present(cfg, name):
            # A record that reads as no process may still be a running pod's (held
            # by another program, or mid-rewrite), and `start` refuses it anyway.
            _audit("pod.up", "denied", f"name={name}", error="pid record unproven")
            _die(
                f"refusing: pod {name!r} may be running, but its pid record "
                f"{rt.win_backend.pid_record_path(cfg, name)} cannot be read, is empty "
                f"or names no live gateway, so :{port} was left as it is. If the pod "
                "still answers there, another program may be holding that file: retry "
                f"`kirocrew pod up {name}`. If nothing answers, retiring the pod deletes "
                f"its home. {_retire_hint(name)}"
            )
        home_was_populated = _home_holds_state(cfg, name)
        # Empty on the already-active path and set only where a gateway is really
        # started (see the capture beside `start_pod`). An already-active pod is not
        # a new generation, so its current credential is the correct one and the
        # health wait must accept it rather than wait it out for the whole budget.
        superseded_credential = ""
        # Where this start's log output begins, taken beside `start_pod`. None
        # on the already-active path, which reports the tail as it stands.
        journal_since: dict[str, int] | None = None
        # The refusal note's identity before THIS command's start; None when this
        # command starts nothing, so the wait never reads a refusal for a pod that
        # was already running.
        refusal_mark: tuple[int, ...] | None = None
        # Set only where `start_pod` actually returned success, so it records what
        # THIS invocation did rather than what a probe inferred about the unit. The
        # failed-wait cleanup keys on it because that cleanup can delete a home.
        started_here = False
        # State that predates this command must be judged BEFORE `start_pod`:
        # any failed health wait calls `stop_pod`, whose zero-residue cleanup is
        # allowed to delete the pod home. Post-health verification remains for a
        # fresh home, where the state belongs to this start transaction.
        if scenario and home_was_populated:
            _verify_seed_landed(cfg, name, scenario, home_was_populated=True)
        if not was_active:
            # Asked BEFORE allocating, because allocation records a claim that would
            # then look like ours. An operator's deliberate `PORT=` must not acquire
            # the PORT_AUTO marker: that marker is what licenses a later relocation,
            # so stamping it here would silently convert a pin the operator set into
            # one this code may move -- defeating the guarantee that a pin you set is
            # never moved automatically.
            operator_pin = rt.operator_pinned(cfg, name)
            # The plane lock, INSIDE the name lock, covers choose -> start. Two
            # DIFFERENT colliding names hold disjoint NAME locks, so without this
            # both could probe one port free and both boot onto it. See
            # `pod_plane_mutex` for the window this shrinks and the one it leaves.
            with rt.pod_plane_mutex(cfg):
                try:
                    port, displaced_from = rt.allocate_port(cfg, name)
                except rt.PodError as exc:
                    _audit("pod.up", "denied", f"name={name}", error="port unavailable")
                    _die(f"refusing: {exc}")
                # Record the claim on EVERY allocation, not only when the port
                # moved. A unit is `Type=simple`, so `start_pod` returns before the
                # gateway binds; until then a bind probe reports this port free and a
                # concurrently-starting colliding name would be handed the same one.
                # The recorded claim is visible immediately, which is what makes the
                # concurrent case behave like the sequential one.
                #
                # This makes the cksum derivation a default HINT rather than a
                # contract: after its first `up` a pod's port comes from its
                # recorded claim, not from the formula. That is the intended
                # trade -- an explicit ownership claim is what the pod plane needs,
                # and it degrades gracefully, since the formula still chooses the
                # first-preference port for every pod that has never come up.
                env_updates["PORT"] = str(port)
                # The unit boots with a clean environment, so the boot reads this
                # host's data home from here to decide whether to lend its sign-in.
                env_updates[pod_host_sign_in.HOST_HOME_KEY] = pod_host_sign_in.host_home_for_pod()
                if operator_pin:
                    # CLEAR any marker left from an earlier automatic allocation.
                    # Without this the stale value outlives the pin it described, and
                    # the trap is a natural user action rather than a coincidence:
                    # having seen the pod moved to :7850, an operator pins :7850 --
                    # which now MATCHES the old marker, so their deliberate pin reads
                    # as machine-made and may be relocated out from under them.
                    # Emptied rather than deleted because `write_env_file` merges and
                    # has no delete; an empty value does not parse as a port, so an
                    # empty marker reads as no marker.
                    env_updates[rt.AUTO_PORT_KEY] = ""
                else:
                    env_updates[rt.AUTO_PORT_KEY] = str(port)
                if displaced_from is not None:
                    print(
                        f"pod: {name!r} moved to :{port} -- :{displaced_from} is "
                        f"already in use. Pinned PORT={port} so every reader "
                        f"agrees; `kirocrew pod url {name}` prints it.",
                        file=sys.stderr,
                    )
                if env_updates:
                    rt.write_env_file(cfg, name, env_updates)
                # Read the OUTGOING credential before the gateway can replace it:
                # this is the value the health wait must refuse to accept as proof
                # that the generation we are about to start has published its own.
                # A crashed pod leaves its predecessor's secret behind (nothing
                # clears it), so without this capture the wait is satisfied by the
                # dead generation on its very first poll. Read here rather than at
                # the top of `_up` because the port is only final once allocation
                # has run, and the credential is keyed by port.
                superseded_credential = rt.published_credential(cfg, name, port)
                journal_since = rt.journal_mark(cfg, name)
                refusal_mark = _refusal_stamp(cfg, name)
                cp = rt.start_pod(cfg, name)
                if cp.returncode != 0:
                    _audit(
                        "pod.up",
                        "failure",
                        f"name={name} port={port}",
                        error="backend start failed",
                    )
                    _die(f"starting pod {name} failed: {(cp.stderr or '').strip()}")
                started_here = True
        else:
            # A Windows gateway whose supervisor died is serving outside any
            # drainable Job; adopting it would mint a credential `down` cannot revoke.
            orphaned = rt.win_backend.unsupervised_reason(cfg, name) if rt.IS_WINDOWS else None
            if orphaned is not None:
                _audit("pod.up", "denied", f"name={name}", error="unsupervised gateway")
                _die(
                    f"refusing: pod {name!r} is serving, but {orphaned}, so nothing "
                    "contains its gateway and no token was issued. "
                    f"{rt.win_backend.MANUAL_RETIREMENT_POINTER}"
                )
            # Re-resolve INSIDE the lock. `port` above was read before we held it,
            # so a concurrent same-name `up` that pinned a fallback in the meantime
            # would leave us holding the OLD port -- and the health wait below
            # stops the unit when it cannot reach `port`, which would tear down the
            # pod that other `up` just successfully started.
            port = rt.derive_port(cfg, name)
            if env_updates:
                rt.write_env_file(cfg, name, env_updates)
            if boot_flags:
                joined = " ".join(boot_flags)
                # `pod restart` refuses on Windows, so name the remedy that works there.
                apply_now = (
                    f"`kirocrew pod down {name}`, then `kirocrew pod up {name} {joined}`, "
                    "applies it now with a fresh home."
                    if rt.IS_WINDOWS
                    else f"`kirocrew pod restart {name}` applies it now and keeps the pod's home."
                )
                print(
                    f"pod: note: {joined} recorded for {name!r}, but that pod is already "
                    f"running, so it applies on the next boot. {apply_now}",
                    file=sys.stderr,
                )
        # Record boot-time settings: a pod in `yolo` auto-approves every tool, one
        # with the scheduler on runs work unattended, and one without embeddings
        # answers search from a different index than a normal pod -- so the audit
        # trail must say so rather than recording only that a pod came up. Mark the
        # requested-but-not-yet-effective case: `boot` reads these once at start,
        # so a setting recorded against a live pod has not applied yet.
        # `embeddings=off` is keyed on what the pod boots WITH, not on this command's
        # flag. The merge-preserving env file keeps EMBEDDINGS=0 from an earlier `up`,
        # so a re-up without the flag boots the same embedding-light pod; and a
        # KIROCREW_SKIP_MODEL_DOWNLOAD=1 already in this environment is what
        # pod_context hands every `pod exec` and what an inheriting boot carries,
        # with no key ever written. Either pod answers search from a different
        # index, and a row that said nothing would contradict the journal line
        # `boot` prints for both (it keys on the effective env the same way).
        embeddings_off = (
            no_embeddings
            or rt.embeddings_disabled(rt.read_env_file(cfg, name))
            or os.environ.get(rt.SKIP_MODEL_DOWNLOAD_ENV) == "1"
        )
        resources = f"name={name} port={port}"
        if approval:
            resources += f" approval={approval}"
        if crons:
            resources += " crons=on"
        if embeddings_off:
            resources += " embeddings=off"
        for key, val in limit_updates.items():
            resources += f" {key.lower()}={val}"
        if env_overrides:
            # Key names only: the audit row says a double is in play, not where.
            resources += f" env={','.join(env_overrides)}"
        if boot_flags and was_active:
            resources += " applied=next_boot"
        _audit("pod.up", "allowed", resources)

        wait_secs = _health_wait_secs(args)
        code = _wait_healthy(
            cfg,
            name,
            port,
            tries=wait_secs,
            superseded=superseded_credential,
            refusal_mark=refusal_mark,
            # Under --no-token too: the agent pod surface mints as soon as `up` exits.
            owner_proof=started_here,
        )
        if code not in (200, 401, 403):
            # A pod IS the worktree's own gateway. If it won't boot, that's a broken
            # worktree build (bad import / config / unbuilt dist) — NOT a pod-tooling
            # fault. Surface the gateway's own journal so the dev fixes the real cause,
            # and stop a unit this command started so we don't leak a crash-looping
            # service — stopping only, when the home predates us, because reclaiming
            # it would delete state this command did not create.
            #
            # This failure cleanup runs INSIDE the same mutex hold as our start:
            # released between the two, a down + replacement up could interleave
            # during the health wait, and the stop below would then act on the
            # REPLACEMENT pod. Holding the lock across the whole boot transaction
            # means the pod stopped here can only be the one we started.
            tail = rt.recent_journal(cfg, name, 30, since=journal_since)
            print(tail, file=sys.stderr)
            # Read before the teardown below can touch anything, like the unit
            # state: the verdict must quote the refusal this boot recorded.
            refused_why = rt.refusal_reason(cfg, name) if code == HEALTH_BOOT_REFUSED else None
            # Attribution must be read BEFORE stop_pod tears the unit down:
            # after the stop, unit_state cannot tell a slow boot from a dead
            # gateway. Positive evidence only, and the two inputs that can carry
            # it are kept apart. HEALTH_SERVING_TOO_BRIEFLY is the port itself
            # answering, which needs no corroboration. code == 0 means nothing
            # ever answered, so liveness has to come from the unit: an
            # active/activating unit with zero restarts is the inverse of the
            # crash signal _wait_healthy returns -1 on, while "unknown" and
            # "inactive" keep the timeout verdict. A real HTTP error like 404/5xx
            # is neither: the gateway IS serving and its health route is broken,
            # which more wait can never fix, so it keeps the timeout verdict too.
            still_starting = False
            if code == HEALTH_SERVING_TOO_BRIEFLY:
                # No unit read at all: the port answering on the final poll is
                # stronger evidence the gateway is alive than anything the unit can
                # say, and it is evidence the unit read actively contradicts --
                # `restarts` is cumulative with nothing in this package resetting it,
                # so a recovered pod fails `restarts == 0` forever and would be
                # reported as never healthy while it was answering 200.
                still_starting = True
            elif code == 0:
                state, restarts = rt.unit_state(cfg, name)
                still_starting = state in ("active", "activating") and restarts == 0
            # Two questions, deliberately not one. Stopping is owed whenever THIS
            # invocation started the gateway: the unit is `Restart=on-failure` with
            # `RestartSec=5` and no `StartLimit` override, so a crash outside
            # `RestartPreventExitStatus` (an import error exits 1) respawns every five
            # seconds forever; the 5s gap never fills systemd's ten-second burst
            # window, so the rate limiter never retires it.
            #
            # Deleting is permitted only when this invocation ALSO created the home:
            # `stop_pod` reaches `cleanup_home`, which rmtree's the isolated HOME with
            # its sessions and config, so state that predates the command must survive.
            #
            # Neither question is answerable from `is_active`: `systemctl is-active
            # --quiet` succeeds only for `active`, so a pod in `activating` or restart
            # backoff reads as not running. `started_here` (set where `start_pod`
            # succeeded) and `home_was_populated` (read before it, fails closed) are
            # recorded facts instead. A broken pod that is not ours is `pod down`'s job.
            destroyed = started_here and not home_was_populated
            halted = started_here and home_was_populated
            halt_failed = ""
            stop_failed = ""
            if destroyed:
                # The return code is inspected for the same reason `halt_pod`'s is:
                # the notice below claims this command tore the pod down, and this
                # call is the only evidence for that claim. A non-zero `stop_pod`
                # means the gateway may still be live or its HOME survived, and an
                # operator told it was cleaned up would leave a crash-looping unit
                # running on a port they believe is free.
                stop = rt.stop_pod(cfg, name)
                if stop.returncode != 0:
                    detail = (stop.stderr or stop.stdout or "").strip()
                    stop_failed = (
                        f" Tearing it down FAILED (rc={stop.returncode}), so the gateway "
                        f"may still be running and its isolated home may survive: "
                        f"{detail or 'no diagnostic'}"
                    )
            elif halted:
                # The return code is inspected rather than discarded, because the
                # notice below claims the service was stopped and this call is the
                # only evidence for that claim. `halt_pod` returns non-zero for the
                # cases that matter most -- a Linux reload it refused to proceed
                # without, a launchd bootout or a Windows retirement it could not
                # confirm -- and every one of them leaves the gateway RUNNING. An
                # operator told "stopped" would then leave a crash-looping unit in
                # place believing it was handled, which is the failure this whole
                # branch exists to prevent.
                halt = rt.halt_pod(cfg, name)
                if halt.returncode != 0:
                    detail = (halt.stderr or halt.stdout or "").strip()
                    halt_failed = (
                        f" Stopping it FAILED (rc={halt.returncode}), so the gateway may "
                        f"still be running: {detail or 'no diagnostic'}"
                    )
            # Computed ONCE and appended to every verdict below, because the guard is
            # verdict-independent and the notice has to be too. Saying nothing on four
            # of five exits leaves the operator believing `up` cleaned up after itself,
            # and the next thing they do is derived from that belief -- rerunning, or
            # reallocating the port under a live gateway. Each branch states only what
            # this command DID, never what the unit is doing: a pod that has genuinely
            # failed is not running, so claiming it is would replace one false
            # impression with another.
            if destroyed:
                # Said when clean too, or "process alive" reads as a pod still starting.
                # rc 0 with the marker: a new pod claimed the name mid-teardown.
                left_running = (
                    f"{stop_failed} {_retire_hint(name)}"
                    if stop_failed
                    else (
                        " This command then stopped the pod it created, and the name was "
                        "immediately reclaimed by a new pod, whose state was left untouched."
                        if rt.RECLAIMED_MARKER in (stop.stdout or "")
                        else teardown_notice.removed_pod_notice(cfg.home_dir(name))
                    )
                )
            elif halted:
                left_running = (
                    " The gateway this command started has been stopped, but its "
                    "isolated home was KEPT because it held state beforehand. Reclaim "
                    f"it deliberately with `kirocrew pod down {name}`.{halt_failed}"
                    if not halt_failed
                    else (
                        " Its isolated home was KEPT because it held state beforehand."
                        f"{halt_failed} {_retire_hint(name)}"
                    )
                )
            else:
                left_running = (
                    " This pod was NOT stopped: this command did not start it, and "
                    "tearing it down would delete an isolated home it did not create. "
                    f"{_retire_hint(name, deliberately=True)}"
                )
            if code == HEALTH_BOOT_REFUSED:
                # The boot told us why it stopped, so say that rather than "still
                # starting" (false: it has exited) or "the worktree build" (false:
                # the refusal names its own cause, usually the pod home).
                _audit(
                    "pod.up",
                    "failure",
                    f"name={name} port={port}",
                    error="boot refused",
                )
                _die(
                    f"{name}: the pod's boot refused and exited: "
                    f"{refused_why or 'boot refused (reason not recorded)'}\n"
                    f"  The same note is shown by `kirocrew pod ls`."
                    f"{left_running}"
                )
            if code == rt.HEALTH_FOREIGN:
                # Reported ahead of the crash verdict: the port being taken is
                # WHY this gateway could not boot, and it is fixed by choosing a
                # port rather than by debugging the worktree. Without this the
                # operator reads a journal that only says "address already in
                # use" — or, before the identity check existed, was told the pod
                # was up and drove somebody else's instance.
                _audit(
                    "pod.up",
                    "failure",
                    f"name={name} port={port}",
                    error="derived port held by another process",
                )
                _die(
                    f"{name}: :{port} is already held by another process (another pod, "
                    f"or the live gateway), so this pod's gateway could not bind it — "
                    f"the responder on that port is not this pod.\n"
                    f"  Which pods hold which ports: kirocrew pod ls\n"
                    f"  Give this pod its own port:  add PORT=<free port> to "
                    f"{cfg.env_file(name)}, then `kirocrew pod up {name}` again."
                    f"{left_running}"
                )
            if code == -1:
                _die(
                    f"{name}: the worktree's gateway failed to start (see journal above). "
                    f"This is the worktree build, not pod — fix it, then `kirocrew pod up {name}` again."
                    f"{left_running}"
                )
            if code == HEALTH_NO_CREDENTIAL:
                # Reported ahead of the slow-boot verdict below, which this would
                # otherwise be mistaken for: the gateway was serving when the budget
                # expired, so "still starting" is false. Two causes reach here and
                # the message names both, because the pod's own journal is what
                # separates them: a failed credential write, or one that simply
                # landed after the budget.
                _audit(
                    "pod.up",
                    "failure",
                    f"name={name} port={port}",
                    error="serving but no internal-API credential published",
                )
                _die(
                    f"{name}: the gateway was still serving on :{port} when the "
                    f"{wait_secs}s readiness budget expired, but had published no "
                    f"internal-API credential, so this pod cannot be driven. Its "
                    f"journal is above: a write error there is the cause. If it "
                    f"shows none, the gateway published late rather than failing. "
                    f"{_wait_escalation_hint(name, wait_secs)} "
                    f"This is the worktree's gateway, not pod.{left_running}"
                )
            if still_starting:
                # Slow boot, not a dead gateway: the process is alive and readiness
                # did not complete inside the budget. Deliberately does NOT claim the
                # port is silent, because this branch covers two states and only one
                # of them is: it is also reached by HEALTH_SERVING_TOO_BRIEFLY, where
                # the gateway was serving on the final poll but for less than the span
                # the credential verdict requires. Asserting "/api/health not yet
                # answering" is false for that one, and false in the direction that
                # sends the operator to look for a dead process. A bigger budget is
                # the remedy for both.
                _audit(
                    "pod.up",
                    "failure",
                    f"name={name} port={port}",
                    error="health wait exhausted while gateway alive",
                )
                _die(
                    f"{name}: gateway still starting after {wait_secs}s on :{port} "
                    f"(process alive; readiness did not complete -- it had not answered "
                    f"/api/health with a published credential for long enough to judge). "
                    f"{_wait_escalation_hint(name, wait_secs)}{left_running}"
                )
            _die(
                f"{name}: gateway never became healthy on :{port} within timeout "
                f"(see journal above; check the worktree's gateway start path)."
                f"{left_running}"
            )

        if scenario and not home_was_populated:
            _verify_seed_landed(cfg, name, scenario, home_was_populated=False)

    # The pod is already booted and healthy by here, so the credential is the
    # LAST step, not the point of the command. That asymmetry decides how the two
    # refusals are handled:
    #
    # * FOREIGN is positive knowledge that the port is somebody else's, so there
    #   is nothing truthful left to print — die.
    # * UNPROVEN is not knowledge. On a POSIX host with no lsof there is no way to
    #   prove ownership at all, and dying here would boot the pod and then fail
    #   the command that booted it, turning a hardened credential path into a
    #   `pod up` that never succeeds on that host class. So report what IS known
    #   (the pod, its port, its base_url), withhold only the credential, and say
    #   how to get it. The secret still never goes on the wire — the guard lives
    #   in `mint_token`, which raised before dialling anything.
    token = ""
    unproven = ""
    if getattr(args, "no_token", False):
        # The caller (the gateway's agent pod surface) will mint in-process. A
        # sandboxed `pod up` child runs in its own user namespace, which the pod
        # refuses to certify as the local owner (member_owner_token_refused), so
        # minting here would fail the whole boot for a caller that never wanted
        # this token. Skip the mint entirely: an empty `token` is the handle's
        # documented "no credential" signal and the gateway supplies its own.
        _audit("pod.token", "skipped", f"name={name} port={port} reason=no-token")
    else:
        try:
            token = rt.mint_token(cfg, name, args.ttl)
        except rt.PodOwnershipUnproven as exc:
            unproven = str(exc)
            _audit(
                "pod.token",
                "denied",
                f"name={name} port={port}",
                error="ownership unprovable; credential withheld",
            )
        except rt.PodError as exc:
            _audit("pod.token", "failure", f"name={name} port={port}", error="mint failed")
            _die(str(exc))
    if token:
        _audit("pod.token", "allowed", f"name={name} port={port} ttl={args.ttl}")
    base = f"http://127.0.0.1:{port}"
    if unproven:
        # The reason goes to stderr on BOTH paths rather than into the payload. The
        # empty ``token`` is already the machine-readable signal -- it is what
        # pod-e2e tests, and it is unambiguous because every other mint failure
        # exits instead of returning -- so a payload field would add schema surface
        # that is committed forever for no consumer. stderr reaches a subprocess
        # caller and a human equally.
        print(f"pod: {unproven}", file=sys.stderr)
    if args.json:
        print(
            json.dumps(
                {
                    "name": name,
                    "status": "up",
                    "port": port,
                    "base_url": base,
                    "token": token,
                    "ttl": args.ttl,
                    # The pod's own clone: a pod name is only a worktree basename.
                    "checkout": str(checkout),
                    **_limits_of(cfg, name).as_json(),
                }
            )
        )
    else:
        print(f"pod '{name}' is up (full stack: API + frontend on one port)")
        print(f"  base_url : {base}")
        print(f"  limits   : {_limits_of(cfg, name).label()}")
        if token:
            print(f"  token    : {token}")
            print(f"  open     : {base}/?token={token}")
        elif getattr(args, "no_token", False):
            print("  token    : (skipped by request: --no-token)")
        else:
            print("  token    : (withheld — ownership of the port could not be proven)")
        print(f"  stop     : kirocrew pod down {name}")


def _health_label(code: int) -> str:
    """Human rendering of a :func:`rt.health` verdict.

    The JSON stays numeric (three callers parse ``pod ls --json``), but a bare
    ``-2`` on a terminal tells the operator nothing, and "another instance owns
    this port" is precisely the thing they need to read.
    """
    if code == rt.HEALTH_FOREIGN:
        return "foreign (port held by another instance)"
    return str(code)


def _ls(cfg: PodConfig, args: argparse.Namespace) -> None:
    live = rt.active_names(cfg)
    names = sorted(live)
    # Teardown belongs to `pod down` on BOTH platforms, so a pod that went away
    # without one leaves its isolated HOME. Surface those here, as the docs promise
    # `ls`/`down` make them visible. The bare `--json` array keeps its shape (three
    # callers parse it), so orphans reach JSON only in the `--orphans` document.
    if args.json:
        # `usage` costs a service-manager query, so only `--usage` pays for it.
        usage = read_json.usage(cfg, names) if getattr(args, "usage", False) else None
        # An unpinned port shells `cksum`, so deriving it twice per row would
        # double the subprocess count for the same answer.
        rows: list[dict[str, object]] = []
        for n in names:
            p = rt.derive_port(cfg, n)
            row: dict[str, object] = {
                "name": n,
                "port": p,
                "health": rt.health(cfg, n, p),
                **_limits_of(cfg, n).as_json(),
                **read_json.identity(cfg, n),
                "provisioned": read_json.provisioned(cfg, n),
            }
            if usage is not None:
                row["usage"] = usage.get(n)
            rows.append(row)
        if getattr(args, "orphans", False):
            print(json.dumps({"pods": rows, "orphans": read_json.orphans(cfg, live)}))
        else:
            print(json.dumps(rows))
        return
    # Any fail-closed probe underneath surfaces as PodError, which the dispatch
    # layer renders as the documented one-line `pod: <msg>` refusal.
    orphans = rt.orphan_homes(cfg)
    if names:
        print(f"{'POD':<28} {'PORT':<7} {'MEMORY':<7} {'CPU':<6} HEALTH")
        for n in names:
            p = rt.derive_port(cfg, n)
            lim = _limits_of(cfg, n)
            print(
                f"{n:<28} {p:<7} {lim.memory:<7} {lim.cpu:<6} "
                f"{_health_label(rt.health(cfg, n, p))}"
            )
    else:
        print("no pods running")
    _print_refusals(cfg)
    held = _held_by_systemd(cfg, orphans)
    _print_orphans(cfg, [n for n in orphans if n not in held])
    running = {n: s for n, s in held.items() if s != "unknown"}
    if running:
        print(
            f"\n{len(running)} pod HOME(s) whose unit systemd still holds, so not orphaned "
            "(`activating`: starting, or restarting after a crash):"
        )
        for n, state in running.items():
            print(f"  {n:<26} {state:<12} logs: kirocrew pod logs {n}")
    unread = [n for n in held if n not in running]
    if unread:
        print(
            f"\n{len(unread)} pod HOME(s) whose unit state could not be read, so not "
            "offered for reclaim (it may be restarting):"
        )
        for n in unread:
            print(f"  {n:<26} logs: kirocrew pod logs {n}")


def _held_by_systemd(cfg: PodConfig, orphans: list[str]) -> dict[str, str]:
    """The orphan HOMEs whose systemd unit is not shown gone, by ActiveState.

    The orphan scan reads ``--state=active``, so a unit in its ``Restart=on-failure``
    backoff (``activating``) is missed: the case ``_prune_one_decide`` re-checks at
    delete time. Only an ``inactive`` or ``failed`` unit is gone. A query that cannot
    start or be answered, or a ``show`` with no ``ActiveState``, maps to ``unknown``:
    no proof the unit is gone, so the HOME gets no reclaim line. A directory whose
    name is not a pod name has no unit, so it is not asked and stays an orphan. Text
    form only, one ``systemctl show`` per orphan; the ``--json`` documents are not
    judged here.
    """
    if rt.IS_MACOS or rt.IS_WINDOWS:
        return {}
    held: dict[str, str] = {}
    for n in orphans:
        try:
            rt.validate_name(n)
        except rt.PodError:
            continue
        try:
            state, _restarts = rt.unit_state(cfg, n)
        except (rt.PodError, OSError):
            state = "unknown"
        if state not in ("inactive", "failed"):
            held[n] = state
    return held


def _print_refusals(cfg: PodConfig) -> None:
    """Report pods whose LAST boot refused terminally.

    ``PodConfig.refusal_file``'s whole justification is that a terminal refusal is
    visible in different amounts on the two service managers -- systemd leaves the
    unit ``failed``, while launchd sees the exit-0 that stops its restart loop and
    reads it as an ordinary clean exit -- and that ``pod ls`` should report the same
    fact either way. It did not: a refused pod is not running, so it fell out of the
    listing entirely and ``ls`` printed "no pods running". The note existed with no
    reader, and a pod that silently vanishes from ``ls`` is exactly how a boot
    failure hides.

    Rendered as its own section rather than a row in the main table, mirroring
    :func:`_print_orphans`: a refused pod has no port and no health, so a table row
    would have to invent both.
    """
    try:
        names = sorted(p.name[: -len(".refused")] for p in cfg.pods_dir.glob("*.refused"))
    except OSError:
        return
    refused = [(n, rt.refusal_reason(cfg, n)) for n in names]
    refused = [(n, why) for n, why in refused if why]
    if not refused:
        return
    print(
        f"\n{len(refused)} pod(s) REFUSED to boot — the last attempt stopped on a "
        "safety check and did not start a gateway:"
    )
    for name, why in refused:
        print(f"  {name:<26} {why}")
        print(f"  {'':<26} clear: kirocrew pod down {name}")


def _print_orphans(cfg: PodConfig, orphans: list[str]) -> None:
    """Human-readable report of pod HOMEs with no live pod behind them."""
    if not orphans:
        return
    now = time.time()
    print(
        f"\n{len(orphans)} orphaned pod HOME(s) — left by a pod that went away "
        "without an explicit `down` (a crash, a raw service stop, a reboot):"
    )
    for n in orphans:
        # Best-effort "last alive" hint. A HOME that vanished or cannot be
        # statted between the enumeration and this loop still gets its row —
        # age is a hint, never a gate, on the read path.
        try:
            age = _relative_age(now - read_json.last_alive(cfg, n))
        except OSError:
            age = "age unknown"
        print(f"  {n:<26} {age:<12} reclaim: kirocrew pod down {n}")
    print("  bulk reclaim: kirocrew pod prune [--all] [--dry-run] (default keeps the last 3d)")


def _relative_age(seconds: float) -> str:
    """Coarse relative age ("3d ago"): largest whole unit, floored, never negative.

    A clock skew or a just-touched directory can put the mtime in the future;
    clamping to 0 keeps the report readable instead of printing a negative age.
    """
    s = max(0, int(seconds))
    if s >= 86400:
        return f"{s // 86400}d ago"
    if s >= 3600:
        return f"{s // 3600}h ago"
    if s >= 60:
        return f"{s // 60}m ago"
    return f"{s}s ago"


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
        _audit(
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
            with _stdout_to_stderr():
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
    _audit(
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
    _audit("pod.prune", outcome, f"name={name}", error=err)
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


def _limits_of(cfg: PodConfig, name: str) -> pod_limits.PodLimits:
    """The ceilings pod *name*'s env file records, defaults filling any gap."""
    return pod_limits.describe(rt.read_env_file(cfg, name))


def _restart(cfg: PodConfig, args: argparse.Namespace) -> None:
    """Restart a pod in place: stop it, keep its home, start it from its env file.

    ``--memory`` / ``--cpu`` are recorded first, so the restart is how a new
    ceiling reaches a running pod. Needs a pod that has been ``up`` before (its
    env file pins the checkout); ``down`` deletes that file, so a pod that was
    torn down is brought back with ``up`` instead. No token is minted: the home,
    and with it the pod's secret and any open dashboard session, is kept, and
    ``pod token`` mints a fresh link when one is wanted.
    """
    name = rt.validate_name(args.name)
    _require_up_user_bus(name, "restart")
    limit_updates = _limit_updates(name, args)
    with rt.pod_name_mutex(cfg, name):
        env_data = rt.read_env_file(cfg, name)
        if not env_data.get("CHECKOUT"):
            _audit("pod.restart", "denied", f"name={name}", error="no pinned checkout")
            _die(
                f"pod {name!r} has no env file pinning its checkout, so there is "
                f"nothing to restart. Start it with `kirocrew pod up {name}`."
            )
        if limit_updates:
            rt.write_env_file(cfg, name, limit_updates)
        port = rt.derive_port(cfg, name)
        if port == cfg.live_port:
            _audit("pod.restart", "denied", f"name={name}", error="port is the live plane")
            _die(f"refusing: pod port is the live plane :{cfg.live_port}")
        superseded = rt.published_credential(cfg, name, port)
        refusal_mark = _refusal_stamp(cfg, name)
        cp = rt.restart_pod(cfg, name)
        if cp.returncode != 0:
            _audit("pod.restart", "failure", f"name={name} port={port}", error="restart failed")
            _die(f"restarting pod {name} failed: {(cp.stderr or cp.stdout or '').strip()}")
        limits = _limits_of(cfg, name)
        _audit("pod.restart", "allowed", f"name={name} port={port} {limits.label()}")
        wait_secs = _health_wait_secs(args)
        code = _wait_healthy(
            cfg,
            name,
            port,
            tries=wait_secs,
            superseded=superseded,
            refusal_mark=refusal_mark,
            owner_proof=True,
        )
        if code not in (200, 401, 403):
            # This command started the unit, which is `Restart=on-failure` with a
            # 5s gap the rate limiter never retires, so it is stopped here, inside
            # the same mutex hold, with `halt_pod`: the home is kept, as `_up`
            # keeps a home that held state before its own failed start.
            reason = rt.refusal_reason(cfg, name) if code == HEALTH_BOOT_REFUSED else None
            halt = rt.halt_pod(cfg, name)
            stopped = (
                "The gateway was stopped and its home was kept."
                if halt.returncode == 0
                else (
                    f"Stopping it FAILED (rc={halt.returncode}), so the gateway may "
                    f"still be running: {(halt.stderr or halt.stdout or '').strip() or 'no diagnostic'}. "
                    f"Its home was kept."
                )
            )
            _audit(
                "pod.restart",
                "failure",
                f"name={name} port={port}",
                error="health wait failed after restart",
            )
            _die(
                f"{name}: restarted, but the gateway did not become healthy on :{port} "
                f"within {wait_secs}s (health={_health_label(code)}). "
                f"{reason + ' ' if reason else ''}"
                f"{stopped} Read `kirocrew pod logs {name}`."
            )
    base = f"http://127.0.0.1:{port}"
    if args.json:
        print(
            json.dumps(
                {
                    "name": name,
                    "status": "up",
                    "port": port,
                    "base_url": base,
                    "home_kept": True,
                    # The directory the restart booted, as boot expands the pin.
                    "checkout": str(Path(env_data["CHECKOUT"]).expanduser()),
                    **limits.as_json(),
                }
            )
        )
    else:
        print(f"pod '{name}' restarted with its home kept")
        print(f"  base_url : {base}")
        print(f"  limits   : {limits.label()}")
        print(f"  token    : kirocrew pod token {name}")


def _status(cfg: PodConfig, args: argparse.Namespace) -> None:
    name = rt.validate_name(args.name)
    # A bare `systemctl is-active` answers "down" on a host with no user
    # manager, so gate first and let the dispatch layer print the refusal. The
    # JSON form gates on every platform and prints a proven absence as
    # `backend_present: false`; any other refusal stays one. Liveness is still
    # read, because a backend that cannot start a pod may still run one.
    backend_present = True
    if args.json:
        backend_present = read_json.backend_present()
    elif rt.IS_LINUX:
        rt.require_backend()
    port = rt.derive_port(cfg, name)
    up = read_json.running(cfg, name) if args.json else rt.is_active(cfg, name)
    code = rt.health(cfg, name, port) if up else 0
    limits = _limits_of(cfg, name)
    if args.json:
        pinned = read_json.pin(cfg, name)
        if pinned["pin"] == read_json.PIN_UNREADABLE:
            _audit("pod.status", "denied", f"name={name}", error="checkout pin unreadable")
        print(
            json.dumps(
                {
                    "name": name,
                    "status": "up" if up else "down",
                    "port": port,
                    "health": code,
                    **limits.as_json(),
                    **read_json.identity(cfg, name),
                    **pinned,
                    "build": read_json.build(cfg, name, pinned),
                    "backend_present": backend_present,
                }
            )
        )
    else:
        print(
            f"{name}: {'up' if up else 'down'}  port={port}  health={_health_label(code)}  "
            f"{limits.label()}"
        )


def _token(cfg: PodConfig, args: argparse.Namespace) -> None:
    name = rt.validate_name(args.name)
    try:
        tok = rt.mint_token(cfg, name, args.ttl)
    except rt.PodError as exc:
        _audit("pod.token", "failure", f"name={name}", error="mint failed")
        _die(str(exc))
    _audit("pod.token", "allowed", f"name={name} ttl={args.ttl}")
    print(tok)


def _url(cfg: PodConfig, args: argparse.Namespace) -> None:
    name = rt.validate_name(args.name)
    document = read_json.url(name, rt.derive_port(cfg, name))
    print(json.dumps(document) if getattr(args, "json", False) else document["base_url"])


def _exec(cfg: PodConfig, args: argparse.Namespace) -> None:
    name = rt.validate_name(args.name)
    argv = list(args.argv or [])
    if not argv:
        _die("nothing to run — usage: kirocrew pod exec <name> -- <args…>")
    # Validate BEFORE auditing: emitting "allowed" and then having the runtime
    # refuse the verb would record the opposite of the decision actually taken,
    # which is worse than no audit trail at all — SEL would attest that a denied
    # `service uninstall` was permitted.
    try:
        rt.require_pod_safe_verb(argv, name)
    except rt.PodError as exc:
        _audit("pod.exec", "denied", f"name={name} argv={argv[0]}", error=str(exc))
        _die(str(exc))
    _audit("pod.exec", "allowed", f"name={name} argv={argv[0]}")
    # execve replaces this process; on success nothing below runs.
    sys.exit(rt.exec_in_pod(cfg, name, argv))


def _api_body(raw: str) -> object:
    """Decode a pod response body without ever raising.

    The fixed-key envelope is this command's output contract, so a body that
    cannot be parsed degrades to its (already scrubbed) text instead of
    replacing the envelope with a traceback. Deciding that per exception TYPE is
    what keeps failing: `json.loads` recurses once per nesting level, so a deep
    response raises RecursionError — a RuntimeError, not the ValueError a
    malformed body raises. Any decode failure is a body problem, never a reason
    to abandon the envelope.
    """
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return raw


def _api_envelope(name: str, method: str, path: str, status: int, ok: bool, body: object) -> str:
    """Render the envelope, degrading a body that cannot be serialized.

    Serialization is the command's last exit, so it must not raise either:
    encoding recurses per nesting level too, and a body deep enough to decode
    but not re-encode would otherwise take the envelope down after the request
    had already succeeded. The fallback document has a fixed shape and depth,
    so it cannot fail in turn.
    """
    document: dict[str, object] = {
        "name": name,
        "method": method,
        "path": path,
        "status": status,
        "ok": ok,
        "body": body,
    }
    try:
        return json.dumps(document, indent=2)
    except Exception:
        document["body"] = "<body omitted: not serializable>"
        return json.dumps(document, indent=2)


def _api(cfg: PodConfig, args: argparse.Namespace) -> None:
    """Make one authenticated pod request and print a stable JSON document.

    Every exit from this function is the envelope. The request, the decode and
    the render all sit inside one guarded region whose handlers cover any
    Exception, so a failure mode nobody enumerated degrades the body rather than
    escaping as a traceback on stdout — which an agent parsing this output reads
    as a protocol violation, not as an error it can act on.
    """
    name = str(args.name)
    method = str(args.method).upper()
    normalized = "/api/<invalid>"
    status = 0
    body: object = ""
    ok = False
    error = ""
    try:
        name = rt.validate_name(name)
        normalized = rt.api_path(args.path)
        status, raw = rt.pod_api(
            cfg,
            name,
            method,
            normalized,
            data=getattr(args, "data", "") or "",
            allow_write=bool(getattr(args, "allow_write", False)),
        )
        body = _api_body(raw)
        ok = 200 <= status < 300
        error = "" if ok else f"status={status}"
    except rt.PodError as exc:
        body = str(exc)
        error = type(exc).__name__
    except Exception as exc:
        body = f"pod api failed ({type(exc).__name__})"
        error = type(exc).__name__
    resources = f"name={name} method={method} path={normalized} status={status}"
    if method not in rt.API_READ_METHODS:
        resources += " write=1"
    _audit("pod.api", "allowed" if ok else "failure", resources, error=error)
    print(_api_envelope(name, method, normalized, status, ok, body))
    if not ok:
        sys.exit(1)


def _logs(cfg: PodConfig, args: argparse.Namespace) -> None:
    name = rt.validate_name(args.name)
    # Gate before exec'ing the log mechanism — on an unsupported host this would
    # otherwise raise a bare FileNotFoundError instead of the documented refusal.
    rt.require_backend()
    if getattr(args, "json", False):
        print(json.dumps(read_json.logs(cfg, name, args.lines)))
        return
    if rt.IS_MACOS or rt.IS_WINDOWS:
        # Neither launchd nor Task Scheduler has a journal; the plist / the .cmd
        # wrapper route stdout/stderr to files and recent_journal tails them.
        print(rt.recent_journal(cfg, name, args.lines))
        return
    try:
        cp = subprocess.run(
            [
                "journalctl",
                "--user",
                "-u",
                rt.pod_unit(cfg, name),
                "-n",
                str(args.lines),
                "--no-pager",
            ],
            env=rt._systemctl_env(),
        )
    except OSError as exc:
        _die(
            f"could not run journalctl to read the journal of pod {name!r} ({exc.strerror or exc})"
        )
    if cp.returncode == -13:
        # Killed by SIGPIPE (a literal: Windows has no signal.SIGPIPE): the reader closed
        # the pipe (`pod logs x | head`) after the tail it wanted arrived.
        return
    if cp.returncode < 0:
        _die(
            f"journalctl was killed by signal {-cp.returncode} reading the journal of pod {name!r}"
        )
    if cp.returncode != 0:
        # journalctl printed its own reason on stderr; the exit says it failed.
        _die(f"journalctl exited {cp.returncode} reading the journal of pod {name!r}")


def _install(cfg: PodConfig, args: argparse.Namespace) -> None:
    # Writing the service definition (which defines how pods boot + what they
    # exec) is a security-relevant system modification → audit it. The gate is
    # inside install_backend, before anything is written.
    try:
        msg, reload_cp = rt.install_backend(cfg)
    except rt.PodError as exc:
        # Re-raise: the CLI dispatch layer turns PodError into the documented
        # one-line refusal, and swallowing it would hand an unsupported host a
        # SystemExit instead. The gate runs before anything is written.
        _audit("pod.install", "failure", "", error=str(exc)[:120])
        raise
    if reload_cp is not None and reload_cp.returncode != 0:
        # The unit isn't loadable without a successful reload — fail fast rather
        # than telling the user it's "ready" (consistent with _up / _down).
        _audit("pod.install", "failure", msg.splitlines()[0][:120], error="daemon-reload failed")
        _die(f"systemctl --user daemon-reload failed: {(reload_cp.stderr or '').strip()}")
    _audit("pod.install", "allowed", msg.splitlines()[0][:120])
    print(msg)
    print("ready. Next: kirocrew pod up <worktree>")


def _provision(cfg: PodConfig, args: argparse.Namespace) -> None:
    """Build a worktree's venv + dist so it can be podded (the full on-ramp)."""
    name = rt.validate_new_name(args.name)
    checkout = _resolve_or_die(cfg, name)
    build = not getattr(args, "venv_only", False)
    with _provision_lock(cfg, name):
        if not prov.provision(checkout, build=build):
            _die(f"provisioning {name!r} failed (see output above)")
    # Pin so a subsequent `up` (and the systemd boot) resolves the same checkout.
    # Under the per-name mutex: unlocked, a concurrent `down` finishing its
    # teardown could unlink this fresh pin.
    with rt.pod_name_mutex(cfg, name):
        rt.pin_checkout(cfg, name, checkout)


def _run_internal(cfg: PodConfig, args: argparse.Namespace) -> None:
    """Hidden: ExecStart body. Boots the pod's gateway (does not return on success)."""
    # Audit BEFORE boot — boot() exec()s the gateway and never returns on success.
    _audit("pod.boot", "allowed", f"name={args.name}")
    rc = rt.boot(cfg, args.name)
    # Audit the HONEST code, before any service-manager translation below.
    _audit("pod.boot", "failure", f"name={args.name}", error=f"exit={rc}")
    # launchd has no RestartPreventExitStatus: its only restart discriminator is
    # the success/failure axis, and this backend's KeepAlive restarts on NON-ZERO.
    # A terminal refusal must therefore exit 0 or launchd re-runs it every 5s.
    # ``rt.terminal_exit_code`` is the record-CONDITIONAL gate -- it translates only
    # when the refusal note actually landed, so a refusal that could not be recorded
    # keeps its honest non-zero instead of looking like a clean exit. Do NOT call
    # ``launchd.launchd_exit_code`` directly here; it states the platform semantics
    # but knows nothing about whether the record exists. Windows needs no
    # translation at all: Task Scheduler never restarts a non-zero exit, so the
    # honest code is already the terminal one. The branch below says so, and
    # `test_the_runtime_wrapper_does_not_translate_on_windows` pins it there --
    # which is where a change that adds a restart policy would have to look.
    exit_code = rt.terminal_exit_code(cfg, args.name, rc)
    if exit_code != rc:
        print(
            f"kirocrew-pod: exiting 0 instead of {rc} so launchd does not restart "
            f"into the same refusal every 5s; recorded at {cfg.refusal_file(args.name)}"
        )
    sys.exit(exit_code)


def _cleanup_internal(cfg: PodConfig, args: argparse.Namespace) -> None:
    """Hidden: reclaim ONE pod's isolated HOME by name.

    Not wired to a service-manager hook (see :mod:`kiro_crew.pod.unit` for why
    teardown belongs to the ``down`` path) — this is the single-name safe-delete
    entry point for a manual reclaim, and it re-validates the name, refusing
    ``..``/absolute/empty, so a caller that never went through the CLI's
    ``validate_name`` still cannot ``rm`` outside the pod root. Prefer
    ``kirocrew pod down <name>``, which stops the service first.
    """
    try:
        name = rt.validate_name(args.name)
    except rt.PodError:
        rc = rt.cleanup_home(cfg, args.name)
        _audit("pod.cleanup", "failure", f"name={args.name}", error=f"rc={rc}")
        sys.exit(rc)
    with rt.pod_name_mutex(cfg, name):
        unresolved = cfg.pod_root / name
        if not rt.is_link_or_junction(unresolved) and unresolved.exists():
            blocker = home_liveness.reclaim_blocker(unresolved, home_liveness.proc_links())
            if blocker is not None:
                home = rt.resolved_pod_home(cfg, name)
                print(
                    f"refusing pod cleanup: {blocker}, so its isolated HOME at "
                    f"{home} was NOT deleted",
                    file=sys.stderr,
                )
                _audit("pod.cleanup", "denied", f"name={name}", error=blocker[:120])
                sys.exit(1)
        rc = rt.cleanup_home(cfg, name)
    outcome = "allowed" if rc == 0 else "failure"
    _audit("pod.cleanup", outcome, f"name={name}", error="" if rc == 0 else f"rc={rc}")
    sys.exit(rc)


def _scenario_table_description(description: str, width: int) -> str:
    """Shorten *description* to *width* for one table row, never cutting mid-word.

    Sentence detection lives in ``truncate_summary`` alone. It prefers the last
    complete sentence that fits, which on a description whose second sentence
    does not fit IS the first sentence — so a separate first-sentence pass here
    would be a second spelling of the same rule that discards a second sentence
    the row had room for.
    """
    return truncate_summary(" ".join(description.split()), width)


def _scenarios(cfg: PodConfig, args: argparse.Namespace) -> None:
    """List the named fixtures accepted by ``pod up --seed``."""
    from kiro_crew import seed as seed_mod

    rows = [
        {"name": name, "description": seed_mod.fixture_summary(name)}
        for name in sorted(seed_mod.available_fixtures())
    ]
    if getattr(args, "json", False):
        print(json.dumps(rows))
        return
    if not rows:
        print("no seed scenarios found (the packaged fixtures tree is missing)")
        return

    width = max(len("SCENARIO"), *(len(str(row["name"])) for row in rows))
    description_width = _SCENARIOS_TABLE_WIDTH - width - 2
    print(f"{'SCENARIO':<{width}}  DESCRIPTION")
    for row in rows:
        name = str(row["name"])
        description = str(row["description"] or "(no description)")
        description = _scenario_table_description(description, description_width)
        print(f"{name:<{width}}  {description}")
    print(f"\nseed one with: kirocrew pod up <worktree> --seed {rows[0]['name']}")


_VERBS: dict[str, PodHandler] = {
    "up": _up,
    "down": _down,
    "restart": _restart,
    "ls": _ls,
    "prune": _prune,
    "status": _status,
    "token": _token,
    "url": _url,
    "scenarios": _scenarios,
    "api": _api,
    "logs": _logs,
    "install": _install,
    "provision": _provision,
    "_run": _run_internal,
    "_cleanup": _cleanup_internal,
    "exec": _exec,
}


def dispatch(args: argparse.Namespace) -> None:
    action = getattr(args, "pod_action", None)
    if not action:
        print(
            "Usage: kirocrew pod "
            "{up|down|restart|ls|prune|status|token|url|scenarios|api|logs|exec|install|provision} …"
        )
        sys.exit(2)
    cfg = PodConfig.load()
    handler = _VERBS.get(action)
    if handler is None:
        _die(f"unknown pod verb {action!r}")
    try:
        handler(cfg, args)
    except rt.PodError as exc:
        _die(str(exc))
