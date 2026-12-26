"""The program a launched host runs for ``ctx.hosts.pod*`` (``apps/host_pods_sdk.py``).

Not imported by the gateway: ``cloud/host_pod_scripts.py`` reads its source, and every
script it sends through the host's lane carries it (compressed) and runs it as
``<python> job.py <verb> <args>`` with the first Python 3.7 or later the script finds
(``cloud/host_python.py``). It imports only the standard library and its siblings
written into the same folder (``host_pod_job_env``, ``_probe``, ``_token``, ``_up`` and,
on an attached host, ``_key``), never Kiro Crew: on ``up`` the host does not yet have
the commit it is asked to run.

A job outlives the script as a ``systemd --user`` unit on a host booted with systemd,
else as a detached process in a session of its own (:func:`backend`;
``KIROCREW_POD_BACKEND`` forces one). Every value it gets was checked by the gateway and
is checked again here. It runs only fixed commands (``git`` on its own clone of the
checkout's upstream, ``loginctl``, ``systemctl``/``systemd-run --user``, ``journalctl``,
itself, the host's ``kirocrew pod`` verbs, and the driver's Python on
``host_pod_key.py``) and prints one line, ``KCHP-RESULT <json>``. A lane may keep that
output where others read it (the built-in lane does, in the command history), so no verb
prints a credential or pod text: a token or a read's answer leaves only over a port
forward (``handout``, ``answer``).

Verbs (:func:`dispatch`; each one's arguments and answers are in
``docs/system-specs/modules/cloud.md``): ``start`` and ``run`` (an ``up``: receive the
bundle, fetch, check out, ``kirocrew pod up``, each phase with a deadline in
:data:`PHASE_SECS`, and on an attached host the pods' key wait first), ``status``,
``restart``, ``down``, ``logs``, ``api``, ``url``, ``probe``, ``key`` and ``key_remove``
(``host_pod_job_key``), and ``handout``, ``answer`` and ``serve``
(``host_pod_job_token``).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

try:  # imported from the package (the gateway's tests)
    from . import host_pod_job_env as job_env
    from . import host_pod_job_key as job_key
    from . import host_pod_job_probe as job_probe
    from . import host_pod_job_stop as job_stop
    from . import host_pod_job_token as job_token
    from . import host_pod_job_up as job_up
except ImportError:  # run on the host: the siblings the script wrote into the same folder
    import host_pod_job_env as job_env  # type: ignore[no-redef]
    import host_pod_job_probe as job_probe  # type: ignore[no-redef]
    import host_pod_job_stop as job_stop  # type: ignore[no-redef]
    import host_pod_job_token as job_token  # type: ignore[no-redef]
    import host_pod_job_up as job_up  # type: ignore[no-redef]

    try:  # only the attach lane's scripts carry it (``host_pod_scripts.KEY_FILES``)
        import host_pod_job_key as job_key  # type: ignore[no-redef]
    except ModuleNotFoundError as exc:
        if exc.name != "host_pod_job_key":
            raise
        job_key = None  # type: ignore[assignment]


def _key_fields(state: dict, only: tuple) -> dict:
    """What a status says of the pods' key (``host_pod_job_key``), ``{}`` without it."""
    return job_key.fields_of(sys.modules[__name__], state, only) if job_key else {}


ROOT = os.path.expanduser("~/kirocrew-host-pods")
MARK = "KCHP-RESULT "
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
COMMIT_RE = re.compile(r"[0-9a-f]{40}\Z")
SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
PATH_RE = re.compile(r"/api[A-Za-z0-9/_.~%?&=+,:-]*\Z")
#: The upstream URL and default branch, as ``cloud/host_pod_upstream.py`` allows them; a
#: test pins these equal to that module's patterns.
REPO_RE = re.compile(
    "(?=.{1,300}\\Z)(?:https://[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::[0-9]{1,5})?/[A-Za-z0-9._~+][A-Za-z0-9._~/+-]{0,250}|ssh://(?:[A-Za-z0-9_][A-Za-z0-9._-]{0,63}@)?[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::[0-9]{1,5})?/[A-Za-z0-9._~+][A-Za-z0-9._~/+-]{0,250}|[A-Za-z0-9_][A-Za-z0-9._-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?:/?[A-Za-z0-9._~+][A-Za-z0-9._~/+-]{0,250})\\Z"
)
#: ``start``'s stand-in for an upstream other than the public one: the SHA-256 of its URL,
#: which then comes first on the receiver's stream (``host_pod_scripts.upstream_ref``).
REF_RE = re.compile(r"sha256:[0-9a-f]{64}\Z")
BRANCH_RE = re.compile(
    "(?!.*\\.\\.)(?!.*//)(?!.*\\.lock\\Z)[A-Za-z0-9][A-Za-z0-9._/-]{0,99}(?<![./])\\Z"
)
#: What git prints when it cannot reach a repository, and when it may not read it.
CANNOT_REACH = re.compile(
    r"Could not resolve host|Connection (?:timed out|refused|reset)|Network is unreachable|"
    r"Failed to connect|Operation timed out|Temporary failure in name resolution|"
    r"Could not read from remote repository|No route to host",
    re.IGNORECASE,
)
NOT_ALLOWED = re.compile(
    r"Authentication failed|Permission denied|could not read Username|could not read Password|"
    r"terminal prompts disabled|Repository not found|HTTP/[0-9.]+ 40[134]|"
    r"returned error: 40[134]|access denied|not authorized|Host key verification failed",
    re.IGNORECASE,
)
#: Where the host keeps each commit a bundle brought, so later bundles can be cut
#: against it and an ``up`` of the same commit needs no bundle.
SENT_REF = "refs/kchp/sent/"
#: Where one pod's job fetches its commit to: a ref of its own, so two jobs fetching at
#: once never read each other's result (``FETCH_HEAD`` is one file for the whole clone).
IN_REF = "refs/kchp/in/"
#: The lock every job holds while it changes the shared clone (fetch, keep, worktree).
REPO_LOCK = "repo.lock"
#: Seconds ``start`` waits for a base another job on this host is still fetching.
PENDING_WAIT_SECS = 60
#: The lock of one pod's name (:func:`name_lock`). A ``down`` that ends removes it.
LOCK_LEAF = "pod-%s.lock"
TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{16,4096}\Z")
#: Where a host booted with systemd says so (``sd_booted``).
SYSTEMD_MARK = "/run/systemd/system"
#: Forces the runner: ``systemd`` or ``detached``; anything else lets the host decide.
BACKEND_ENV = "KIROCREW_POD_BACKEND"
#: Set for a detached job's own process: its job name, and the seconds it may run.
UNIT_ENV = "KCHP_UNIT"
MAX_ENV = "KCHP_MAX_SECS"
#: The pipe a detached job waits on until its starter wrote its process record (:func:`launch`).
GATE_ENV = "KCHP_GATE_FD"
#: Seconds a detached job has to end after ``SIGTERM`` before it gets ``SIGKILL``.
STOP_SECS = 10
#: How long ``run`` listens for the bundle.
RECEIVE_SECS = 300
#: How long a ``run`` job may last before systemd, or its own deadline, stops it.
JOB_MAX_SECS = 3600
#: The longest each phase may take. ``status`` fails a phase past it, so no phase reads
#: as on its way up for ever; the job bounds its own commands by the same numbers.
#: Their sum stays under :data:`JOB_MAX_SECS`.
PHASE_SECS = {
    "starting": 120,
    "receiving": RECEIVE_SECS + 60,
    "fetching": 1200,
    "provisioning": 1800,
    # The pods' key on an attached host (``host_pod_job_key.wait``): at most 120.
    "key_wait": 90,
}
#: Seconds a ``starting`` phase may have no unit yet (``systemd-run`` is on its way).
GRACE_SECS = 30
#: How long ``serve`` waits for the gateway to take the token.
HANDOUT_SECS = 90
#: The most the token's mint takes once the gateway proved its secret; the gateway waits
#: for the token longer (``host_pod_transport.TOKEN_REPLY_SECS``; a test pins it).
TOKEN_MINT_SECS = 60
#: The most a ``url`` read takes; the gateway's wait for it is longer
#: (``host_pods_sdk.URL_WAIT_SECS``; a test pins it).
URL_SECS = 60
#: The most a read the ``answer`` verb serves takes after its connection: the longest of
#: its own commands (``logs`` and ``api`` waiting on the pod's name lock) and the reply.
ANSWER_WORK_SECS = 150
#: The most characters of an API answer's serialized reply (the forward carries it whole).
API_ANSWER_CHARS = 24000
#: The most bytes one ``kirocrew`` call's error keeps.
TAIL = 1500
#: The most characters the answer line may have. Core reads the first 24,000 of the
#: output, so the line is cut to fit (logs lose their oldest lines) or refused.
OUTPUT_BUDGET = 22000
#: The keys :func:`emit` may shorten, oldest text first, to fit the budget.
TRIMMABLE = ("job_log", "pod_log", "log_tail", "error", "detail")
#: The keys of ``kirocrew pod status --json`` an ``up`` that leaves the pod running
#: passes on in its output: no checkout path or sign-in problem, and the sign-in mode only
#: as one of :data:`UP_SIGN_IN_MODES` (the key's delivery reads it, ``host_pods_key``).
UP_POD_KEYS = ("status", "port", "health", "sign_in")
#: The ``sign_in`` words an ``up``'s output may carry (``pod/sign_in.py``'s modes); any
#: other value, and the sign-in problem, stays on the forward.
UP_SIGN_IN_MODES = ("host", "api_key", "none", "host_login")
#: The keys of ``kirocrew pod status --json`` the status answer passes on when present.
POD_KEYS = (
    "status",
    "port",
    "health",
    "build",
    "sign_in",
    "sign_in_problem",
    "backend",
    "not_enforced",
    "process",
)
#: The phases of a job that has not finished.
LIVE_PHASES = ("starting", "receiving", "fetching", "provisioning", "key_wait")
#: Seconds ``restart`` waits for the pod to answer health 200.
HEALTH_WAIT_SECS = 60
TOKEN_TTL = "2h"


class JobError(Exception):
    """A step failed; ``code`` is what the gateway maps it to.

    *quoted* marks a *detail* that quotes a command's own output (git's, the pod CLI's),
    which may hold the pod's text: a script's answer (:func:`main`) carries its code only,
    and the detail reaches the gateway over a forward (:func:`answer`) or the job's state.
    """

    def __init__(self, code: str, detail: str = "", *, quoted: bool = False) -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail
        self.quoted = quoted


