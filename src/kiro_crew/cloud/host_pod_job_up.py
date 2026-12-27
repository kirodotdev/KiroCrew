"""The host job's pod driver and its ``pod up`` of a checkout: which driver this host can
use (the installed ``kirocrew`` or the sent checkout's own install), its one fallback,
and on an attached host the pods' key wait and sign-in first.

Shipped beside ``cloud/host_pod_job.py`` and imported by it on the host, like
``host_pod_job_probe``: stdlib only, Python 3.7 or later. Each function takes the job
module as its first argument and reads every helper from it at call time.
"""

from __future__ import annotations

import contextlib
import os
import re
from typing import Any

#: The module of a checkout whose boot applies ``pod up --sign-in``: a sent commit without
#: it boots a pod with the machine user's own sign-in, so an attached host refuses it.
SIGN_IN_MODULE = ("src", "kiro_crew", "pod", "sign_in.py")
#: The ``kirocrew`` a launchd plist boots (``pod.unit._kirocrew_argv``).
POD_BIN_ENV = "KIROCREW_POD_BIN"


def able(j: Any, launcher: str, runner: str) -> str:
    """``""`` when *launcher* has every option, verb and the *runner* the job needs, else what
    it lacks. Probed by asking it, never by its version."""
    up = j.run([launcher, "pod", "up", "--help"], timeout=60, pod=True)
    text = (up.stdout or "") + (up.stderr or "")
    confined = os.environ.get(j.job_env.CONFINE_ENV) == "1"
    wanted = j.UP_OPTIONS + (j.CONFINED_UP_OPTIONS if confined else ())
    lacking = [o for o in wanted if o not in text]
    if lacking and up.returncode != 0:
        # A CLI that fails before it prints its help is broken, not old. Its output stays
        # off the reason, which reaches the script's output.
        raise j.JobError("cli_failed", "its pod up --help exited %d" % up.returncode)
    if lacking:
        return "no %s on pod up" % ", ".join(lacking)
    verbs = j.run([launcher, "pod", "--help"], timeout=60, pod=True)
    listing = (verbs.stdout or "") + (verbs.stderr or "")
    lacking = [v for v in j.POD_VERBS if not re.search(r"\b%s\b" % v, listing)]
    if lacking:
        return "no pod %s" % ", ".join(lacking)
    # Every verb that acts by name runs guarded (``guarded``); the option came to
    # restart, logs, api, token and url in one build, so one of them stands for all.
    token = j.run([launcher, "pod", "token", "--help"], timeout=60, pod=True)
    if "--expect-checkout" not in (token.stdout or "") + (token.stderr or ""):
        return "no --expect-checkout on pod token"
    python = j.launcher_python(launcher)
    if not python:
        return "no Python of its own to look into"
    found = j.run([python, "-c", j._MODULE_PROBE, j.RUNNER_MODULES[runner]], timeout=60)
    if found.returncode != 0:
        return "no %s runner" % runner
    return ""


def choose_driver(j: Any) -> dict:
    """Which pod driver this host uses, and why: ``{"driver", "reason", "bin"}``.

    ``installed`` when the host's own ``kirocrew`` is able (:func:`able`); otherwise
    ``bootstrap``, the sent checkout's own install, when a new enough Python is here;
    otherwise ``none``. A host booted with systemd whose job chose to run detached (no
    lingering, and no ``BACKEND_ENV`` asking for it) reads ``none``: the pod CLI there runs
    a pod as a user unit, which stops with the last session. On macOS a pod runs in the
    user's ``gui/<uid>`` launchd domain, which exists only while that user is logged in to
    the desktop, so a host where ``launchctl print gui/<uid>`` fails reads ``none`` with a
    sentence naming that user (:func:`gui_domain_missing`).
    """
    runner = j.pod_runner()
    if runner == "launchd":
        missing = gui_domain_missing(j)
        if missing:
            return {"driver": "none", "reason": missing, "bin": "", "desktop_session": False}
    forced = os.environ.get(j.BACKEND_ENV, "").strip().lower() == "detached"
    if runner == "detached" and os.path.isdir(j.SYSTEMD_MARK) and not forced:
        return {
            "driver": "none",
            "reason": "this host is booted with systemd, where a pod runs as a user unit, "
            "and lingering is off",
            "bin": "",
        }
    launcher = j.installed_kirocrew()
    if launcher:
        try:
            lack = j.able(launcher, runner)
            why = "the installed Kiro Crew has %s" % lack
        except j.JobError as exc:  # a launcher that cannot start, its interpreter gone
            lack = why = "the installed Kiro Crew cannot run: %s" % exc.detail
        if not lack:
            return {
                "driver": "installed",
                "reason": "the installed Kiro Crew has the pod verbs and the %s runner" % runner,
                "bin": launcher,
            }
    else:
        why = "no Kiro Crew is installed for this user"
    if runner not in j.CHECKOUT_RUNNERS:
        return {
            "driver": "none",
            "reason": why + ", and no sent checkout has the %s runner" % runner,
            "bin": "",
        }
    if j.bootstrap_python():
        return {"driver": "bootstrap", "reason": why + "; the sent checkout is used", "bin": ""}
    return {
        "driver": "none",
        "reason": why
        + ", and there is no Python %d.%d or newer to use the sent checkout" % j.BOOTSTRAP_PYTHON,
        "bin": "",
    }


