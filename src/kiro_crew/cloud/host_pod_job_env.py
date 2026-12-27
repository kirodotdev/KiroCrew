"""Where the host job finds a host's tools: the fixed PATH and the user's login PATH.

``cloud/host_pod_scripts.py`` writes this file beside ``cloud/host_pod_job.py`` in one
folder per version on the host, and the job imports it from there. Like the job it is
stdlib only, runs on Python 3.7 or later, and is never imported by the gateway outside
tests.

A script reaches the host through a non-login shell, so its ``PATH`` is the fixed one
every script exports (:data:`BASE_DIRS`). A per-user version manager often puts a newer
Python or Node.js on the user's login ``PATH`` alone, where that search never looks. So
the job also reads the login ``PATH`` (:func:`read_login_path`: the user's login shell
printing its ``PATH``, with no terminal, within :data:`LOGIN_SECS`) and looks for each
tool on both (:func:`which_all`), fixed ``PATH`` first. The preflight reads it afresh
(:func:`refresh`) and keeps it in the host pods folder (:data:`CACHE_NAME`), which every
later verb reads instead of starting the shell again; a job hands it to the jobs it starts
(:data:`LOGIN_PATH_ENV`). Node.js is the newest one found, the first of version
:data:`NODE_MIN` or later winning (:func:`best_node`), and its folder leads the ``PATH``
the job's children get (:func:`path_value`).

On an attached host (:data:`CONFINE_ENV`, set by that lane's transport) everything a pod
writes stays in the host pods folder: :func:`confined` points the pod CLI's ``HOME``-relative
places (its own home and pods folder, the package managers' caches, the XDG folders, and
``HOME`` itself when the pod runs detached) into that folder, and drops any sign-in the job
inherited. A systemd user unit, when lingering allows one, is the one thing outside it:
:data:`POD_UNIT_PREFIX` names it, and the cleaning detach removes it with the folder.

It also says how the job runs a command (:func:`run_bounded`: standard error kept to its
newest :data:`ERR_KEEP` bytes) and its own ``git`` (:func:`git_env`), and where its clones
are: one per upstream (:func:`clone_dir`), each worktree belonging to one of them
(:func:`worktree_clone`).
"""

from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import os
import re
import subprocess
import threading
import time

#: The ``PATH`` every script exports, ``~`` for this user's home.
BASE_DIRS = ("~/.local/bin", "/usr/local/bin", "/usr/bin", "/bin")
#: Seconds the login shell has to print its ``PATH``.
LOGIN_SECS = 10
#: Set by a job for the jobs it starts: the login ``PATH`` it read (may be empty).
LOGIN_PATH_ENV = "KCHP_LOGIN_PATH"
#: The line the login shell prints its ``PATH`` on.
_MARK = "KCHP-PATH:"
#: The most characters of the login shell's output read.
_MAX_OUTPUT = 65536
#: Where each tool was found: on the fixed ``PATH``, on the login ``PATH`` alone, or not.
NON_LOGIN = "non_login"
LOGIN = "login"
#: The file in the host pods folder that keeps the login ``PATH`` the last preflight read.
CACHE_NAME = "login-path.json"
#: The oldest Node.js a pod builds its dashboard with: the gateway's own floor
#: (``constants.MIN_NODE_VERSION``), written out because this file is stdlib only.
NODE_MIN = (22, 12, 0)
#: The oldest Git the job's partial clone and ``fetch --stdin`` work with
#: (``hosts_attach.MIN_GIT``), written out for the same reason.
GIT_MIN = (2, 25, 0)

#: Set by the attach lane's transport: the pod writes nothing outside the host pods folder.
CONFINE_ENV = "KCHP_CONFINE"
SUDO_ENV = "KCHP_SUDO"
ATTACH_CONTROLS = {CONFINE_ENV: "1", SUDO_ENV: "no"}
#: A non-default registry, so drivers pin it into both systemd units and launchd plists
#: even when a service manager starts the pod with a different HOME from the CLI's.
POD_ENV_PARTS = ("crew", "pods")
#: The pod CLI's unit prefix on such a host, so its unit files are ours alone.
POD_UNIT_PREFIX = "kchp-pod"
#: The sign-ins a pod there must not inherit from the job's environment.
SIGN_IN_ENV = ("KIRO_API_KEY", "POD_KIRO_API_KEY")