def emit(payload: dict) -> None:
    line = json.dumps(payload, sort_keys=True)
    while len(line) > OUTPUT_BUDGET:
        # The longest text loses its oldest part first, so each keeps its newest lines.
        texts = [k for k in TRIMMABLE if isinstance(payload.get(k), str) and payload[k]]
        if not texts:
            break
        key = max(texts, key=lambda k: len(payload[k]))
        text = payload[key]
        payload[key] = text[min(len(text), len(line) - OUTPUT_BUDGET + 64) :]
        line = json.dumps(payload, sort_keys=True)
    sys.stdout.write(MARK + line + "\n")
    sys.stdout.flush()


def check(pattern: "re.Pattern[str]", value: str, what: str) -> str:
    if not pattern.match(value):
        raise JobError("invalid_argument", what)
    return value


#: Where an install puts the host user's ``kirocrew``, tried in order before ``PATH``: the
#: install locations the remote token mint searches (``token_mint.REMOTE_BIN_CANDIDATES``).
KIROCREW_CANDIDATES = (
    "~/.local/bin/kirocrew",
    "~/.kirocrew-app/.venv/bin/kirocrew",
    "~/.toolbox/bin/kirocrew",
)


def kirocrew() -> str:
    found = installed_kirocrew()
    if not found:
        raise JobError("not_installed", "kirocrew is not installed for this user")
    return found


def git_bin() -> str:
    """The host's ``git`` on either ``PATH`` (``host_pod_job_env``), or ``no_tools``."""
    found = job_env.which("git", ROOT)
    if not found:
        raise JobError("no_tools", "missing: git")
    return found


def installed_kirocrew() -> str:
    """The host's own ``kirocrew``: the first of :data:`KIROCREW_CANDIDATES` it has, else
    the one on either ``PATH`` (``host_pod_job_env``), or ``""``."""
    for candidate in KIROCREW_CANDIDATES:
        path = os.path.expanduser(candidate)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return job_env.which("kirocrew", ROOT)


#: The options and verbs the job passes the pod driver; one lacking any is not used.
UP_OPTIONS = ("--checkout", "--provision", "--json", "--no-token")
#: What a driver needs more on an attached host: every pod there records its sign-in
#: (``host_pod_job_key.up_sign_in``), so none takes the machine user's own.
CONFINED_UP_OPTIONS = ("--sign-in",)
POD_VERBS = ("status", "url", "api", "token", "down", "logs", "restart")
#: The module each pod runner lives in.
RUNNER_MODULES = {
    "systemd": "kiro_crew.pod.unit",
    "launchd": "kiro_crew.pod.launchd",
    "detached": "kiro_crew.pod.detached",
}
#: The runners a sent checkout can carry, each with its module in ``src/kiro_crew/pod/``;
#: the bootstrap refuses a commit sent without the one this host needs.
CHECKOUT_RUNNERS = ("systemd", "launchd", "detached")
#: Beside a bootstrap's ``kirocrew``: the hash of the project files it installed from.
INSTALLED_MARK = ".kirocrew-installed"
#: The oldest Python a Kiro Crew install runs on, for the bootstrap.
BOOTSTRAP_PYTHON = (3, 12)
#: What a pod driver prints when it cannot do what this host needs.
INCAPABLE_RE = re.compile(
    r"unrecognized arguments|invalid choice|No module named ['\"]?kiro_crew|"
    r"unknown (?:pod )?backend|not supported on this host|Failed to connect to bus|"
    r"systemd.{0,40}(?:not available|unavailable|not running)",
    re.IGNORECASE,
)
_MODULE_PROBE = (
    "import importlib.util, sys; "
    "sys.exit(0 if importlib.util.find_spec(sys.argv[1]) is not None else 1)"
)


def pod_runner() -> str:
    """The runner a pod on this host needs: ``launchd``, ``systemd`` or ``detached``."""
    if sys.platform == "darwin":
        return "launchd"
    return "systemd" if backend() == "systemd" else "detached"


#: The Python a ``kirocrew`` launcher runs (``host_pod_job_env.launcher_python``).
launcher_python = job_env.launcher_python


def able(launcher: str, runner: str) -> str:
    """What *launcher* lacks for *runner*, ``""`` when nothing (``host_pod_job_up``)."""
    return job_up.able(sys.modules[__name__], launcher, runner)


def bootstrap_python() -> str:
    """A Python new enough to install the sent checkout, with ``venv`` and ``ensurepip``."""
    names = ["python3"] + ["python3.%d" % m for m in range(20, BOOTSTRAP_PYTHON[1] - 1, -1)]
    installed = installed_kirocrew()
    candidates = [path for n in names for path in job_env.which_all(n, ROOT)]
    if installed:
        candidates.append(launcher_python(installed))
    wanted = "import sys, ensurepip, venv; sys.exit(0 if sys.version_info >= (%d, %d) else 1)"
    wanted %= BOOTSTRAP_PYTHON
    for path in candidates:
        if path and run([path, "-c", wanted], timeout=30, pod=True).returncode == 0:
            return path
    return ""


def choose_driver() -> dict:
    """Which pod driver this host uses, and why (``host_pod_job_up``)."""
    return job_up.choose_driver(sys.modules[__name__])


#: What a bootstrap's install mark compares (``host_pod_job_env``).
_project_hash, _read_mark = job_env.project_hash, job_env.read_mark


def bootstrap(tree: str, deadline: float) -> str:
    """Install the sent checkout and return its ``kirocrew`` (``host_pod_job_up``)."""
    return job_up.bootstrap(sys.modules[__name__], tree, deadline)


def pod_bin(name: str) -> str:
    """The pod driver pod *name* runs with: the one its up chose, else the installed one."""
    chosen = str(read_state(name).get("driver_bin") or "")
    if chosen and os.access(chosen, os.X_OK):
        return chosen
    return kirocrew()


def stopping_bin(name: str) -> str:
    """:func:`pod_bin`, or ``""`` when there is none and the record shows that no ``pod up``
    of this job ever ran.

    ``start`` records ``pod_up_ran: false`` for a pod name with no worktree yet, and the
    job sets it true just before its first ``pod up`` (``host_pod_job_up.up_pod``); a
    retry keeps what the record says. So a job whose first bootstrap failed, retried or
    not, started no pod: an ``up`` again or a ``down`` has nothing to stop and goes on
    without a driver. A record without the field (an older job's) keeps the refusal,
    since a pod may run.
    """
    # Asked first: a driver that is there but cannot stop this pod (an installed one the
    # bootstrap replaced) is never run for a pod that never started.
    if read_state(name).get("pod_up_ran") is False:
        return ""
    return pod_bin(name)


def pin_file(name: str) -> str:
    """Where the pod CLI keeps the env file that pins pod *name*: ``PodConfig.load`` reads no
    ``KIROCREW_HOME`` for it."""
    folder = pod_env().get("KIROCREW_POD_ENV_DIR") or os.path.join("~", ".kiro", "crew", "pods")
    return os.path.join(os.path.abspath(os.path.expanduser(folder)), name + ".env")


def nothing_of(name: str) -> bool:
    """Whether the host has nothing of pod *name*: no record, no worktree and no pin."""
    places = (
        os.path.join(pod_dir(name), "state.json"),
        os.path.join(ROOT, "wt", name),
        pin_file(name),
    )
    return all(absent(place) for place in places)


def absent(path: str) -> bool:
    """Whether nothing is at *path*; a place that cannot be looked at is not absent."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def probe(repo_url: str) -> dict:
    """What an attach's preflight reads of this host (``host_pod_job_probe``)."""
    return job_probe.probe(sys.modules[__name__], repo_url)


def env() -> dict:
    out = dict(os.environ)
    out["PATH"] = job_env.path_value(ROOT)
    out.update(job_env.handed_env(ROOT))
    if job_env.best_node(ROOT):  # the provisioner's first Node is the one the preflight read
        out["KIROCREW_NODE_BIN_DIR"] = os.path.dirname(job_env.best_node(ROOT))
    if pod_runner() == "detached":
        # The pod runs the way its job does: a host whose job may not have a unit (no
        # lingering, no sudo) must not have the pod CLI pick one on its own.
        out[BACKEND_ENV] = "detached"
    if backend() == "systemd":
        out["XDG_RUNTIME_DIR"] = "/run/user/%d" % os.getuid()
    out["KIROCREW_POD_REPO"] = os.path.join(ROOT, "repo")
    # Each upstream has its own clone (``job_env.clone_dir``); every worktree is here.
    out["KIROCREW_POD_WORKTREES_ROOT"] = os.path.join(ROOT, "wt")
    return out


def pod_env() -> dict:
    """:func:`env` for the pod CLI: on an attached host, every place inside :data:`ROOT`."""
    return job_env.confined(env(), ROOT, pod_runner())


def run(
    argv: list, *, timeout: float = 600, cwd: str = "", pod: bool = False, input: str = ""
) -> "subprocess.CompletedProcess[str]":
    """Run *argv*; *pod* marks a pod CLI call (and the bootstrap's), run in :func:`pod_env`.

    *input*, when given, is written to the child's standard input. Standard error keeps
    its newest ``job_env.ERR_KEEP`` bytes, and ``git`` runs in ``job_env.git_env``.
    """
    base = pod_env() if pod else env()
    if os.path.basename(argv[0]) == "git":
        base = job_env.git_env(base)
    try:
        return job_env.run_bounded(
            argv, timeout=timeout, env=base, cwd=cwd or None, input=input or None
        )
    except subprocess.TimeoutExpired:
        raise JobError("timed_out", "%s did not finish in %ds" % (argv[0], timeout)) from None
    except OSError as exc:
        raise JobError("command_failed", "%s: %s" % (argv[0], exc.strerror or exc)) from None


def must(argv: list, code: str, *, timeout: float = 600, cwd: str = "", pod: bool = False) -> str:
    done = run(argv, timeout=timeout, cwd=cwd, pod=pod)
    if done.returncode != 0:
        raise JobError(code, (done.stderr or done.stdout or "")[-TAIL:], quoted=True)
    return done.stdout


def last_document(text: str) -> dict:
    """The last JSON object *text* holds, single-line or indented, or ``{}``.

    ``kirocrew pod`` prints its documents two ways: one line (``up``, ``status``,
    ``logs``, ``down``) and indented over many lines (``pod api``). Either one starts
    with ``{`` at the start of a line, and an indented document's inner lines never do,
    so each such line is tried from the end, decoding the whole document from there.
    """
    text = text or ""
    decoder = json.JSONDecoder()
    starts = [0] if text.startswith("{") else []
    starts += [m.start() + 1 for m in re.finditer(r"\n(?=\{)", text)]
    for at in reversed(starts):
        try:
            value, _end = decoder.raw_decode(text, at)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return {}


def pod_dir(name: str) -> str:
    return os.path.join(ROOT, "pods", name)