def gui_domain_missing(j: Any) -> str:
    """``""`` when this user's ``gui/<uid>`` launchd domain is there, else why a pod
    cannot run: the user who must be logged in to the desktop."""
    uid = os.getuid()
    try:
        done = j.run(["launchctl", "print", "gui/%d" % uid], timeout=30)
        there = done.returncode == 0
    except j.JobError:  # no launchctl, or one that hangs
        there = False
    if there:
        return ""
    try:
        import pwd  # POSIX only, as is a Mac

        user = pwd.getpwuid(uid).pw_name
    except (ImportError, KeyError):
        user = "uid %d" % uid
    return (
        "this Mac has no launchd session for %s (gui/%d), where a pod runs: %s must be "
        "logged in to the desktop" % (user, uid, user)
    )


def bootstrap(j: Any, tree: str, deadline: float) -> str:
    """Install the sent checkout into its own ``.venv`` and return its ``kirocrew``.

    The install is editable, so a rebuild's code is the new commit's; it is installed
    again whenever the commit's ``pyproject.toml`` or ``setup.cfg`` differs from the ones
    the venv has. The mark is removed before the venv changes and written again only after
    the install succeeds.
    """
    runner = j.pod_runner()
    module = j.RUNNER_MODULES[runner].replace(".", "/") + ".py"
    if not os.path.isfile(os.path.join(tree, "src", module)):
        raise j.JobError(
            "driver_unsupported", "the commit sent has no %s runner, which this host needs" % runner
        )
    venv = os.path.join(tree, ".venv")
    bin_ = os.path.join(venv, "bin", "kirocrew")
    mark = os.path.join(venv, j.INSTALLED_MARK)
    project = j._project_hash(tree)
    if project and j._read_mark(mark) == project and os.access(bin_, os.X_OK):
        return bin_
    try:
        os.remove(mark)
    except FileNotFoundError:
        pass
    venv_python = os.path.join(venv, "bin", "python")
    if not os.access(venv_python, os.X_OK):
        python = j.bootstrap_python()
        if not python:
            raise j.JobError(
                "driver_unsupported", "no Python %d.%d or newer here" % j.BOOTSTRAP_PYTHON
            )
        wait = min(900, j.left(deadline, "provisioning"))
        j.must([python, "-m", "venv", venv], "bootstrap_failed", timeout=wait, pod=True)
    j.must(
        [venv_python, "-m", "pip", "install", "--quiet", "-e", tree],
        "bootstrap_failed",
        timeout=min(900, j.left(deadline, "provisioning")),
        cwd=tree,
        pod=True,
    )
    with open(mark, "w", encoding="utf-8") as fh:
        fh.write(project)
    return bin_


def serving(j: Any, name: str) -> tuple:
    """``(pod, commit)``: the status of this job's pod and its worktree's ``HEAD`` while it
    is up with no job of its own running, else ``({}, "")``.

    The live pod decides, never the state: the state names the latest attempt, and a failed
    ``up`` of another commit leaves the pod it did not replace running. The pod counts
    when it is up and pinned to this job's worktree. A ``pod status`` or a ``HEAD`` that
    cannot be read raises ``status_failed``: a start launched then would stop a pod that
    may be the one serving the commit asked for.
    """
    tree = os.path.join(j.ROOT, "wt", name)
    if j.unit_active(name) or not os.path.isdir(tree):
        return {}, ""
    try:
        bin_ = j.stopping_bin(name)
        pod = j.own_pod(bin_, name) if bin_ else {}
    except j.JobError as exc:
        if exc.code != j.NOT_OWN_POD:
            raise
        return {}, ""
    if pod.get("status") != "up":
        return {}, ""
    head = j.tree_head(tree)
    if not head:
        raise j.JobError("status_failed", "git could not read the commit the pod's worktree has")
    return pod, head


def listening(j: Any, name: str, port: str) -> str:
    """The phase pod *name*'s new job wrote once it left ``starting``, read every half
    second for 30 s, the last read after the last wait. A job that failed takes no bundle:
    ``port_busy`` as itself, any other code as ``job_not_started`` naming it."""
    for tries in range(61):
        seen = j.read_state(name)
        phase = seen.get("phase", "")
        if phase == "failed":
            code = str(seen.get("error", "")).split(":", 1)[0]
            if code == "port_busy":
                raise j.JobError("port_busy", port)
            raise j.JobError("job_not_started", "the job failed before it listened: %s" % code)
        if phase != "starting":
            return phase
        if tries < 60:
            j.time.sleep(0.5)
    raise j.JobError("job_not_started", "the job did not start listening")