#: What this process read: the login dirs (``"dirs"``) and the chosen ``node``, once each.
_READ: dict = {}


def base_dirs() -> list:
    return [os.path.expanduser(d) for d in BASE_DIRS]


def _shell() -> str:
    """The user's login shell: ``$SHELL`` when it is an absolute executable, else ``/bin/sh``."""
    shell = os.environ.get("SHELL", "")
    if not shell:
        try:
            import pwd

            shell = pwd.getpwuid(os.getuid()).pw_shell
        except (ImportError, KeyError, OSError):
            shell = ""
    if os.path.isabs(shell) and os.access(shell, os.X_OK):
        return shell
    return "/bin/sh"


def _dirs(value: str) -> list:
    """The absolute folders of a ``PATH`` *value* that exist, each once, in order."""
    found: list = []
    for part in value.split(os.pathsep):
        if os.path.isabs(part) and os.path.isdir(part) and part not in found:
            found.append(part)
    return found


def read_login_path() -> str:
    """The user's login shell's ``PATH``, or ``""`` when it cannot say in time.

    The shell runs with no terminal (standard input is the null device, in a session of
    its own) and starts from the fixed ``PATH``, so what it prints is what its profile adds.
    """
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(base_dirs())
    try:
        done = subprocess.run(
            [_shell(), "-l", "-c", 'printf "%s%s\\n" "' + _MARK + '" "$PATH"'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LOGIN_SECS,
            env=env,
            cwd=os.path.expanduser("~"),
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = [ln for ln in done.stdout[-_MAX_OUTPUT:].splitlines() if ln.startswith(_MARK)]
    return lines[-1][len(_MARK) :] if lines else ""


def _cached(folder: str) -> "str | None":
    try:
        with open(os.path.join(folder, CACHE_NAME), encoding="utf-8") as fh:
            value = json.loads(fh.read(_MAX_OUTPUT))
    except (OSError, ValueError):
        return None
    path = value.get("path") if isinstance(value, dict) else None
    return path if isinstance(path, str) else None


def _keep(folder: str, value: str) -> None:
    try:
        os.makedirs(folder, exist_ok=True)
        tmp = os.path.join(folder, CACHE_NAME + ".%d" % os.getpid())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"path": value}, fh)
        os.replace(tmp, os.path.join(folder, CACHE_NAME))  # rename-ok: on the host, stdlib only
    except OSError:
        pass


def login_dirs(folder: str = "") -> list:
    """The folders of the login ``PATH`` that the fixed ``PATH`` lacks, read once a process.

    From the job that started this one (:data:`LOGIN_PATH_ENV`), else what the last
    preflight kept in *folder*, else the login shell (kept in *folder* for the next verb).
    """
    if "dirs" not in _READ:
        value = os.environ.get(LOGIN_PATH_ENV)
        if value is None and folder:
            value = _cached(folder)
        if value is None:
            value = read_login_path()
            if folder:
                _keep(folder, value)
        base = base_dirs()
        _READ["dirs"] = [d for d in _dirs(value) if d not in base]
    return list(_READ["dirs"])


def refresh(folder: str) -> list:
    """Read the login ``PATH`` afresh and keep it in *folder*: the preflight's read."""
    _READ.clear()
    value = read_login_path()
    _keep(folder, value)
    base = base_dirs()
    _READ["dirs"] = [d for d in _dirs(value) if d not in base]
    return list(_READ["dirs"])