def read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def write_json(path: str, value: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(value, fh)
    os.replace(tmp, path)  # rename-ok: runs on the Linux host, stdlib only


def read_state(name: str) -> dict:
    return read_json(os.path.join(pod_dir(name), "state.json"))


def write_state(name: str, **fields: object) -> None:
    state = read_state(name)
    now = time.time()
    if "phase" in fields and (fields["phase"] != state.get("phase") or "phase_at" in fields):
        state["phase_at"] = now
        state["phase_mono"] = time.monotonic()  # what :func:`liveness` ages a phase by
    state.update(fields)
    state["updated_at"] = now
    write_json(os.path.join(pod_dir(name), "state.json"), state)


def unit(name: str) -> str:
    return "kchp-" + name


def token_unit(name: str) -> str:
    """The job that holds the pod's token handout: ``kchp-NAME.token``.

    The ``.`` keeps it apart from every pod's own job (:func:`unit`): a pod named
    ``x-token`` is ``kchp-x-token``, never pod ``x``'s token job.
    """
    return "kchp-%s.token" % name


def answer_unit(name: str, port: str) -> str:
    """The job that holds one :func:`answer`, one per port.

    The ``.`` puts it where no pod's own job (:func:`unit`, ``kchp-NAME``) or token job can
    be: a pod name holds only ``[a-z0-9-]``, so no pod named ``x-answer-N`` shares it.
    """
    return "kchp-%s.answer-%s" % (name, port)


#: The properties :func:`unit_info` reads, one ``systemctl show`` for all of them.
UNIT_PROPERTIES = (
    "LoadState",
    "ActiveState",
    "Result",
    "ExecMainStatus",
    "MainPID",
    "ExecMainExitTimestampMonotonic",
)
#: Unit states in which a unit can still be doing the job's work.
RUNNING_STATES = ("active", "activating", "reloading")


def unit_info(name: str) -> dict:
    """The :data:`UNIT_PROPERTIES` of the job's unit, read once."""
    return unit_info_of(unit(name))


def unit_info_of(unit_name: str) -> dict:
    """The :data:`UNIT_PROPERTIES` of the unit *unit_name*, read once."""
    argv = ["systemctl", "--user", "show", unit_name]
    for prop in UNIT_PROPERTIES:
        argv += ["-p", prop]
    done = run(argv, timeout=30)
    info = {}
    for line in done.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            info[key.strip()] = value.strip()
    return info


def job_alive(info: dict) -> bool:
    """Whether the job's own process still runs, from one :func:`unit_info` reading.

    The job is the unit's main process. When it dies, systemd sets ``MainPID`` to 0 at
    once, while the unit itself can stay ``active`` or ``deactivating`` for as long as
    the processes it started take to stop. So the main process decides, not the unit.
    """
    return info.get("ActiveState") in RUNNING_STATES and info.get("MainPID", "0") not in ("", "0")


def ended_at(info: dict, now: float) -> float:
    """When the job's main process exited (epoch seconds), or *now* when systemd cannot say.

    systemd gives the exit on its monotonic clock, the clock ``time.monotonic`` reads on
    Linux, so the wall time is *now* less the time since that exit.
    """
    try:
        mono = int(info.get("ExecMainExitTimestampMonotonic") or 0) / 1e6
    except ValueError:
        return now
    if mono <= 0:
        return now
    return min(now, now - (time.monotonic() - mono))


def unit_active(name: str) -> bool:
    """Whether a job of pod *name* still holds its unit: alive, or one systemd still drains
    (``systemd-run --unit=`` of the name fails until the drain ends)."""
    info = job_info(name)
    return job_alive(info) or info.get("ActiveState") == "deactivating"


#: A line systemd logs for a transient unit on every ``daemon-reload`` (the host's
#: ``kirocrew pod up`` and ``down`` run one) once the unit has stopped and its file in
#: the transient directory is gone. It says nothing about the job.
_RELOAD_NOISE = re.compile(
    r"Failed to open /run/user/\d+/systemd/transient/kchp-[a-z0-9-]+\.service"
)


def journal(name: str, lines: int, timeout: float = 600) -> str:
    argv = ["journalctl", "--user", "-u", unit(name), "-n", str(lines), "--no-pager"]
    done = run(argv, timeout=timeout)
    return "".join(
        line for line in done.stdout.splitlines(keepends=True) if not _RELOAD_NOISE.search(line)
    )


# ── the user manager, and lingering ──


def linger_on(who: str) -> bool:
    """Whether logind keeps *who*'s user manager running with no session (``Linger``)."""
    done = run(["loginctl", "show-user", who, "-p", "Linger"], timeout=30)
    return done.returncode == 0 and done.stdout.strip() == "Linger=yes"


def ensure_linger() -> None:
    """Make sure lingering is on for this user, or fail ``no_linger``.

    Run Command reaches the job through ``sudo -u <user> -i``. That login starts a user
    manager of its own, so a bus socket exists while it lasts; without lingering, logind
    stops that manager, and every unit in it, when the login ends. So the property that
    decides is ``Linger`` itself, never whether a bus exists now. Turning it on is
    idempotent; it is read again afterwards.
    """
    who = run(["id", "-un"], timeout=30).stdout.strip()
    if linger_on(who):
        return
    if os.environ.get(SUDO_ENV, "") == "no":
        raise JobError(
            "no_linger", "lingering is off for this user, and this host's job runs no sudo"
        )
    done = run(["sudo", "-n", "loginctl", "enable-linger", who], timeout=60)
    if done.returncode == 0 and linger_on(who):
        return
    # A script's output, which the lane may keep where others read it: no login, no sudo text.
    raise JobError(
        "no_linger",
        "lingering is off for this user and could not be turned on, so a pod's job would stop "
        "when the command's login ends. This user needs passwordless sudo for "
        "'loginctl enable-linger', or an administrator runs: sudo loginctl enable-linger USER",
    )


def user_bus() -> None:
    """Make sure lingering is on, then wait for this user's systemd manager bus."""
    ensure_linger()
    bus = os.path.join(env()["XDG_RUNTIME_DIR"], "bus")
    for _ in range(60):
        if os.path.exists(bus):
            return
        time.sleep(0.5)
    raise JobError("no_user_manager", "the user's systemd manager did not start")


def systemd_run(name: str, max_secs: int, body: list) -> None:
    """Start *body* of this file as the user unit *name*.

    The unit gets the user manager's environment, not this login's, so what the job must
    carry is passed by name: the script's ``PATH``, the login's ``PATH``
    (``job_env.handed_env``) and the attach lane's controls (``job_env.unit_controls``).
    Without the controls a job on an attached host would run its pod unconfined.
    """
    handed = ["--setenv=%s=%s" % pair for pair in sorted(job_env.handed_env(ROOT).items())]
    must(
        [
            "systemd-run",
            "--user",
            "--unit=" + name,
            "-p",
            "RuntimeMaxSec=%d" % max_secs,
            "--setenv=PATH=" + env()["PATH"],
            *handed,
            *job_env.unit_controls(),
            sys.executable,
            os.path.abspath(__file__),
            *body,
        ],
        "job_not_started",
        timeout=60,
    )


# ── the runner: a systemd user unit, or a detached process ──


#: Set by the attach lane's transport: this host's job never runs ``sudo``, so it uses a
#: systemd unit only when lingering is already on, and the detached runner otherwise.
SUDO_ENV = job_env.SUDO_ENV


#: Whether lingering is on for this user (``host_pod_job_env.linger_now``).
_linger_now = job_env.linger_now

_DECIDED: dict = {}


def backend() -> str:
    """``systemd`` on a host booted with it, else ``detached``; :data:`BACKEND_ENV` forces one."""
    forced = os.environ.get(BACKEND_ENV, "").strip().lower()
    if forced in ("systemd", "detached"):
        return forced
    if not os.path.isdir(SYSTEMD_MARK):
        return "detached"
    if os.environ.get(SUDO_ENV, "") != "no":
        return "systemd"
    # No sudo here: a unit only where lingering is already on, read once per process.
    key = (SYSTEMD_MARK, os.environ.get(SUDO_ENV, ""))
    if key not in _DECIDED:
        _DECIDED[key] = "systemd" if _linger_now() else "detached"
    return _DECIDED[key]


def prepare() -> None:
    """Make the host ready to keep a job running after this script ends."""
    if backend() == "systemd":
        user_bus()
    else:
        os.makedirs(ROOT, exist_ok=True)


def _files(unit_name: str, name: str) -> tuple:
    folder = pod_dir(name)
    return tuple(
        os.path.join(folder, unit_name + ext) for ext in (".proc.json", ".log", ".exit.json")
    )


def _proc_start(pid: int) -> "tuple | None":
    """``(start, state)`` of process *pid*, ``("", "")`` when there is no such process, or
    ``None`` when that cannot be read.

    The start time tells the job's own process from a later one that got the same pid:
    clock ticks since boot from ``/proc``, or on a host without ``/proc`` (macOS) the
    start ``ps`` prints (:func:`_ps_start`).
    """
    if not os.path.isdir("/proc/self"):
        return _ps_start(pid)
    try:
        with open("/proc/%d/stat" % pid, encoding="ascii", errors="replace") as fh:
            fields = fh.read().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return "", ""
    except OSError:
        return None
    return (fields[19] if len(fields) > 19 else ""), (fields[0] if fields else "")


#: Where ``ps`` ships on the hosts this job runs on. The job takes it from one of these,
#: never from ``PATH``, which a pod's user can write to.
_PS_PATHS = ("/bin/ps", "/usr/bin/ps")


def _ps_start(pid: int) -> "tuple | None":
    """``(start, state)`` of process *pid* from ``ps -o lstart= -o stat=``, ``("", "")``
    when ``ps`` lists no such process, or ``None`` when ``ps`` is missing or failed.

    ``lstart`` is five words (``Mon Dec 21 23:00:00 2026``) and the state's first letter
    reads as ``/proc``'s does (``Z`` a zombie).
    """
    ps = next((path for path in _PS_PATHS if os.access(path, os.X_OK)), "")
    if not ps:
        return None
    try:
        done = subprocess.run(
            [ps, "-o", "lstart=", "-o", "stat=", "-p", str(int(pid))],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    words = done.stdout.split()
    if not words and not done.stderr.strip():
        return "", ""  # `ps -p` exits 1 and prints nothing for a pid no process has
    if done.returncode != 0 or len(words) < 6:
        return None
    return " ".join(words[:5]), words[5][:1]


def _detached_pid(unit_name: str, name: str) -> int:
    """The pid of the detached job *unit_name* while that same process runs, else 0, or
    ``status_failed`` when that cannot be told (an unread process, a record of no start)."""
    proc_file, _log, exit_file = _files(unit_name, name)
    record = read_json(proc_file)
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 1:
        return 0
    if not record.get("start") and os.path.exists(exit_file):
        return 0
    seen = _proc_start(pid)
    if seen is None or not record.get("start"):
        raise JobError("status_failed", "cannot tell whether the job %s still runs" % unit_name)
    start, state = seen
    if state in ("Z", "X") or start != record.get("start", ""):
        return 0
    try:
        os.kill(pid, 0)  # a liveness probe: this job runs on a POSIX host only
    except ProcessLookupError:
        return 0
    except PermissionError:
        return 0
    return pid


def detached_info(unit_name: str, name: str) -> dict:
    """What :func:`unit_info` reads, for the detached job *unit_name*."""
    proc_file, _log, exit_file = _files(unit_name, name)
    if not os.path.exists(proc_file):
        return {"LoadState": "not-found", "ActiveState": "inactive", "MainPID": "0"}
    pid = _detached_pid(unit_name, name)
    if pid:
        return {"LoadState": "loaded", "ActiveState": "active", "MainPID": str(pid)}
    ended = read_json(exit_file)
    status = ended.get("status")
    if not isinstance(status, int):
        return {"LoadState": "loaded", "ActiveState": "failed", "MainPID": "0", "Result": "killed"}
    mono = ended.get("mono")
    return {
        "LoadState": "loaded",
        "ActiveState": "inactive" if status == 0 else "failed",
        "MainPID": "0",
        "Result": "success" if status == 0 else "exit-code",
        "ExecMainStatus": str(status),
        "ExecMainExitTimestampMonotonic": str(int(mono * 1e6)) if isinstance(mono, float) else "0",
    }


def runner_of(unit_name: str, name: str) -> str:
    """The runner that launched the job *unit_name*, as its record says (:func:`launch`),
    else the one :func:`backend` picks now: a changed override never hides a running job."""
    kept = read_json(_files(unit_name, name)[0])
    if kept.get("runner") in ("systemd", "detached"):
        return str(kept["runner"])
    return "detached" if "pid" in kept else backend()


def job_info(name: str) -> dict:
    """The job ``kchp-NAME``'s :data:`UNIT_PROPERTIES`, from whichever runner keeps it."""
    if runner_of(unit(name), name) == "systemd":
        return unit_info(name)
    return detached_info(unit(name), name)


def launch(unit_name: str, name: str, max_secs: int, body: list) -> None:
    """Start this file with *body* as the job *unit_name*, lasting at most *max_secs*."""
    proc_file, log_file, exit_file = _files(unit_name, name)
    os.makedirs(os.path.dirname(proc_file), exist_ok=True)
    for stale in (proc_file, exit_file):
        if os.path.exists(stale):
            os.remove(stale)
    if backend() == "systemd":
        write_json(proc_file, {"runner": "systemd"})
        systemd_run(unit_name, max_secs, body)
        return
    child_env = env()
    child_env[UNIT_ENV] = unit_name
    child_env[MAX_ENV] = str(int(max_secs))
    mark = child_env[job_stop.MARK_ENV] = hashlib.sha256(os.urandom(32)).hexdigest()[:32]
    # The child waits on *gate* (:func:`main`) until its record is written: a starter that
    # dies first, or a start it cannot read, leaves no job running without one.
    gate, opened = os.pipe()
    child_env[GATE_ENV] = str(gate)
    try:
        with open(log_file, "ab") as log:
            child = subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), *body],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=child_env,
                cwd=ROOT,
                start_new_session=True,
                close_fds=True,
                pass_fds=(gate,),
            )
    except OSError as exc:
        os.close(opened)
        raise JobError("job_not_started", "%s: %s" % (unit_name, exc.strerror or exc)) from None
    finally:
        os.close(gate)
    start = ""
    failed = "its start time cannot be read"
    try:
        seen = _proc_start(child.pid)  # not reaped yet, so its pid is still this child's
        if seen and seen[0]:
            failed = "its process record was not written"
            record = {"runner": "detached", "pid": child.pid, "start": seen[0], "mark": mark}
            write_json(proc_file, {**record, "started_at": time.time()})
            os.write(opened, b"1")
            start = seen[0]
    except OSError:
        pass
    finally:
        os.close(opened)  # without the ``1`` the child ends unrun
    if not start:
        # A job no later read could tell from a process that reuses its pid is not started.
        _signal_group(child.pid, signal.SIGKILL)
        raise JobError("job_not_started", "%s: %s" % (unit_name, failed))