def _bootstrapped(j: Any, tree: str, deadline: float) -> str:
    """:func:`bootstrap`'s ``kirocrew``, refused ``driver_unsupported`` unless it has all the
    installed one must have (:func:`able`): a commit sent from before ``--expect-checkout``
    would start a pod that no read, restart or ``down`` here could then act on."""
    bin_ = j.bootstrap(tree, deadline)
    lack = j.able(bin_, j.pod_runner())
    if lack:
        raise j.JobError(
            "driver_unsupported", "the commit sent installs a Kiro Crew with %s" % lack
        )
    return bin_


def _pin_boot(j: Any, bin_: str) -> None:
    """On macOS, make *bin_* the ``kirocrew`` the pod's plist boots."""
    if j.pod_runner() == "launchd":
        os.environ[POD_BIN_ENV] = bin_


def up_pod(j: Any, name: str, tree: str, deadline: float, *, key: bool = False) -> str:
    """``pod up`` with the driver this host can use; the installed one falls back once.

    An installed driver that fails in a way that names a missing option or runner
    (``INCAPABLE_RE``) is replaced by the sent checkout's own install, and the state
    says so. On an attached host every ``pod up`` passes ``--sign-in``
    (``host_pod_job_key.up_sign_in``, ``none`` without that module): a pod there never
    signs in with the machine user's own sign-in, and a driver whose ``pod up`` lacks the
    option refuses rather than boots, as does a sent commit whose boot cannot apply it (no
    ``SIGN_IN_MODULE``). On macOS the plist boots the driver chosen here (``POD_BIN_ENV``),
    not a ``kirocrew`` found on ``PATH``. With *key*, the pod's ``key_wait``
    (``host_pod_job_key.wait``) runs first, with the chosen driver's Python; its time is
    added to *deadline*.
    """
    choice = j.choose_driver()
    if choice["driver"] == "none":
        raise j.JobError("driver_unsupported", choice["reason"])
    confined = os.environ.get(j.job_env.CONFINE_ENV) == "1"
    if confined and not os.path.isfile(os.path.join(tree, *SIGN_IN_MODULE)):
        raise j.JobError(
            "driver_unsupported",
            "the commit sent cannot boot a pod signed out, which this host needs",
        )
    bin_ = choice["bin"] if choice["driver"] == "installed" else _bootstrapped(j, tree, deadline)
    j.write_state(name, driver=choice["driver"], driver_reason=choice["reason"], driver_bin=bin_)
    if key:
        python = j.job_key.driver_python(j, choice["driver"], bin_)
        deadline += j.job_key.wait(j, name, python)
        j.write_state(name, phase="provisioning")
    held = j.job_key.up_sign_in(j, name) if j.job_key is not None else contextlib.nullcontext("")
    with held as sign_in:
        return _up_with(j, name, tree, deadline, choice, bin_, sign_in)


def _up_with(
    j: Any, name: str, tree: str, deadline: float, choice: dict, bin_: str, sign_in: str
) -> str:
    """:func:`up_pod`'s ``pod up`` with the chosen driver, and its one fallback."""
    argv = ["pod", "up", name, "--checkout", tree, "--provision", "--json", "--no-token"]
    if not sign_in and os.environ.get(j.job_env.CONFINE_ENV) == "1":
        # An attached host's pod never boots with the machine user's own sign-in.
        sign_in = "none"
    if sign_in:
        argv += ["--sign-in", sign_in]
    # From here a pod may run, so a missing driver is refused again (``stopping_bin``).
    j.write_state(name, pod_up_ran=True)
    _pin_boot(j, bin_)
    done = j.run([bin_, *argv], timeout=j.left(deadline, "provisioning"), cwd=tree, pod=True)
    if done.returncode == 0:
        return done.stdout
    text = (done.stderr or "") + (done.stdout or "")
    incapable = j.INCAPABLE_RE.search(text)
    if choice["driver"] == "installed" and incapable:
        reason = (
            "the installed Kiro Crew could not run this pod (%s); the sent checkout is used"
            % incapable.group(0)
        )
        bin_ = _bootstrapped(j, tree, deadline)
        j.write_state(name, driver="bootstrap", driver_reason=reason, driver_bin=bin_)
        _pin_boot(j, bin_)
        return j.must(
            [bin_, *argv],
            "pod_up_failed",
            timeout=j.left(deadline, "provisioning"),
            cwd=tree,
            pod=True,
        )
    raise j.JobError("pod_up_failed", text[-j.TAIL :], quoted=True)


__all__ = ["able", "bootstrap", "choose_driver", "listening", "serving", "up_pod"]