def _version(path: str) -> tuple:
    """The version ``--version`` prints (``v22.12.0``, ``git version 2.39.2``), as
    ``(major, minor, patch)``, or ``(-1,)``."""
    try:
        done = subprocess.run(
            [path, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return (-1,)
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", done.stdout or "")
    if done.returncode != 0 or not found:
        return (-1,)
    return tuple(int(part) for part in found.groups())


def best_node(folder: str = "") -> str:
    """The Node.js a pod uses: the first of :data:`NODE_MIN` or later, else the newest.

    Read once a process; ``""`` when neither ``PATH`` has one.
    """
    if "node" not in _READ:
        chosen, best = "", (-1,)
        for path in which_all("node", folder) + manager_nodes():
            version = _version(path)
            if version >= NODE_MIN:
                chosen = path
                break
            if version > best:
                chosen, best = path, version
        _READ["node"] = chosen
    return str(_READ["node"])


def best_git(folder: str = "") -> str:
    """The Git the job runs: the first of :data:`GIT_MIN` or later, else the first found.

    Read once a process, as :func:`best_node` is; ``""`` when neither ``PATH`` has one.
    """
    if "git" not in _READ:
        found = which_all("git", folder)
        fit = [path for path in found if _version(path) >= GIT_MIN][:1]
        _READ["git"] = (fit or found or [""])[0]
    return str(_READ["git"])


#: Where a version manager keeps its Node.js builds, which neither ``PATH`` may name; the
#: pod's provisioner looks there too (``env.node_bin_dirs``), so Check does as well.
MANAGER_NODE_GLOBS = (
    "~/.nvm/versions/node/*/bin/node",
    "~/.local/share/fnm/node-versions/*/installation/bin/node",
    "~/.local/share/mise/installs/node/*/bin/node",
    "~/.asdf/installs/nodejs/*/bin/node",
    "~/.volta/bin/node",
)


def manager_nodes() -> list:
    """Every executable ``node`` of :data:`MANAGER_NODE_GLOBS`, after both ``PATH`` ones."""
    found: list = []
    for pattern in MANAGER_NODE_GLOBS:
        for path in sorted(glob.glob(os.path.expanduser(pattern)), reverse=True):
            if os.access(path, os.X_OK) and path not in found:
                found.append(path)
    return found


def search_dirs(folder: str = "") -> list:
    """Every folder a tool is looked for in: the fixed ``PATH``, then the login one."""
    return base_dirs() + login_dirs(folder)


def origin(path: str, folder: str = "") -> str:
    """Which ``PATH`` *path* was found on: :data:`NON_LOGIN`, :data:`LOGIN` or ``""``."""
    if not path:
        return ""
    if os.path.dirname(path) in base_dirs():
        return NON_LOGIN
    return LOGIN if os.path.dirname(path) in login_dirs(folder) else ""


def which_all(name: str, folder: str = "") -> list:
    """Every executable *name* on :func:`search_dirs`, fixed ``PATH`` first."""
    found = []
    for each in search_dirs(folder):
        path = os.path.join(each, name)
        if os.path.isfile(path) and os.access(path, os.X_OK) and path not in found:
            found.append(path)
    return found


def which(name: str, folder: str = "") -> str:
    """The first of :func:`which_all`, or ``""``."""
    found = which_all(name, folder)
    return found[0] if found else ""


def path_value(folder: str = "") -> str:
    """The ``PATH`` the job's children get: the chosen Node.js's folder, then the rest."""
    node = best_node(folder)
    ordered: list = []
    for each in [os.path.dirname(node)] + search_dirs(folder):
        if each and each not in ordered:
            ordered.append(each)
    return os.pathsep.join(ordered)


def unit_controls() -> list:
    """Only the attachment controls, not the login's environment, enter a transient job."""
    return ["--setenv=%s=%s" % (k, os.environ[k]) for k in ATTACH_CONTROLS if k in os.environ]


def pod_env_dir(folder: str) -> str:
    return os.path.join(folder, *POD_ENV_PARTS)


def confined(env: dict, folder: str, runner: str) -> dict:
    """*env* for a pod verb: unchanged, or on an attached host, every place inside *folder*.

    ``HOME`` itself moves too unless the pod runs as a systemd unit (*runner*), whose file
    systemd reads from the user's own home.
    """
    if os.environ.get(CONFINE_ENV) != "1":
        return env
    out = {k: v for k, v in env.items() if k not in SIGN_IN_ENV}
    places = {
        "KIROCREW_HOME": os.path.join(folder, "crew"),
        "KIROCREW_POD_ROOT": os.path.join(folder, "pod-homes"),
        "XDG_CACHE_HOME": os.path.join(folder, "xdg", "cache"),
        "XDG_CONFIG_HOME": os.path.join(folder, "xdg", "config"),
        "XDG_DATA_HOME": os.path.join(folder, "xdg", "data"),
        "XDG_STATE_HOME": os.path.join(folder, "xdg", "state"),
        "npm_config_cache": os.path.join(folder, "cache", "npm"),
        "PIP_CACHE_DIR": os.path.join(folder, "cache", "pip"),
    }
    if runner != "systemd":
        places["HOME"] = os.path.join(folder, "home")
    for path in places.values():
        os.makedirs(path, exist_ok=True)
    out.update(places)
    out["KIROCREW_POD_ENV_DIR"] = pod_env_dir(folder)
    out["KIROCREW_POD_UNIT_PREFIX"] = POD_UNIT_PREFIX
    return out


def handed_env(folder: str = "") -> dict:
    """What a job puts in the environment of a job it starts, so that one reads nothing again."""
    return {LOGIN_PATH_ENV: os.pathsep.join(login_dirs(folder))}


__all__ = [
    "BASE_DIRS",
    "GIT_MIN",
    "CACHE_NAME",
    "CLONES",
    "CONFINE_ENV",
    "ERR_KEEP",
    "LOGIN",
    "LOGIN_PATH_ENV",
    "LOGIN_SECS",
    "NODE_MIN",
    "NON_LOGIN",
    "POD_UNIT_PREFIX",
    "SIGN_IN_ENV",
    "base_dirs",
    "best_git",
    "best_node",
    "clone_dir",
    "clones",
    "confined",
    "git_env",
    "handed_env",
    "login_dirs",
    "origin",
    "path_value",
    "read_login_path",
    "refresh",
    "run_bounded",
    "search_dirs",
    "which",
    "which_all",
    "worktree_clone",
]


def launcher_python(launcher: str) -> str:
    """The Python a ``kirocrew`` launcher runs: its ``#!`` line, else one beside it."""
    real = os.path.realpath(launcher)
    try:
        with open(real, "rb") as fh:
            first = fh.readline(512).decode("utf-8", "replace").strip()
    except OSError:
        first = ""
    if first.startswith("#!"):
        head = first[2:].strip().split(" ")[0]
        if os.path.basename(head).startswith("python") and os.access(head, os.X_OK):
            return head
    for name in ("python3", "python"):
        beside = os.path.join(os.path.dirname(real), name)
        if os.access(beside, os.X_OK):
            return beside
    return ""


def linger_now() -> bool:
    """Whether lingering is on for this user, read with no ``PATH`` of the job's own."""
    try:
        who = subprocess.run(
            ["id", "-un"], capture_output=True, text=True, encoding="utf-8", timeout=30
        ).stdout.strip()
        done = subprocess.run(
            ["loginctl", "show-user", who, "-p", "Linger"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout.strip() == "Linger=yes"


def project_hash(tree: str) -> str:
    """A bootstrap's install mark: the SHA-256 of *tree*'s ``pyproject.toml`` followed by its
    ``setup.cfg`` (where the dependencies are declared) when it has one, or ``""``."""
    digest = hashlib.sha256()
    try:
        with open(os.path.join(tree, "pyproject.toml"), "rb") as fh:
            digest.update(fh.read())
        if os.path.exists(os.path.join(tree, "setup.cfg")):
            with open(os.path.join(tree, "setup.cfg"), "rb") as fh:
                digest.update(b"\0setup.cfg\0" + fh.read())
    except OSError:
        return ""
    return digest.hexdigest()


def read_mark(path: str) -> str:
    """The first 128 characters of the mark file *path*, or ``""``."""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read(128).strip()
    except OSError:
        return ""


# ── how the job runs a command, and its own git ──

#: The most bytes of a command's standard error the job keeps, its newest: a trace the host
#: user turned on (``GIT_TRACE_PACKFILE`` writes a whole pack there) is never held whole.
ERR_KEEP = 1 << 20


def _drain(pipe: "object", into: bytearray, keep: int) -> None:
    try:
        while True:
            chunk = os.read(pipe.fileno(), 65536)  # type: ignore[attr-defined]
            if not chunk:
                return
            into.extend(chunk)
            if keep and len(into) > keep:
                del into[:-keep]
    except OSError:
        return


def _feed(pipe: "object", data: bytes) -> None:
    with contextlib.suppress(OSError):
        pipe.write(data)  # type: ignore[attr-defined]
    with contextlib.suppress(OSError):
        pipe.close()  # type: ignore[attr-defined]


def _text(data: bytearray) -> str:
    """*data* as ``subprocess.run(text=True)`` would read it: UTF-8, universal newlines."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def fence_record(path: str) -> dict:
    """The record at *path* that is about to be rewritten: empty when there is none or it
    is not one. A file that cannot be opened raises, never an empty record written over it."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def run_bounded(
    argv: list, *, timeout: float, env: dict, cwd: "str | None" = None, input: "str | None" = None
) -> "subprocess.CompletedProcess[str]":
    """``subprocess.run(argv, capture_output=True, text=True)``, keeping all of standard
    output and only the newest :data:`ERR_KEEP` bytes of standard error.

    Raises :class:`subprocess.TimeoutExpired` (the child killed) when the child, or a pipe a
    child of its holds open, outlasts *timeout*.
    """
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if input is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=cwd,
    )
    out, err = bytearray(), bytearray()
    threads = [
        threading.Thread(target=_drain, args=(proc.stdout, out, 0), daemon=True),
        threading.Thread(target=_drain, args=(proc.stderr, err, ERR_KEEP), daemon=True),
    ]
    if input is not None:
        threads.append(
            threading.Thread(target=_feed, args=(proc.stdin, input.encode("utf-8")), daemon=True)
        )
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    try:
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in threads):
            raise subprocess.TimeoutExpired(argv, timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    # Closed only once every reader is done: a pipe closed under a reader could hand its
    # number to another file.
    for pipe in (proc.stdout, proc.stderr):
        with contextlib.suppress(OSError):
            pipe.close()  # type: ignore[union-attr]
    return subprocess.CompletedProcess(argv, proc.returncode, _text(out), _text(err))


def git_env(env: dict) -> dict:
    """*env* for one of the job's own ``git`` commands: git's messages in English, which
    ``fetch_reason`` reads, and no replace refs, so a commit id names the content checked
    out under it."""
    out = {k: v for k, v in env.items() if k != "LANGUAGE"}
    out["LC_ALL"] = "C"
    out["GIT_NO_REPLACE_OBJECTS"] = "1"
    return out


#: Where the host pods folder keeps one clone per upstream (:func:`clone_dir`), and the one
#: clone every upstream shared before that, which a worktree made then still belongs to.
CLONES = "repos"
SHARED_CLONE = "repo"


def clone_dir(root: str, repo_url: str) -> str:
    """The clone of upstream *repo_url* in the host pods folder *root*.

    One per upstream, so an up of another upstream never changes this one's ``origin``, its
    kept commits or the promisor its worktrees fetch missing files from.

    A ``start`` may name the upstream by ``sha256:<hex>`` of its URL: the same clone.
    """
    ref = repo_url.startswith("sha256:")
    key = repo_url[7:] if ref else hashlib.sha256(repo_url.encode("utf-8")).hexdigest()
    return os.path.join(root, CLONES, key[:16])


def clones(root: str) -> list:
    """Every clone the host pods folder *root* has, the shared one of before first."""
    found = [os.path.join(root, SHARED_CLONE)]
    with contextlib.suppress(OSError):
        found += sorted(
            os.path.join(root, CLONES, n) for n in os.listdir(os.path.join(root, CLONES))
        )
    return [path for path in found if os.path.isdir(os.path.join(path, ".git"))]


def worktree_clone(root: str, tree: str) -> str:
    """The clone of *root* that the worktree *tree* belongs to, or ``""`` when *tree* is no
    worktree a clone of *root* made: its ``.git`` file names that clone's
    ``.git/worktrees/<id>``. Only such a folder is the job's to check out over or delete."""
    try:
        with open(os.path.join(tree, ".git"), encoding="utf-8") as fh:
            line = fh.read(4096).strip()
    except OSError:
        return ""
    if not line.startswith("gitdir:"):
        return ""
    gitdir = os.path.realpath(os.path.join(tree, line[len("gitdir:") :].strip()))
    listing = os.path.dirname(gitdir)
    if os.path.basename(listing) != "worktrees":
        return ""
    clone = os.path.dirname(os.path.dirname(listing))
    for each in clones(root):
        if os.path.realpath(each) == clone:
            return each
    return ""