#: Unit states a ``systemctl stop`` still has work in: the running ones and ``deactivating``.
STOPPABLE_STATES = RUNNING_STATES + ("deactivating",)


def _systemd_state(unit_name: str) -> str:
    """``systemctl is-active`` of *unit_name*, or ``down_failed`` when it gave no answer."""
    state = run(["systemctl", "--user", "is-active", unit_name], timeout=30).stdout.strip()
    if not state:
        raise JobError("down_failed", "systemctl could not say whether %s runs" % unit_name)
    return state


def stop_job(unit_name: str, name: str, *, if_active: bool = False) -> None:
    """Stop the job *unit_name* and every process in its session.

    With *if_active* (a ``down``) on systemd it raises ``down_failed`` when ``is-active``
    gives no answer, or when ``stop`` fails and the unit still reads as running or
    ``deactivating``: the ``down`` then keeps the name of a job that may still run.
    """
    if runner_of(unit_name, name) == "systemd":
        if if_active and _systemd_state(unit_name) not in STOPPABLE_STATES:
            return
        done = run(["systemctl", "--user", "stop", unit_name], timeout=60)
        if if_active and done.returncode != 0 and _systemd_state(unit_name) in STOPPABLE_STATES:
            raise JobError("down_failed", (done.stderr or done.stdout or "")[-TAIL:], quoted=True)
        return
    job_stop.stop_group(sys.modules[__name__], unit_name, name, if_active)


def _signal_group(pgid: int, sig: int) -> bool:
    """Send *sig* (0 only probes) to the group *pgid*; ``False`` once it has no member."""
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def reset_job(unit_name: str, name: str) -> None:
    """Forget a job that ended, so the next one of the name starts clean."""
    if runner_of(unit_name, name) == "systemd":
        run(["systemctl", "--user", "reset-failed", unit_name], timeout=30)
        return
    if _detached_pid(unit_name, name):
        return
    stop_job(unit_name, name)  # what the job left in its group, before its record goes
    for stale in (_files(unit_name, name)[0], _files(unit_name, name)[2]):
        if os.path.exists(stale):
            os.remove(stale)


def job_log(name: str, lines: int, timeout: float = 600) -> str:
    """The newest *lines* of the job ``kchp-NAME``'s own output."""
    if runner_of(unit(name), name) == "systemd":
        return journal(name, lines, timeout)
    try:
        with open(_files(unit(name), name)[1], encoding="utf-8", errors="replace") as fh:
            tail = fh.readlines()[-lines:]
    except OSError:
        return ""
    return "".join(tail)


def _ended(status: int) -> None:
    """Record a detached job's exit for :func:`detached_info`."""
    unit_name = os.environ.get(UNIT_ENV, "")
    if not unit_name.startswith("kchp-"):
        return
    name = unit_name[len("kchp-") :]
    if name.endswith(".token"):
        name = name[: -len(".token")]
    if not NAME_RE.match(name):
        return
    exit_file = _files(unit_name, name)[2]
    try:
        write_json(exit_file, {"status": status, "at": time.time(), "mono": time.monotonic()})
    except OSError:
        pass


# ── start: hand the work to the runner ──


def commit_list(listing: str, what: str) -> list:
    """The commits of *listing* (comma-separated, at most 8), or ``[]`` for ``-``."""
    if listing == "-":
        return []
    wanted = listing.split(",")
    if not 1 <= len(wanted) <= 8 or not all(COMMIT_RE.match(c) for c in wanted):
        raise JobError("invalid_argument", what)
    return wanted


def kept(commits: list, repo_url: str, deadline: float) -> list:
    """The commits of *commits* the clone of *repo_url* keeps (``refs/kchp/sent/<commit>``),
    every probe within *deadline* (``timed_out`` past it)."""
    git, repo = git_bin(), job_env.clone_dir(ROOT, repo_url)
    return [c for c in commits if mode_present(git, repo, c, _until(deadline, "probe", 60))]


def in_flight(commit: str, but: str) -> bool:
    """Whether a live job of another pod than *but* is bringing *commit* (``host_pod_job_probe``)."""
    return job_probe.in_flight(sys.modules[__name__], commit, but)


def claimed_missing(
    listing: str, repo_url: str, name: str = "", wait: float = 0.0, until: float = 0.0
) -> tuple:
    """``(gone, pending)``: the commits of *listing* the host does not keep (``host_pod_job_probe``)."""
    return job_probe.claimed_missing(sys.modules[__name__], listing, repo_url, name, wait, until)


#: A pod verb on a name whose pod is not pinned to this job's worktree: nothing was done.
NOT_OWN_POD = "not_this_apps_pod"
#: What every script names (``host_pod_scripts.script``): the gateway's host record it runs
#: for, and when the gateway built it, in milliseconds of the gateway's clock.
OWNER_ENV, SENT_ENV = "KCHP_OWNER", "KCHP_SENT"
#: Beside a pod's lock: the latest ``start`` or ``down`` of the name seen here (:func:`fence`).
#: It outlives the pod's folder, so a ``start`` the lane delivers after the ``down`` that
#: released the name cannot start a pod no record names; a clean takes it with the folder.
FENCE_LEAF = "pod-%s.sent"


def check_owner(name: str) -> None:
    """Refuse ``not_this_apps_pod`` when pod *name* here was started for another host
    record than the script names: two gateways (or two apps) on one account share names."""
    owner, held = os.environ.get(OWNER_ENV, ""), read_state(name).get("owner") or ""
    if owner and held and held != owner:
        raise JobError(NOT_OWN_POD, "a pod of that name was started for another host record")


def fence(name: str) -> None:
    """Refuse ``superseded`` a ``start`` or ``down`` of *name* sent before the latest one of
    the same record seen here, else record it. Called under :func:`name_lock`."""
    sent = os.environ.get(SENT_ENV, "")
    if not sent.isdigit():
        return
    # One entry per record: two gateways' clocks are never compared.
    owner, path = os.environ.get(OWNER_ENV, ""), os.path.join(ROOT, FENCE_LEAF % name)
    seen = read_json(path)
    last = seen.get(owner)
    if isinstance(last, int) and last >= int(sent):
        raise JobError("superseded", "a later up or down of this pod reached the host first")
    write_json(path, {**seen, owner: int(sent)})


def pinned_here(name: str, pod: dict) -> bool:
    """Whether *pod* (a ``pod status --json`` answer) is pinned to this job's worktree.

    The pod CLI prints the pin it reads under its own rules (``pin``, ``checkout``). A name
    the app reserved proves nothing: a first ``up`` that failed leaves the name and the
    worktree, while a pod of that name the owner runs is pinned to the owner's checkout.
    """
    tree = os.path.join(ROOT, "wt", name)
    checkout = pod.get("checkout")
    if pod.get("pin") != "pinned" or not isinstance(checkout, str) or not os.path.isdir(tree):
        return False
    try:
        return os.path.samefile(checkout, tree)
    except OSError:
        return False


