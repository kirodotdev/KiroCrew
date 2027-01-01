"""What the host job reads of the host itself: the attach preflight's ``probe`` verb, and
which boot this is (a pod that was up before the host restarted reads ``failed``).

Shipped beside ``cloud/host_pod_job.py`` and imported by it on the host, like
``host_pod_job_env``: stdlib only, Python 3.7 or later. Each function takes the job
module as its first argument and reads every helper from it at call time.
"""

from __future__ import annotations

import contextlib
import glob
import os
import platform
import shutil
import sys
from typing import Any


def probe(j: Any, repo_url: str) -> dict:
    """What an attach's preflight reads of this host, in one answer.

    *j* is the job module, so every helper is read from it at call time.
    """
    j.check(j.REPO_RE, repo_url, "repo")
    j.job_env.refresh(j.ROOT)
    git = j.job_env.best_git(j.ROOT)
    version = j.run([git, "--version"], timeout=30).stdout.strip() if git else ""
    node = j.job_env.best_node(j.ROOT)
    npm = os.path.join(os.path.dirname(node), "npm") if node else ""
    npm = npm if npm and os.access(npm, os.X_OK) else j.job_env.which("npm", j.ROOT)
    # Asked where the dashboard build runs them (``pod_env``), whose HOME may be moved.
    node_version, npm_works = pod_version(j, node), bool(pod_version(j, npm))
    launcher = j.installed_kirocrew()
    installed_version = ""
    try:
        if launcher:
            done = j.run([launcher, "--version"], timeout=60, pod=True)
            installed_version = done.stdout.strip()[-80:]
    except j.JobError:  # a launcher that cannot start reads as no version
        installed_version = ""
    try:
        egress = bool(git) and (
            j.run([git, "ls-remote", "--exit-code", repo_url, "HEAD"], timeout=20).returncode == 0
        )
    except j.JobError:  # a timeout is no egress, a warning, as a refused connection is
        egress = False
    try:
        # The pods folder may be a volume of its own; ``refresh`` made it just above.
        free = shutil.disk_usage(j.ROOT if os.path.isdir(j.ROOT) else os.path.expanduser("~")).free
    except OSError:
        free = 0
    systemd = os.path.isdir(j.SYSTEMD_MARK)
    driver = j.choose_driver()
    python = j.bootstrap_python()
    found = {"git": git, "node": node, "npm": npm, "kirocrew": launcher, "python": python}
    # A tool the job found at a fixed place of its own (an install's ``kirocrew``, the
    # Python beside it) needs no login shell either.
    where = {
        k: j.job_env.origin(v, j.ROOT) or (v and j.job_env.NON_LOGIN) for k, v in found.items()
    }
    keys = getattr(j, "job_key", None)  # only the attach lane's job has the key files
    return {
        "tool_paths": where,
        "platform": platform.system(),
        "arch": platform.machine(),
        "systemd": systemd,
        "linger": j._linger_now() if systemd else False,
        "runner": j.backend(),
        "pod_runner": j.pod_runner(),
        "git": version[-60:],
        "python": "%d.%d" % sys.version_info[:2],
        "bootstrap_python": bool(python),
        "node": node_version[-30:],
        "npm": npm_works,
        "kirocrew": installed_version,
        "driver": driver["driver"],
        "driver_reason": driver["reason"],
        # ``False`` only on a Mac whose user has no desktop session (``gui_domain_missing``).
        "desktop_session": driver.get("desktop_session", True),
        "egress": egress,
        "free_bytes": int(free),
        # A key an earlier attachment of this folder left (``host_pod_job_key``).
        "key_found": keys is not None and keys.folder_holds_key(j),
    }


def pod_version(j: Any, tool: str) -> str:
    """What *tool* ``--version`` prints in the pod CLI's environment, ``""`` when it fails.

    A HOME-keyed shim (asdf, mise) found under the job's own HOME may not resolve there.
    """
    if not tool:
        return ""
    try:
        done = j.run([tool, "--version"], timeout=30, pod=True)
    except j.JobError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


#: The file beside the job that names the Python it runs with (``hosts_attach.recover_down``).
PYTHON_FILE = "python"


def note_python(job_file: str) -> None:
    """Write :data:`PYTHON_FILE` beside *job_file* once, so the owner's recovery command runs
    the job with the Python the script found. Only in a ``job-*`` folder a script wrote, so
    a run from a source tree writes nothing there. Never raises."""
    folder = os.path.dirname(os.path.abspath(job_file))
    path = os.path.join(folder, PYTHON_FILE)
    if not os.path.basename(folder).startswith("job-") or os.path.exists(path):
        return
    if not sys.executable:
        return
    tmp = "%s.%d" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(sys.executable)
        os.replace(tmp, path)  # rename-ok: runs on the host, stdlib only
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)


#: A file every checkout that boots as a detached pod carries (``pod/detached.py``'s own
#: ``DETACHED_BOOT_FILE``, written out because this file is stdlib only).
DETACHED_BOOT_FILE = "src/kiro_crew/pod/detached.py"
#: ``host_pod_job_up.SIGN_IN_MODULE`` as a tree path.
SIGN_IN_FILE = "src/kiro_crew/pod/sign_in.py"


def old_target(j: Any, repo: str, commit: str) -> None:
    """Refuse a rebuild onto *commit* before the running pod stops, when ``pod up`` would
    refuse *commit* only after the stop: on an attached host, one whose boot cannot apply
    ``--sign-in`` (``host_pod_job_up.SIGN_IN_MODULE``); for a detached pod, one from before
    detached pods. Only trees are read, which a partial clone keeps."""
    kept = "the running pod was left as it was. Up a newer commit."
    if os.environ.get(j.job_env.CONFINE_ENV) == "1" and not _carries(j, repo, commit, SIGN_IN_FILE):
        raise j.JobError(
            "driver_unsupported",
            "commit %s cannot boot a pod signed out, which this host needs; %s"
            % (commit[:12], kept),
        )
    if j.pod_runner() == "detached" and not _carries(j, repo, commit, DETACHED_BOOT_FILE):
        raise j.JobError(
            "checkout_too_old",
            "commit %s predates detached pods, so it cannot run without systemd; %s"
            % (commit[:12], kept),
        )


def _carries(j: Any, repo: str, commit: str, path: str) -> bool:
    argv = [j.git_bin(), "-C", repo, "ls-tree", "--name-only", "-z", commit, "--", path]
    done = j.run(argv, timeout=60)
    return done.returncode == 0 and done.stdout.split("\0")[0] == path


#: Where Linux says which boot this is; it changes on every boot.
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"


def boot_id() -> str:
    """This boot's id, or ``""`` where the host cannot say (no ``/proc``)."""
    try:
        with open(BOOT_ID_FILE, encoding="ascii", errors="replace") as fh:
            return fh.read(64).strip()
    except OSError:
        return ""


def gone_since_up(j: Any, name: str, state: dict, pod: dict) -> dict:
    """*state*, read ``failed`` when it says ``up`` and the pod says it is not.

    One state, not ``up`` beside a pod that is down: ``host_restarted`` when the boot id
    differs from the one recorded at ``up``, else ``pod_stopped``. Only the answer says so:
    the recorded ``up`` stays, because ``pod status`` also reads ``down`` while systemd
    waits to restart the unit and during a ``restart``, so a later read of the healthy pod
    reads ``up`` again and ``start`` still finds it ``already_running``.
    """
    # A read that failed (``unknown``) says nothing about the pod: only a status the pod
    # CLI reported marks it gone.
    if state.get("phase") != "up" or not pod or pod.get("status") in ("up", "unknown"):
        return state
    was, now = str(state.get("boot_id") or ""), j.boot_id()
    if was and now and was != now:
        error = "host_restarted: the host restarted since the pod went up; up it again"
    else:
        error = "pod_stopped: the pod is no longer running; up it again"
    return {**state, "phase": "failed", "error": error, "log_tail": j.job_log(name, 20)[-j.TAIL :]}


def judge(j: Any, name: str, state: dict, info: dict, alive: bool) -> tuple:
    """``liveness``'s verdict on a phase that cannot go on: the job stopped, ``failed``.

    A ``starting`` with no process is judged only with the pod's name held (``name_lock``)
    and the job read again: the ``start`` that holds the name may still be launching it.
    While another verb holds the name the state is left as it is.
    """
    if alive or state.get("phase") != "starting":
        return _judged(j, name, state, info, alive)
    try:
        with j.name_lock(name):
            info = j.job_info(name)
            if j.job_alive(info):
                return j.read_state(name), True
            return _judged(j, name, state, info, False)
    except j.JobError as exc:
        if exc.code != "pod_busy":
            raise
        return state, alive


def _judged(j: Any, name: str, state: dict, info: dict, alive: bool) -> tuple:
    phase = state.get("phase", "")
    asked = j.time.time()
    if info.get("ActiveState") in j.RUNNING_STATES + ("deactivating",):
        j.stop_job(j.unit(name), name)
    timed_out = "phase_timed_out: %s took longer than %ds" % (phase, j.PHASE_SECS[phase])
    # The job may have moved on after the caller read its state (written `up`, then
    # exited). Its process is gone or stopped now, so it writes nothing more: the state
    # read here is its last, and only a phase still the one judged becomes `failed`.
    fresh = j.read_state(name)
    if (fresh.get("phase"), fresh.get("phase_at")) != (phase, state.get("phase_at")):
        stopped = str(fresh.get("error", "")).startswith("job_stopped")
        if alive and stopped and float(fresh.get("phase_at") or 0) >= asked:
            # The job wrote this read's own stop as a stop: it was its phase's deadline.
            j.write_state(name, error=timed_out)
            return j.read_state(name), False
        return fresh, False
    since = float(state.get("phase_at") or state.get("updated_at") or 0)
    now = j.time.time()
    if alive:
        error, when = timed_out, now
    else:
        error = "job_gone: the host job ended during %s without finishing (result %s, exit %s)" % (
            phase,
            info.get("Result") or "unknown",
            info.get("ExecMainStatus") or "unknown",
        )
        when = max(since, j.ended_at(info, now))
    tail = j.job_log(name, 20)[-j.TAIL :]
    j.write_state(name, phase="failed", phase_at=when, error=error, log_tail=tail)
    return j.read_state(name), False