def own_pod(bin_: str, name: str) -> dict:
    """``pod status --json`` of *name*, refused ``not_this_apps_pod`` unless it is this
    job's own pod (:func:`pinned_here`). For reads that report a pod (``status``,
    ``already_running``) only: a verb that acts on the pod runs through :func:`own_run`."""
    pod = pod_json([bin_, "pod", "status", name, "--json"], "status_failed")
    if not pinned_here(name, pod):
        raise NotOwnPod(str(pod.get("pin") or ""))
    return pod


class NotOwnPod(JobError):
    """The pod is not this job's: *pin* is the pin the pod CLI read (``absent`` …)."""

    def __init__(self, pin: str) -> None:
        super().__init__(NOT_OWN_POD, "the pod of that name is not pinned to this job's checkout")
        self.pin = pin


def guarded(bin_: str, verb: str, name: str, *rest: str) -> list:
    """``pod <verb> <name> <rest>`` that acts only on the pod pinned to this job's worktree.

    ``--expect-checkout`` makes the pod CLI compare the pin under the pod's name lock and
    run the verb inside that lock, so a pod of that name another checkout takes between a
    read and the act is never acted on. The one guard of every verb that acts by name.
    """
    return [bin_, "pod", verb, name, *rest, "--expect-checkout", os.path.join(ROOT, "wt", name)]


def own_run(
    bin_: str, verb: str, name: str, *rest: str, timeout: float = 120, input: str = ""
) -> "subprocess.CompletedProcess[str]":
    """:func:`guarded` run; its refusal raises :class:`NotOwnPod`."""
    extra = {"input": input} if input else {}
    done = run(guarded(bin_, verb, name, *rest), timeout=timeout, pod=True, **extra)
    if done.returncode != 0:
        doc = last_document(done.stdout)
        if doc.get("refused") == "expect_checkout":
            raise NotOwnPod(str(doc.get("pin") or ""))
    return done


def own_json(
    bin_: str, verb: str, name: str, *rest: str, code: str, timeout: float = 120, input: str = ""
) -> dict:
    """:func:`own_run`'s last document, or *code* when it printed none and failed."""
    done = own_run(bin_, verb, name, *rest, timeout=timeout, input=input)
    value = last_document(done.stdout)
    if not value and done.returncode != 0:
        raise JobError(code, (done.stderr or done.stdout or "")[-TAIL:], quoted=True)
    return value


def tree_head(tree: str) -> str:
    """The commit the worktree *tree* has checked out, or ``""`` when git cannot say."""
    git = shutil.which("git") or "git"
    done = run([git, "-C", tree, "rev-parse", "--verify", "HEAD^{commit}"], timeout=30)
    return done.stdout.strip() if done.returncode == 0 else ""


#: ``start``'s ``KEY``: the up waits for the pods' key (``host_pod_job_key``), or not.
KEY_FLAGS = ("key", "-")


def start(args: list) -> dict:
    """Start the job of an ``up``, alone with the pod's name (:func:`name_lock`).

    A refused ``start`` of a name that has nothing on the host leaves no lock file of it."""
    name = check(NAME_RE, args[0], "name")
    with name_lock(name):
        try:
            return _start(args)
        except JobError:
            if nothing_of(name):
                with contextlib.suppress(OSError):  # held: `file_lock` minds one that waits
                    os.remove(os.path.join(ROOT, LOCK_LEAF % name))
            raise


def _start(args: list) -> dict:
    name, commit, mode, port, size, digest, repo, claimed, branch, ask = args[:10]
    key = args[10] if len(args) > 10 else "-"
    if key not in KEY_FLAGS or (key == "key" and job_key is None):
        raise JobError("invalid_argument", "key")
    check(COMMIT_RE, commit, "commit")
    ref = bool(REF_RE.match(repo))
    if not ref:
        check(REPO_RE, repo, "repo")
    check(BRANCH_RE, branch, "branch")
    if mode not in ("bundle", "github") or int(port) < 0 or int(size) < 0:
        raise JobError("invalid_argument", "mode")
    if ref and int(port) <= 0:
        raise JobError("invalid_argument", "port")
    if mode == "bundle" and int(size):
        check(SHA_RE, digest, "sha256")
    asked = commit_list(ask, "ask")
    check_owner(name)
    fence(name)
    prepare()
    if unit_active(name):
        raise JobError("pod_busy", "an up of this pod is still running")
    # The git probes below and the wait for a pending base share one deadline.
    probes = time.monotonic() + PENDING_WAIT_SECS + 30
    live, head = job_up.serving(sys.modules[__name__], name)
    running = live if head == commit else {}
    if running:
        state = read_state(name)
        if (state.get("phase"), state.get("commit")) != ("up", commit):
            # A failed up of another commit left its phase: the pod that serves is this one.
            write_state(name, phase="up", commit=commit, error="", log_tail="")
        return {
            "phase": "up",
            "outcome": "already_running",
            "commit": commit,
            # This answer is the script's output, which the lane may keep where others
            # read it: only the fields the gateway uses, the rest stays on the forward.
            "pod": {
                k: running.get(k)
                for k in UP_POD_KEYS
                if k in running and (k != "sign_in" or running.get(k) in UP_SIGN_IN_MODES)
            },
            # This pod's own delivery (``key_state``) and whether the host still holds the
            # key (``key_saved``): a pod that booted signed out stays so while another
            # pod's key sits there, and a key withdrawn since signs nobody in.
            **_key_fields(read_state(name), ("key_state", "key_saved")),
        }
    previous = read_state(name)
    # The pod that serves is the one replaced, whatever an attempt since wrote.
    outcome = "rebuilding" if head or previous.get("phase") == "up" else "starting"
    answer: dict = {"outcome": outcome}
    if outcome == "rebuilding":
        answer["previous_commit"] = head or str(previous.get("commit") or "")
    if kept([commit], repo, probes):
        # The host keeps the commit from an earlier send: run it from there, no bundle.
        # An upstream on the stream (``ref``) still comes over the receiver's port.
        mode, port, size, digest, claimed = "github", port if ref else "0", "0", "-", "-"
        answer["mode"] = "present"
    else:
        better = kept([c for c in asked if c != commit], repo, probes)
        if better and mode == "bundle":
            raise JobError("bases_better", ",".join(better))
        if mode == "bundle" and not int(size):
            # A bundle the gateway cannot send only asks: nothing here makes it unneeded.
            raise JobError("not_kept", "")
        gone, pending = claimed_missing(claimed, repo, name, PENDING_WAIT_SECS, probes)
        if gone:
            raise JobError("bases_gone", ",".join(gone))
        if pending:
            raise JobError("bases_pending", ",".join(pending))
        if mode == "github":
            # The gateway's copy of the upstream's branch may be out of date: ask the upstream.
            tip = job_probe.upstream_lacks(sys.modules[__name__], repo, branch, commit, name)
            if tip:
                raise JobError("not_upstream", tip)
    if mode == "bundle" or ref:
        port_free(int(port))
    # A host with no pod driver at all (no ``kirocrew`` and no Python to bootstrap one)
    # refuses here, before the job makes a worktree that ``down`` could then not release.
    if not installed_kirocrew() and not bootstrap_python():
        raise JobError(
            "driver_unsupported", "no kirocrew and no Python %d.%d or newer here" % BOOTSTRAP_PYTHON
        )
    # A name with no worktree has run no ``pod up`` yet (:func:`stopping_bin`).
    first = not os.path.isdir(os.path.join(ROOT, "wt", name))
    reset_job(unit(name), name)
    if job_key is not None:
        job_key.reset(sys.modules[__name__], name)
    now = time.time()
    if first:
        write_state(name, pod_up_ran=False)
    write_state(
        name,
        phase="starting",
        commit=commit,
        error="",
        log_tail="",
        pod={},
        started_at=now,
        phase_at=now,
        **({"owner": os.environ[OWNER_ENV]} if os.environ.get(OWNER_ENV) else {}),
    )
    body = ["run", name, commit, mode, port, size, digest, repo, claimed, branch, key]
    try:
        launch(unit(name), name, JOB_MAX_SECS, body)
    except JobError as exc:
        if exc.code == "job_not_started":
            # Refused for certain: no job runs, so the state is the one before this start.
            write_json(
                os.path.join(pod_dir(name), "state.json"),
                {**previous, **({"pod_up_ran": False} if first else {}), "updated_at": now},
            )
        raise
    if mode != "bundle" and not ref:
        # Nothing to upload, so nothing to wait for: the job is started and ``status``
        # tells the rest (a rebuild's stop of its pod may take longer than this poll).
        answer["phase"] = "starting"
        return answer
    answer["phase"] = job_up.listening(sys.modules[__name__], name, port)
    return answer


# ── run: the unit's body ──


def left(deadline: float, phase: str) -> float:
    """Seconds *phase* has before *deadline*, or ``phase_timed_out``."""
    remaining = deadline - time.monotonic()
    if remaining <= 1:
        raise JobError("phase_timed_out", "%s took longer than %ds" % (phase, PHASE_SECS[phase]))
    return remaining


def port_free(port: int) -> None:
    """Refuse ``port_busy`` when *port* on the loopback is taken, before a receiver starts."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
    except OSError:
        raise JobError("port_busy", str(port)) from None
    finally:
        probe.close()


def receive(name: str, port: int, size: int, digest: str) -> str:
    """Take one stream of exactly *size* bytes whose SHA-256 is *digest*; return its path."""
    return receive_upstream(name, port, size, digest, "")[0]


def receive_upstream(name: str, port: int, size: int, digest: str, ref: str) -> tuple:
    """:func:`receive`, and with *ref* (:data:`REF_RE`) the stream starts with the upstream's
    URL on a line of its own, whose SHA-256 *ref* names, before the bundle (none when *size*
    is 0): ``(path or "", url)``. The URL is never in the script or the job's arguments."""
    target = os.path.join(pod_dir(name), "in.bundle")
    deadline = time.monotonic() + RECEIVE_SECS
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        try:
            srv.bind(("127.0.0.1", port))
        except OSError as exc:
            raise JobError("port_busy", "%d: %s" % (port, exc.strerror or exc)) from None
        srv.listen(4)
        write_state(name, phase="receiving")
        while time.monotonic() < deadline:
            srv.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                break
            with conn:
                conn.settimeout(60)
                url = _upstream_line(conn, ref) if ref else ""
                if ref and not url:
                    continue
                if (ref and not size) or take(conn, target, size, digest):
                    conn.sendall(b"ok\n")
                    return (target if size else "", url)
        raise JobError("no_bundle", "no bundle arrived within %d seconds" % RECEIVE_SECS)
    finally:
        srv.close()