def in_flight(j: Any, commit: str, but: str) -> bool:
    """Whether a live job of another pod than *but* is receiving or fetching *commit*."""
    for path in glob.glob(os.path.join(j.ROOT, "pods", "*", "state.json")):
        other = os.path.basename(os.path.dirname(path))
        state = j.read_json(path)
        if other == but or state.get("commit") != commit:
            continue
        if state.get("phase") in ("starting", "receiving", "fetching") and j.unit_active(other):
            return True
    return False


def claimed_missing(
    j: Any, listing: str, repo_url: str, name: str = "", wait: float = 0.0, until: float = 0.0
) -> tuple:
    """``(gone, pending)``: the commits of *listing* the clone of *repo_url* does not keep.

    The gateway cuts a bundle against commits it sent here before and names them; the
    host checks each before anything starts, so a bundle is never trusted to fit. A commit
    another pod's live job is still receiving or fetching is not gone: ``start`` waits up
    to *wait* seconds from the call for that job to keep it, and a commit still on its way
    after that is ``pending``. Only one nothing here is bringing is ``gone``. Every git
    probe ends by *until* (``time.monotonic``; 60 seconds from the call when not given),
    and so does the wait.
    """
    wanted = j.commit_list(listing, "bases")
    began = j.time.monotonic()
    until = until or began + 60
    deadline = min(until, began + wait)
    have = set(j.kept(wanted, repo_url, until))
    missing = [c for c in wanted if c not in have]
    while missing:
        coming = [c for c in missing if j.in_flight(c, name)]
        if not coming or j.time.monotonic() >= deadline:
            return [c for c in missing if c not in coming], coming
        j.time.sleep(1.0)
        have = set(j.kept(missing, repo_url, until))
        missing = [c for c in missing if c not in have]
    return [], []


#: Where :func:`upstream_lacks` fetches to, one ref per pod, deleted after it reads it.
PROBE_REF = "refs/kchp/probe/"
#: Seconds a ``start`` waits for the clone's lock, and gives each fetch, to ask the upstream.
UPSTREAM_ASK_SECS = 20


class _Busy(Exception):
    """The clone's lock is still held: the upstream is not asked this time."""


def upstream_lacks(j: Any, repo_url: str, branch: str, commit: str, name: str) -> str:
    """The commit the upstream's *branch* is at when the upstream cannot serve *commit*, else ``""``.

    Asked by a ``github`` start: the gateway chose ``github`` because its checkout's copy
    of the upstream's branch holds the commit, and that copy may be out of date (a branch
    force-pushed since). The host asks the upstream for the commit itself, holding the
    clone's lock as a job's fetch does; when the upstream refuses it, the branch's commit
    comes back, which the gateway cuts a bundle against. With no clone yet, a lock held
    past :data:`UPSTREAM_ASK_SECS`, or an upstream that cannot be reached, nothing is
    known and ``""`` comes back: the job's own fetch then says what it finds.
    """
    repo = j.job_env.clone_dir(j.ROOT, repo_url)
    if not os.path.isdir(os.path.join(repo, ".git")):
        return ""
    git, probe = j.git_bin(), PROBE_REF + name
    until = j.time.monotonic() + UPSTREAM_ASK_SECS

    def wait() -> None:
        if j.time.monotonic() >= until:
            raise _Busy()

    def fetch(spec: str) -> Any:
        argv = [git, "-C", repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head"]
        return j.run(argv + ["origin", spec], timeout=UPSTREAM_ASK_SECS)

    try:
        with j.file_lock(j.REPO_LOCK, wait):
            try:
                # A ``sha256:`` name carries no URL: the clone's own origin is that upstream.
                if not j.REF_RE.match(repo_url):
                    argv = [git, "-C", repo, "config", "--get-all", "remote.origin.url"]
                    if j.run(argv, timeout=60).stdout.split() != [repo_url]:
                        # As a job's fetch sets it: the clone's one origin is its upstream.
                        argv[3:] = ["config", "--replace-all", "remote.origin.url", repo_url]
                        j.must(argv, "fetch_failed")
                asked = fetch("+%s:%s" % (commit, probe))
                if asked.returncode == 0 or j.fetch_reason(asked.stderr + asked.stdout):
                    return ""
                if fetch("+refs/heads/%s:%s" % (branch, probe)).returncode != 0:
                    return ""
                tip = j.run([git, "-C", repo, "rev-parse", "--verify", probe], timeout=60).stdout
                return tip.strip() if j.COMMIT_RE.match(tip.strip()) else ""
            finally:
                with contextlib.suppress(j.JobError):
                    j.run([git, "-C", repo, "update-ref", "-d", probe], timeout=60)
    except (_Busy, j.JobError):
        return ""


__all__ = [
    "claimed_missing",
    "in_flight",
    "BOOT_ID_FILE",
    "PROBE_REF",
    "boot_id",
    "gone_since_up",
    "note_python",
    "old_target",
    "judge",
    "probe",
    "upstream_lacks",
]