def _upstream_line(conn: socket.socket, ref: str) -> str:
    """The URL line a stream starts with when its SHA-256 is *ref*, else ``""``."""
    got = b""
    try:
        while not got.endswith(b"\n") and len(got) <= 301:
            chunk = conn.recv(1)
            if not chunk:
                return ""
            got += chunk
    except OSError:
        return ""
    url = got[:-1].decode("ascii", "replace")
    proof = "sha256:" + hashlib.sha256(got[:-1]).hexdigest()
    return url if hmac.compare_digest(proof, ref) and REPO_RE.match(url) else ""


def take(conn: socket.socket, target: str, size: int, digest: str) -> bool:
    hasher = hashlib.sha256()
    got = 0
    part = target + ".part"
    try:
        with open(part, "wb") as fh:
            while got < size:
                chunk = conn.recv(min(1 << 16, size - got))
                if not chunk:
                    return False
                hasher.update(chunk)
                fh.write(chunk)
                got += len(chunk)
    except OSError:
        return False
    if hasher.hexdigest() != digest:
        return False
    os.replace(part, target)  # rename-ok: runs on the Linux host, stdlib only
    return True


#: The most of a bundle :func:`prerequisites` reads: its header ends at the first blank
#: line, long before this.
_BUNDLE_HEADER_MAX = 1 << 20


def prerequisites(bundle: str) -> list:
    """The commits a bundle needs, from its header (``-<sha> ...`` lines).

    Reads at most :data:`_BUNDLE_HEADER_MAX` bytes: the header is the bundle's first lines.
    """
    found = []
    with open(bundle, "rb") as fh:
        head = fh.read(_BUNDLE_HEADER_MAX)
    for raw in head.split(b"\n"):
        line = raw.decode("ascii", "replace")
        if not line:
            break
        if line.startswith("-") and COMMIT_RE.match(line[1:41]):
            found.append(line[1:41])
    return found


def fetch_reason(text: str) -> str:
    """Why a fetch failed, from git's output: ``cannot reach``, ``not allowed`` or ``""``."""
    if NOT_ALLOWED.search(text or ""):
        return "not allowed"
    if CANNOT_REACH.search(text or ""):
        return "cannot reach"
    return ""


def repo_lock(deadline: float, phase: str = "fetching"):
    """Hold the clone's lock (:data:`REPO_LOCK`), waiting for it until *deadline*.

    Pods share one clone. A job that fetches, keeps a commit or adds a worktree holds this
    lock, so two jobs never change the clone at once; one that cannot get it before its
    phase's deadline fails ``phase_timed_out``.
    """
    if phase == "down":
        return file_lock(REPO_LOCK, lambda: _until(deadline, "down"))
    return file_lock(REPO_LOCK, lambda: left(deadline, phase))


def name_lock(name: str, deadline: float = 0.0):
    """Hold pod *name* on this host: a ``down`` waits for it until *deadline*, and a
    ``start`` (no *deadline*) is refused ``pod_busy`` while another verb has it.

    The gateway can lose a ``start``'s answer while the ``start`` goes on here. A ``down``
    that did not wait for it would find nothing, and the pod would then run with its name
    given back. No job a ``start`` launches inherits the lock.
    """

    def wait() -> None:
        if not deadline:
            raise JobError("pod_busy", "an up or down of this pod is still running")
        _until(deadline, "down")

    return file_lock(LOCK_LEAF % name, wait)


def answers_lock(name: str, deadline: float, verb: str):
    """Hold the launch of pod *name*'s answer jobs (``host_pod_job_stop.answers_lock``)."""
    return job_stop.answers_lock(sys.modules[__name__], name, deadline, verb)


@contextlib.contextmanager
def file_lock(leaf: str, wait):
    """Hold the lock file *leaf* of :data:`ROOT`; while another holds it, *wait* is asked,
    and raises to end the caller's wait."""
    # Imported here: the host is POSIX, and a Windows import of this module (a test walking
    # the package) must not fail on a module only the host's run needs.
    import fcntl

    path = os.path.join(ROOT, leaf)
    handle = _lock_file(path)
    try:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                wait()
                time.sleep(0.2)
                continue
            with contextlib.suppress(FileNotFoundError):
                if os.path.samestat(os.fstat(handle.fileno()), os.stat(path)):
                    break
            # A down removed this file while it was waited for: the name's lock is a new one.
            handle.close()
            handle = _lock_file(path)
        yield
    finally:
        handle.close()


def _lock_file(path: str):
    """The lock file *path*, opened, or ``lock_failed`` (a full or unwritable folder)."""
    try:
        os.makedirs(ROOT, exist_ok=True)
        return open(path, "a+")  # owner-only-ok: a lock on the host, stdlib only; it holds no data
    except OSError as exc:
        raise JobError(
            "lock_failed",
            "the host pods folder's lock cannot be opened: %s"
            % (exc.strerror or type(exc).__name__),
        ) from None


def fetch(
    repo_url: str,
    commit: str,
    bundle: str,
    deadline: float,
    branch: str = "main",
    name: str = "",
) -> str:
    """Bring *commit* into the host's clone of *repo_url*, the checkout's upstream.

    The caller holds :func:`repo_lock` through the checkout that follows. The commit is
    fetched to this pod's own ref
    (``refs/kchp/in/<name>``) and read back from there, never from ``FETCH_HEAD``.

    The clone is partial (``--filter=blob:none``), as is a bundle from a partial-clone
    checkout (``cloud/host_pod_bundle.py`` leaves out the blobs that checkout lacks), so
    the checkout fetches what it needs from the upstream. git runs with this user's own
    config and credentials. A failure is ``fetch_failed``, its detail led by
    ``cannot reach`` or ``not allowed`` when git's output says which (:func:`fetch_reason`).
    """
    repo = job_env.clone_dir(ROOT, repo_url)
    git = git_bin()
    into = IN_REF + check(NAME_RE, name or "pod", "name")
    probe = lambda: min(60, left(deadline, "fetching"))  # noqa: E731

    def step(argv: list) -> str:
        try:
            return must(argv, "fetch_failed", timeout=min(600, left(deadline, "fetching")))
        except JobError as exc:
            reason = fetch_reason(exc.detail) if exc.code == "fetch_failed" else ""
            if not reason:
                raise
            raise JobError(
                "fetch_failed", "%s %s: %s" % (reason, host_of(repo_url), exc.detail), quoted=True
            )

    cloned = os.path.isdir(os.path.join(repo, ".git"))
    if cloned:
        # The clone is this upstream's alone; origin is its one URL (fetch uses the first).
        known = run([git, "-C", repo, "config", "--get-all", "remote.origin.url"], timeout=probe())
        if known.stdout.split() != [repo_url]:
            step([git, "-C", repo, "config", "--replace-all", "remote.origin.url", repo_url])
    if cloned and mode_present(git, repo, commit, probe()):
        # A commit an earlier bundle brought, its tip or an ancestor of it, needs nothing
        # fetched: origin may never have had it. It gets a ref of its own (:func:`keep`).
        keep(git, repo, commit, probe())
        return repo
    if not cloned:
        # Into an absent or empty folder only: git refuses one with something in it.
        os.makedirs(os.path.dirname(repo), exist_ok=True)
        clone = [git, "clone", "--filter=blob:none", "--no-checkout", "--origin", "origin"]
        step(clone + [repo_url, repo])
    elif not bundle:
        # The whole ref: a branch named like a refspec word (``tag``) is read as that word.
        step([git, "-C", repo, "fetch", "origin", "refs/heads/" + branch])
    if bundle:
        # A bundle's prerequisites are fetched by id, so its branch need not exist upstream.
        missing = [p for p in prerequisites(bundle) if not has_commit(git, repo, p, probe())]
        if missing:
            step([git, "-C", repo, "fetch", "origin", *missing])
        step([git, "-C", repo, "fetch", bundle, "+HEAD:" + into])
    else:
        step([git, "-C", repo, "fetch", "origin", "+%s:%s" % (commit, into)])
    head = step([git, "-C", repo, "rev-parse", "--verify", into + "^{commit}"]).strip()
    if head != commit:
        raise JobError("commit_mismatch", "the fetched head is not the commit asked for")
    keep(git, repo, commit, probe())
    return repo


def host_of(url: str) -> str:
    """The host an upstream *url* names, for a failure's detail."""
    rest = url.split("://", 1)[1] if "://" in url else url
    return rest.split("/", 1)[0].rsplit("@", 1)[-1].split(":", 1)[0]


def mode_present(git: str, repo: str, commit: str, timeout: float = 60) -> bool:
    """Whether the host's clone holds *commit* reachable from a commit sent before.

    Presence is reachability from a ``refs/kchp/sent/`` ref, as the gateway reads it
    (``host_pod_bundle`` answers ``present`` for a commit the sent tips contain), so an
    ancestor a bundle carried, a rollback's commit, is here too. A commit the clone lacks
    is not present, and is never asked of the promisor (:func:`has_commit`).
    """
    if not os.path.isdir(os.path.join(repo, ".git")) or not has_commit(git, repo, commit, timeout):
        return False
    argv = [git, "-C", repo, "for-each-ref", "--count=1", "--format=%(refname)", "--contains"]
    done = run(argv + [commit, SENT_REF], timeout=timeout)
    return done.returncode == 0 and done.stdout.strip().startswith(SENT_REF)


def has_commit(git: str, repo: str, commit: str, timeout: float) -> bool:
    """Whether the clone holds *commit* itself. ``--missing`` keeps git from fetching it
    from the promisor, so an unpublished commit's id never leaves the host."""
    argv = [git, "-C", repo, "rev-list", "--missing=print", "--no-walk", commit]
    done = run(argv, timeout=timeout)
    return done.returncode == 0 and done.stdout.strip() == commit


def keep(git: str, repo: str, commit: str, timeout: float = 60) -> None:
    """Keep *commit* reachable (``refs/kchp/sent/<commit>``) for later bundles cut against it."""
    run([git, "-C", repo, "update-ref", SENT_REF + commit, commit], timeout=timeout)


def checkout(repo: str, name: str, commit: str, deadline: float) -> str:
    """Check *commit* out at ``wt/<name>``, a worktree of *repo*. A folder there that is no
    worktree of the job's clones is never checked out over or deleted: ``checkout_failed``."""
    git = git_bin()
    tree = os.path.join(ROOT, "wt", name)
    wait = min(600, left(deadline, "fetching"))
    with contextlib.suppress(OSError):
        os.rmdir(tree)  # an empty folder holds nothing
    if os.path.lexists(tree):
        owner = job_env.worktree_clone(ROOT, tree)
        if not owner:
            raise JobError("checkout_failed", "the pod's worktree folder is not this job's")
        if owner != repo:  # a worktree of another upstream's clone, or of the shared one
            run([git, "-C", owner, "worktree", "remove", "--force", tree], timeout=wait)
            shutil.rmtree(tree, ignore_errors=True)
            if os.path.lexists(tree):  # git would act on a repository above what is left
                raise JobError("checkout_failed", "the pod's old worktree could not be removed")
    if os.path.isdir(tree):
        must(
            [git, "-C", tree, "checkout", "--force", "--detach", commit],
            "checkout_failed",
            timeout=wait,
        )
    else:
        os.makedirs(os.path.dirname(tree), exist_ok=True)
        must(
            [git, "-C", repo, "worktree", "add", "--force", "--detach", tree, commit],
            "checkout_failed",
            timeout=wait,
        )
    return tree


def _stopped(signum: int, _frame: object) -> None:
    if signum == getattr(signal, "SIGALRM", None):
        raise JobError("job_stopped", "the host job reached its deadline")
    who = "systemd" if backend() == "systemd" else "a down or the host"
    raise JobError("job_stopped", "%s stopped the host job (signal %d)" % (who, signum))


def run_job(args: list) -> dict:
    name, commit, mode, port, size, digest, repo_url, _claimed, branch, key = args
    check(NAME_RE, name, "name")
    check(COMMIT_RE, commit, "commit")
    ref = repo_url if REF_RE.match(repo_url) else ""
    if not ref:
        check(REPO_RE, repo_url, "repo")
    check(BRANCH_RE, branch, "branch")
    # systemd stops a unit with SIGTERM (its RuntimeMaxSec, a `down`, a manager that
    # ends); the job then still writes a final phase instead of leaving one that reads
    # as on its way up.
    signal.signal(signal.SIGTERM, _stopped)
    try:
        if ref:
            sized = int(size) if mode == "bundle" else 0
            bundle, repo_url = receive_upstream(name, int(port), sized, digest, ref)
        else:
            bundle = receive(name, int(port), int(size), digest) if mode == "bundle" else ""
        # The stop below is part of the fetching phase and its budget: a status read meanwhile
        # judges the rebuild by that budget, not by the receiving or starting one it has left.
        write_state(name, phase="fetching")
        deadline = time.monotonic() + PHASE_SECS["fetching"]
        if os.path.isdir(os.path.join(ROOT, "wt", name)):
            # A rebuild: this job's own pod stops first, with the driver its up chose, and
            # its checkout changes only once it reported stopped. A first up stops nothing:
            # a pod of that name the owner runs is the owner's, and `pod up` refuses a
            # checkout it does not pin. A worktree a failed first up left proves nothing:
            # `stop_own` acts only on the pod pinned to it.
            bin_ = stopping_bin(name)
            if bin_:
                stop_own(bin_, name)
                write_state(name, pod_up_ran=False)  # nothing runs until the next pod up
        with repo_lock(deadline):
            repo = fetch(repo_url, commit, bundle, deadline, branch, name)
            tree = checkout(repo, name, commit, deadline)
        write_state(name, phase="provisioning")
        deadline = time.monotonic() + PHASE_SECS["provisioning"]
        try:
            out = up_pod(name, tree, deadline, key=key == "key")
        except JobError as exc:
            if exc.code in ("timed_out", "job_stopped"):
                job_stop.roll_back(sys.modules[__name__], name)
            raise
        handle = last_document(out)
        handle.pop("token", None)
        registry = job_env.pod_env_dir(ROOT) if job_key is not None else ""
        write_state(name, phase="up", pod=handle, boot_id=boot_id(), pod_env_dir=registry)
        return {"phase": "up"}
    except JobError as exc:
        write_state(name, phase="failed", error="%s: %s" % (exc.code, exc.detail)[-TAIL:])
        raise


def up_pod(name: str, tree: str, deadline: float, *, key: bool = False) -> str:
    """``pod up`` with the driver this host can use (``host_pod_job_up``)."""
    return job_up.up_pod(sys.modules[__name__], name, tree, deadline, key=key)


# ── reads and the pod's own verbs ──


def pod_json(argv: list, code: str, timeout: float = 120) -> dict:
    done = run(argv, timeout=timeout, pod=True)
    value = last_document(done.stdout)
    if not value and done.returncode != 0:
        raise JobError(code, (done.stderr or done.stdout or "")[-TAIL:], quoted=True)
    return value


def liveness(name: str, state: dict) -> tuple:
    """``(state, alive)``: *state*, written as ``failed`` when its phase cannot go on.

    One :func:`unit_info` reading decides both, so a status answer never says a job
    is gone and its phase still running. A phase that is not ``up`` or ``failed`` is
    only true while the job's own process runs (:func:`job_alive`) and the phase is
    within its deadline; only ``starting`` may have no process yet, for
    :data:`GRACE_SECS`. A job whose process is gone (``SIGKILL``, an OOM kill, a manager
    that ended) becomes ``failed`` with ``job_gone`` in the same read, and its
    ``phase_at`` is when that process exited (:func:`ended_at`). A phase past
    :data:`PHASE_SECS` becomes ``phase_timed_out``, its ``phase_at`` when it was stopped.
    In both, the unit is stopped, so no process the job started runs on. A phase the job
    moved past meanwhile is left as the job wrote it.
    """
    info = job_info(name) if state else {}
    alive = job_alive(info)
    phase = state.get("phase", "")
    if phase not in LIVE_PHASES:
        return state, alive
    # Aged on the monotonic clock the job bounds itself by (``write_state``), so a wall-clock
    # step never ends a phase early; the wall clock for a state with no reading of this boot.
    mono = state.get("phase_mono")
    age = time.monotonic() - mono if isinstance(mono, float) else -1.0
    if age < 0:
        age = time.time() - float(state.get("phase_at") or state.get("updated_at") or 0)
    grace = job_key.cleanup_grace(sys.modules[__name__], phase) if job_key else 0.0
    if alive and age <= PHASE_SECS[phase] + grace:
        return state, alive
    if not alive and phase == "starting" and age <= GRACE_SECS:
        return state, alive
    return job_probe.judge(sys.modules[__name__], name, state, info, alive)


#: This boot's id (``host_pod_job_probe.boot_id``).
boot_id = job_probe.boot_id


def status(name: str) -> dict:
    state, alive = liveness(name, read_state(name))
    pod: dict = {}
    if state.get("phase") == "up" or os.path.isdir(os.path.join(ROOT, "wt", name)):
        try:
            pod = own_pod(pod_bin(name), name)
        except JobError as exc:
            # Another checkout's pod: nothing of it is told. No pod of the name at all (pin
            # ``absent``: one stopped by hand) is this pod down. A failed read is ``unknown``.
            pin = getattr(exc, "pin", "")
            mine = {"absent": {"status": "down"}, "unreadable": {"status": "unknown"}}
            pod = mine.get(pin, {}) if exc.code == NOT_OWN_POD else {"status": "unknown"}
    state = job_probe.gone_since_up(sys.modules[__name__], name, state, pod)
    return {
        "phase": state.get("phase", ""),
        "commit": state.get("commit", ""),
        "error": state.get("error", ""),
        "log_tail": state.get("log_tail", ""),
        "phase_since": float(state.get("phase_at") or state.get("updated_at") or 0),
        "updated_at": float(state.get("updated_at") or 0),
        "job_running": alive,
        "pod": {k: pod.get(k) for k in POD_KEYS if k in pod},
        **_key_fields(state, ()),
    }


def restart(name: str) -> dict:
    """Restart the pod, then wait for health 200 as ``up`` does; on macOS the plist the
    restart writes boots the pod's own driver (``host_pod_job_up._pin_boot``)."""
    prepare()
    bin_ = pod_bin(name)
    job_up._pin_boot(sys.modules[__name__], bin_)
    handle = own_json(bin_, "restart", name, "--json", code="restart_failed", timeout=300)
    seen: dict = {}
    deadline = time.monotonic() + HEALTH_WAIT_SECS
    while True:
        seen = pod_json([bin_, "pod", "status", name, "--json"], "status_failed")
        if seen.get("health") == 200 or time.monotonic() > deadline:
            break
        time.sleep(2)
    # The last read is the latest word on the pod: one gone since the restart reads so, and
    # a read that said nothing is ``unknown``, never the restart's own ``up``.
    pod = {"status": seen.get("status") or "unknown", "health": seen.get("health", 0)}
    if "port" in seen or "port" in handle:
        pod["port"] = seen.get("port", handle.get("port"))
    return {"pod": pod}


def logs(name: str, lines: int) -> dict:
    """The pod's own log and the job's, each its newest lines, all within
    :data:`ANSWER_WORK_SECS` (less the reply's own seconds)."""
    if not 1 <= lines <= 500:
        raise JobError("invalid_argument", "lines")
    deadline = time.monotonic() + ANSWER_WORK_SECS - 10
    bin_ = stopping_bin(name)
    job_lines = job_log(name, lines, timeout=30)[-6000:]
    if not bin_:  # no pod up ran, so the job's own log is all there is
        return {"pod_log": "", "job_log": job_lines}
    try:
        doc = own_json(
            bin_,
            "logs",
            name,
            "-n",
            str(lines),
            "--json",
            code="logs_failed",
            timeout=min(90, _until(deadline, "logs")),
        )
        pod_log = doc.get("log")
        if not isinstance(pod_log, str) or not pod_log.strip():
            # Not every host build prints the JSON form's log; the text form prints the same.
            wait = min(60, _until(deadline, "logs"))
            done = own_run(bin_, "logs", name, "-n", str(lines), timeout=wait)
            pod_log = done.stdout if done.returncode == 0 else ""
    except NotOwnPod as exc:
        if exc.pin != "absent":
            raise
        # The job ran and no pod was pinned (a first fetch that failed): its own log is
        # still the app's, and no pod log is read.
        return {"pod_log": "", "job_log": job_lines}
    return {"pod_log": pod_log[-14000:], "job_log": job_lines}


def api(name: str, method: str, path: str) -> dict:
    if method not in ("GET", "HEAD"):
        raise JobError("write_not_allowed", "method")
    check(PATH_RE, path, "path")
    # GET for either read: a handler a GET route serves may take HEAD as its write. A query
    # goes on the pod CLI's standard input, never its arguments, which any local user reads.
    asked = ("-", "--path-stdin") if "?" in path else (path,)
    fed = path + "\n" if "?" in path else ""
    try:
        answer = own_json(
            pod_bin(name), "api", name, "GET", *asked, code="api_failed", timeout=90, input=fed
        )
    except JobError as exc:
        if fed and exc.code == "api_failed" and "--path-stdin" in exc.detail:
            raise JobError(
                "api_failed", "the Kiro Crew on this host is too old to take a query; update it"
            ) from None
        raise
    body = answer.get("body")
    # A HEAD keeps its status and drops its body here, before the size check.
    text = (
        ""
        if body is None or method == "HEAD"
        else body if isinstance(body, str) else json.dumps(body)
    )
    status_code = answer.get("status")
    reply = {"status": status_code if isinstance(status_code, int) else 0, "body": text}
    # The answer crosses the forward, not a Run Command's output: the API's own limit.
    if len(json.dumps({"ok": True, **reply})) > API_ANSWER_CHARS:
        raise JobError("answer_too_large", "the answer is over %d characters" % API_ANSWER_CHARS)
    return reply


def stop_own(bin_: str, name: str, timeout: float = 300) -> dict:
    """``pod down`` of *name* only while its checkout pin is this job's worktree.

    ``--expect-checkout`` makes the pod CLI refuse, under its own name lock and before
    anything stops, a pod pinned anywhere else: an owner's pod of the same name is never
    stopped, even when a failed first ``up`` left this job's worktree behind. A refusal
    because no pod of that name is pinned at all (``pin`` ``absent``) means nothing of
    this job's runs, and reads as stopped. Anything else raises ``down_failed``, so the
    caller keeps the checkout, the state and the name.
    """
    done = run(guarded(bin_, "down", name, "--json"), timeout=timeout, pod=True)
    result = last_document(done.stdout)
    if done.returncode == 0 and result.get("outcome") in ("stopped", "reclaimed"):
        # A nonzero exit is no stop, whatever the document says.
        return result
    if result.get("refused") == "expect_checkout" and result.get("pin") == "absent":
        return {"outcome": "stopped", "error": ""}
    detail = result.get("error") or done.stderr or "pod down did not report stopped or reclaimed"
    checkout = result.get("checkout")
    if result.get("refused") == "expect_checkout" and result.get("pin") == "pinned":
        mine = os.path.realpath(os.path.join(ROOT, "wt")) + os.sep
        if isinstance(checkout, str) and checkout:
            if not os.path.realpath(checkout).startswith(mine):
                raise PinnedElsewhere(str(detail)[-TAIL:])
    raise JobError("down_failed", str(detail)[-TAIL:], quoted=True)


class PinnedElsewhere(JobError):
    """:func:`stop_own` refused: the pod of that name is pinned to a checkout outside this
    job's worktrees (the owner's own), so nothing of this job runs under the name."""

    def __init__(self, detail: str) -> None:
        super().__init__("down_failed", detail, quoted=True)


#: The most one ``down`` takes on the host, its wait for the clone's lock included. The
#: gateway waits longer (``host_pods_sdk.DOWN_WAIT_SECS``; a test pins it), so a ``down``
#: never goes on to remove files after the gateway gave up and an ``up`` of the same
#: name started again.
DOWN_SECS = 540


#: The outcome of a ``down`` that found nothing of the pod and no driver to ask.
NOTHING_FOUND = "nothing_found"
#: Where a ``down`` puts the worktree it is removing, inside the pod's own folder.
LEAVING_LEAF = "leaving-wt"


def _until(deadline: float, verb: str, most: float = 0.0) -> float:
    """Seconds *verb* has before *deadline*, at *most* when given, or ``<verb>_failed`` once
    it has none (``timed_out`` for a ``probe``)."""
    remaining = deadline - time.monotonic()
    if remaining <= 1:
        code = "timed_out" if verb == "probe" else "%s_failed" % verb
        raise JobError(code, "%s ran out of its seconds" % verb)
    return min(remaining, most) if most else remaining


def down(name: str) -> dict:
    """Stop pod *name* and its jobs, and remove its worktree and folder.

    All of it ends within :data:`DOWN_SECS`, or ``down_failed`` with the name kept. It holds
    the name (:func:`name_lock`), so no ``start`` of the pod runs beside it.
    """
    deadline = time.monotonic() + DOWN_SECS
    with name_lock(name, deadline):
        return _down(name, deadline)


def _down(name: str, deadline: float) -> dict:
    check_owner(name)
    # Recorded before anything stops: a ``start`` sent before this ``down`` and delivered
    # after it is refused, even when this ``down`` fails later.
    fence(name)
    for each in (unit(name), token_unit(name)):
        stop_job(each, name, if_active=True)
        reset_job(each, name)
    # The checkout-guarded stop runs even when the worktree is gone: the pod CLI then
    # compares the pin with the path, so a pod still pinned to this job's (removed)
    # checkout is stopped, not left running while its name is released. A job whose
    # record says no ``pod up`` ran has no pod to stop (:func:`stopping_bin`).
    result = {"outcome": "stopped"}
    try:
        bin_ = stopping_bin(name)
    except JobError:
        # No driver, and nothing of the name: its ``start`` never came (the connection failed
        # first), or its folder was deleted by hand. The name goes, but no stop is claimed.
        # The record stands for the folder, since a read of the pod makes one, and a
        # ``start`` writes it before it launches. The pod's own pin (its env file) counts too.
        if not nothing_of(name):
            raise
        bin_, result = "", {"outcome": NOTHING_FOUND}
    stopping = min(300.0, _until(deadline, "down"))
    if bin_:
        try:
            result = stop_own(bin_, name, stopping)
        except PinnedElsewhere:
            # The owner's own pod of that name: this job's first ``pod up`` was refused, so
            # nothing of it runs. Its worktree and folder go, and that pod stays.
            result = {"outcome": "stopped"}
    git = job_env.which("git", ROOT) or "git"
    tree = os.path.join(ROOT, "wt", name)
    # Every step has what is left of the down's seconds, and each must be seen done: a
    # down that left the worktree, the pod's ref or its folder keeps the name.
    mod = sys.modules[__name__]
    with repo_lock(deadline, "down"), answers_lock(name, deadline, "down"):
        for each in job_stop.answer_units(mod, name):  # none starts while this is held
            stop_job(each, name, if_active=True)
        # Only a worktree of the job's own clones is removed (``job_env.worktree_clone``). It
        # leaves its place in one step: a removal cut short then never leaves a folder there
        # that a later verb cannot tell is the job's.
        leaving = os.path.join(pod_dir(name), LEAVING_LEAF)
        job_stop.remove(mod, leaving, deadline)
        if os.path.isdir(tree) and job_env.worktree_clone(ROOT, tree):
            try:
                os.makedirs(pod_dir(name), exist_ok=True)
                os.replace(tree, leaving)
            except OSError as exc:
                raise JobError("down_failed", "the worktree: %s" % exc.strerror) from None
            job_stop.remove(mod, leaving, deadline)
        for repo in job_env.clones(ROOT):
            for argv in (["worktree", "prune"], ["update-ref", "-d", IN_REF + name]):
                must([git, "-C", repo, *argv], "down_failed", timeout=_until(deadline, "down"))
        job_stop.remove(mod, pod_dir(name), deadline)
    for leaf in (LOCK_LEAF, job_stop.ANSWERS_LEAF):
        with contextlib.suppress(OSError):  # still held: `file_lock` minds one that waits for it
            os.remove(os.path.join(ROOT, leaf % name))
    return {"outcome": result.get("outcome", ""), "error": result.get("error", "") or ""}


# ── the pod's sign-in token and the reads' answers, over the forward only (``host_pod_job_token``) ──


#: The reads whose answer can hold the pod's own text (an API body, a log, a failure's
#: detail): :func:`answer` hands it over a forward, never in a script's output, which the
#: lane may keep where others read it (the built-in lane does, in the command history).
ANSWERS = ("status", "logs", "api")


def handout(name: str, port: str, digest: str) -> dict:
    """Start ``serve`` holding the pod's token, and wait until it listens (``host_pod_job_token``)."""
    return job_token.handout(sys.modules[__name__], name, port, digest)


def answer(name: str, port: str, digest: str, asked: str) -> dict:
    """Start ``serve`` holding the read *asked*, and wait until it listens (``host_pod_job_token``)."""
    return job_token.answer(sys.modules[__name__], name, port, digest, asked)


def _marker(name: str, asked: str, port: "str | int") -> str:
    return job_token._marker(sys.modules[__name__], name, asked, port)


def serve(name: str, port: int, digest: str, *asked: str) -> dict:
    return job_token.serve(sys.modules[__name__], name, port, digest, *asked)


def dispatch(verb: str, args: list) -> dict:
    if verb == "start":
        return start(args)
    if verb == "probe":
        return probe(args[0] if args else "")
    if verb == "run":
        return run_job(args)
    if verb == "key_remove" and job_key is not None:
        return job_key.remove(sys.modules[__name__])
    name = check(NAME_RE, args[0] if args else "", "name")
    if verb not in ("down", "serve"):  # ``down`` checks under the name's lock
        check_owner(name)
    if verb == "key" and job_key is not None:
        return job_key.deliver(sys.modules[__name__], name, args[1])
    if verb == "status":
        return status(name)
    if verb == "down":
        return down(name)
    if verb == "restart":
        return restart(name)
    if verb == "logs":
        return logs(name, int(args[1]))
    if verb == "api":
        return api(name, args[1], args[2])
    if verb == "url":
        doc = own_json(pod_bin(name), "url", name, "--json", code="url_failed", timeout=URL_SECS)
        return {"port": int(doc.get("port") or 0), "status": str(doc.get("status") or "")}
    if verb == "handout":
        return handout(name, args[1], args[2])
    if verb == "answer":
        return answer(name, args[1], args[2], args[3])
    if verb == "serve":
        check(SHA_RE, args[2], "digest")
        if len(args) not in (3, 4) or (len(args) == 4 and args[3] not in ANSWERS):
            raise JobError("invalid_argument", "serve")
        return serve(name, int(args[1]), args[2], *args[3:4])
    raise JobError("unknown_verb", verb)


def main(argv: list) -> int:
    if not argv:
        emit({"ok": False, "code": "unknown_verb", "detail": ""})
        return 2
    gate = os.environ.pop(GATE_ENV, "")
    if gate.isdigit():
        with os.fdopen(int(gate), "rb") as fh:
            if fh.read(1) != b"1":
                return 1  # no record of this process was written: it must not run
    status = 1
    limit = os.environ.get(MAX_ENV, "")
    if os.environ.get(UNIT_ENV) and limit.isdigit() and hasattr(signal, "SIGALRM"):
        # A detached job has no systemd to stop it: it stops itself at its deadline.
        signal.signal(signal.SIGALRM, _stopped)
        signal.alarm(int(limit))
    try:
        try:
            payload = dispatch(argv[0], argv[1:])
        except JobError as exc:
            # A detail quoting a command's output stays off the script's output, which the
            # lane may keep where others read it.
            detail = "" if exc.quoted else exc.detail[-TAIL:]
            emit({"ok": False, "code": exc.code, "detail": detail})
            return 1
        except (ValueError, IndexError) as exc:
            status = 2
            emit({"ok": False, "code": "invalid_argument", "detail": type(exc).__name__})
            return 2
        payload["ok"] = True
        emit(payload)
        status = 0
        return 0
    finally:
        _ended(status)
        job_stop.end_own_group(sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
