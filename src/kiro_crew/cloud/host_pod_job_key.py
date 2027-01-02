"""The pods' Kiro API key on an attached host: the job's ``key_wait`` phase and two verbs.

One of the host job's files (``host_pod_scripts.JOB_FILES``), so it imports only the
standard library. Its functions take the job module (``host_pod_job``) as ``j``, as
``host_pod_job_probe`` does.

The owner's gateway carries the key saved for pods to a machine attached for an app only
when pods sign in with that key and the owner read, for that host, the attach sentence
that says so (``apps/host_pods_key.py``). The hand-over is sealed, because a lane may keep
what a script carries and what it prints:

* **The wait.** An ``up`` started with ``KEY`` set runs, once the pod driver is known and
  before ``kirocrew pod up``, :func:`wait`: the driver's own Python (which has
  ``cryptography``: it runs Kiro Crew) makes an X25519 key pair through ``host_pod_key.py``,
  keeps the private half in ``pods/NAME/key.private`` (0600), and the job writes the public
  half and a fresh run id into the pod's state as the phase ``key_wait``. The gateway reads
  both from ``status`` and seals the pack to them. The phase lasts the job's
  ``PHASE_SECS["key_wait"]`` (90 seconds). Cleanup joins an in-flight delivery before
  removing the private half. Without a delivery the pod goes up signed out.
* **The pack.** The ``key NAME RUN`` verb reads the sealed pack, one line, from standard
  input, never from an argument. Deliveries share the boot lock but serialize updates to
  the shared key files with one another. A delivery refuses unless this pod
  waits in run *RUN* (``key_not_waiting``), then hands the pack to ``host_pod_key.py open``,
  which deletes the private half first, opens the pack, checks it is bound to this run,
  this pod and this receive key, and writes the key with :func:`save_key`. A second pack,
  one for another run or pod, or one after the phase ended finds no private half and is
  refused.
* **Where it lands.** Only in the pods' own data home inside the host pods folder (the
  ``KIROCREW_HOME`` of ``host_pod_job_env.confined``): ``POD_KIRO_API_KEY`` in its
  ``.env`` and ``pods.sign_in: api_key`` in its ``config.json``, both 0600 and written
  through no symlink. That is what ``kirocrew pod up`` reads there
  (``pod/sign_in.py``). Nothing else on the machine changes, and every verb here refuses
  ``key_not_confined`` on a host that is not attached.
* **Signed out otherwise.** A pod on an attached host must never sign in with the machine
  user's own sign-in, and ``host`` (which changes nothing in the boot's environment) does
  not promise that: a pod run as a ``systemd --user`` unit boots with the user manager's
  environment, real ``HOME`` and any ``KIRO_API_KEY`` it holds included, and an
  ``api_key`` pod with no key saved falls back to ``host``. So every ``pod up`` on an
  attached host passes ``--sign-in`` (:func:`up_sign_in`): ``api-key`` only when this
  pod's wait delivered a key and the key is still saved, else ``none``, the signed-out
  mode. The key lock is held shared across that ``pod up``, so a removal cannot slip in
  between the check and the boot that reads it.
* **Removal.** ``key_remove`` deletes that line, puts an ``api_key`` mode back to
  ``host`` (the saved setting has no signed-out value), records ``SIGN_IN='none'`` in
  every pod of this job's env file (:func:`record_signed_out`), so a pod that boots
  again starts signed out, deletes every waiting private half (and fails while one
  stays), ends a wait in progress, and ends every pod's earlier delivery, so a key
  another pod receives later signs none of them in. A pod that is running keeps the key
  it booted with until it stops.
* **Delivery checks.** The ``key`` verb takes a pack only while the waiting worker runs
  and within its wait's deadline (``liveness``); the delivery polls ``key_status``, which
  answers the phase and the wait's public facts and nothing of the pod's error or log.

No verb prints the key, the private half or the pack.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import secrets
import sys
import time
from typing import Any, Iterator, Optional

try:  # imported from the package (the gateway's tests)
    from . import host_pod_job_env as job_env
except ImportError:  # run on the host: the sibling the script wrote into the same folder
    import host_pod_job_env as job_env  # type: ignore[no-redef]

#: The ``.env`` name the pod reads its key from (``CRED_POD_KIRO_API_KEY``).
ENV_NAME = "POD_KIRO_API_KEY"
#: The pod sign-in mode that uses it, and the one a removal puts back.
MODE_API_KEY = "api_key"
MODE_AFTER_REMOVAL = "host"
#: Seconds a verb waits for the host-wide key lock.
LOCK_SECS = 30
#: Seconds the helper may take for one step.
HELPER_SECS = 60
#: The receive key's private half, in the pod's own folder.
PRIVATE_LEAF = "key.private"
#: The host-wide lock every key verb holds, in the host pods folder.
LOCK_LEAF = "key.lock"
#: Serialize updates to the shared key files independently of pods that are building.
WRITE_LOCK_LEAF = "key-write.lock"
#: The helper the driver's Python runs (a sibling of this file).
HELPER = "host_pod_key.py"
#: The most characters of the pack read from standard input.
MAX_PACK_CHARS = 16384
PACK_RE = re.compile(r"[A-Za-z0-9_-]{1,%d}\Z" % MAX_PACK_CHARS)
RUN_RE = re.compile(r"[0-9a-f]{32}\Z")
PUBLIC_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
#: A key the Settings form accepts (``kas_api_key.key_problem``); a test pins the two equal.
KEY_RE = re.compile(r"(?:(?![#\"'`\\])[!-~]){8,4096}\Z")

#: The codes this module answers.
WAIT_TIMED_OUT = "key_wait_timed_out"
NOT_WAITING = "key_not_waiting"
NOT_CONFINED = "key_not_confined"
PYTHON_UNUSABLE = "key_python_unusable"
PACK_REFUSED = "key_pack_refused"
SAVE_FAILED = "key_save_failed"
KEY_BUSY = "key_busy"
KEY_REMOVED = "key_removed"
#: What ``key_state`` says once a wait ended: the key arrived, or why not.
DELIVERED = "delivered"
NOT_DELIVERED = "not_delivered"
#: Opens refuse a symlink at the last name (every POSIX host the job runs on has it).
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
#: The ``pod up --sign-in`` spellings an attached host's job passes (``pod/sign_in.py``).
SIGN_IN_FLAG_KEY = "api-key"
SIGN_IN_FLAG_NONE = "none"
#: The ``SIGN_IN=`` value a removal records for every pod: the signed-out mode.
SIGNED_OUT = "none"
SIGN_IN_ENV_KEY = "SIGN_IN"
#: Older detached jobs used the CLI's default inside their confined HOME.
_LEGACY_POD_ENV_PARTS = ("home", ".kiro", "crew", "pods")
#: The state keys this module writes for a pod.
STATE_KEYS = ("key_run", "key_public", "key_python", "key_state", "key_error")


def confined() -> bool:
    """Whether this job runs on an attached host (``host_pod_job_env.CONFINE_ENV``)."""
    return os.environ.get(job_env.CONFINE_ENV) == "1"


def crew_dir(j: Any) -> str:
    """The pods' data home inside the host pods folder: what the pod CLI reads."""
    return str(j.pod_env().get("KIROCREW_HOME") or os.path.join(j.ROOT, "crew"))


def helper_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), HELPER)


def driver_python(j: Any, driver: str, bin_: str) -> str:
    """The Python the pod driver *bin_* runs: the bootstrap's own venv, or the installed
    launcher's (``host_pod_job.launcher_python``); ``""`` when there is none."""
    if driver == "bootstrap":
        beside = os.path.join(os.path.dirname(bin_), "python")
        return beside if os.access(beside, os.X_OK) else ""
    return j.launcher_python(bin_) if bin_ else ""


def _drop(path: str) -> bool:
    """Delete *path*; whether it is gone (``False`` when an unlink of it failed)."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


@contextlib.contextmanager
def _locked(
    j: Any, secs: Optional[float] = LOCK_SECS, *, shared: bool = False, leaf: str = LOCK_LEAF
) -> Iterator[bool]:
    """Hold the named lock; a wait finishing a handoff must join its writer before cleanup."""
    import fcntl  # POSIX only: the job runs on the host; a Windows gateway imports this module

    os.makedirs(j.ROOT, exist_ok=True)
    path = os.path.join(j.ROOT, leaf)
    try:  # create it, or open the one another verb made (never O_CREAT alone: Darwin)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    except FileExistsError:
        fd = os.open(path, os.O_RDWR | _NOFOLLOW)
    held = False
    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        if secs is None:
            fcntl.flock(fd, mode)
            held = True
        else:
            deadline = time.monotonic() + secs
            while True:
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                    held = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.2)
        yield held
    finally:
        if held:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@contextlib.contextmanager
def _handoff(j: Any, secs: Optional[float] = LOCK_SECS) -> Iterator[None]:
    """Exclude removal and other writers, but not another pod's boot."""
    with _locked(j, secs, shared=True) as reader:
        if not reader:
            raise j.JobError(KEY_BUSY, "a key removal holds the lock")
        with _locked(j, secs, leaf=WRITE_LOCK_LEAF) as writer:
            if not writer:
                raise j.JobError(KEY_BUSY, "another key handoff holds the lock")
            yield


def _last_json(text: str) -> dict:
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            return value if isinstance(value, dict) else {}
    return {}


# ── the files the pod reads ──


@contextlib.contextmanager
def _crew_fd(crew: str) -> Iterator[int]:
    """The pods' data home, opened as a directory through no symlink (``ELOOP`` else).

    Every read and write below goes through this descriptor with ``O_NOFOLLOW``, so a
    link at the folder or at a file is refused, never followed, and nothing checks a name
    first and opens it after.
    """
    os.makedirs(crew, mode=0o700, exist_ok=True)
    fd = os.open(crew, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW)
    try:
        yield fd
    finally:
        os.close(fd)


def _read_at(dfd: int, name: str) -> str:
    """The text of *name* in directory *dfd*, ``""`` when absent; a link raises ``OSError``."""
    try:
        fd = os.open(name, os.O_RDONLY | _NOFOLLOW, dir_fd=dfd)
    except FileNotFoundError:
        return ""
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        return fh.read()


def _write_at(dfd: int, name: str, text: str) -> None:
    """Write *text* to *name* in *dfd* at 0600 through a temp file of its own, then rename."""
    tmp = "%s.%s.tmp" % (name, secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=dfd)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        # rename-ok: runs on the POSIX host, stdlib only; a link at *name* is replaced
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dfd)
        raise


def _env_name(line: str) -> str:
    text = line.strip()
    if not text or text.startswith("#") or "=" not in text:
        return ""
    name = text.split("=", 1)[0].strip()
    return name[len("export ") :].strip() if name.startswith("export ") else name


def _env_without(text: str) -> tuple[list[str], bool]:
    lines = text.splitlines()
    kept = [line for line in lines if _env_name(line) != ENV_NAME]
    return kept, len(kept) != len(lines)


def _config(text: str) -> dict:
    if not text.strip():
        return {}
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("config.json is not an object")
    return value


def has_key(crew: str) -> bool:
    """Whether the pods' ``.env`` in *crew* holds a key line."""
    try:
        with _crew_fd(crew) as dfd:
            return _env_without(_read_at(dfd, ".env"))[1]
    except (OSError, UnicodeDecodeError):
        return False


def save_key(crew: str, key: str) -> str:
    """Write *key* and the ``api_key`` mode where the pod reads them; ``""`` or a code."""
    if not KEY_RE.match(key):
        return PACK_REFUSED
    try:
        with _crew_fd(crew) as dfd:
            config = _config(_read_at(dfd, "config.json"))
            kept, _had = _env_without(_read_at(dfd, ".env"))
            _write_at(dfd, ".env", "\n".join(kept + ["%s=%s" % (ENV_NAME, key)]) + "\n")
            found = config.get("pods")
            pods: dict = found if isinstance(found, dict) else {}
            config["pods"] = {**pods, "sign_in": MODE_API_KEY}
            _write_at(dfd, "config.json", json.dumps(config, indent=2) + "\n")
    except (OSError, ValueError, UnicodeDecodeError):
        return SAVE_FAILED
    return ""


def record_signed_out(root: str, name: str, parts: tuple = job_env.POD_ENV_PARTS) -> bool:
    """Update the boot record the confined CLI reads, through no link in its registry path."""
    with contextlib.ExitStack() as stack:
        fd = stack.enter_context(_crew_fd(root))
        try:
            for part in parts:
                fd = os.open(
                    part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW, dir_fd=fd
                )
                stack.callback(os.close, fd)
        except FileNotFoundError:
            return False
        leaf = name + ".env"
        text = _read_at(fd, leaf)
        if not text:
            return False
        line = "%s='%s'" % (SIGN_IN_ENV_KEY, SIGNED_OUT)
        lines = [row for row in text.splitlines() if not row.startswith(SIGN_IN_ENV_KEY + "=")]
        _write_at(fd, leaf, "\n".join(lines + [line]) + "\n")
        return True


@contextlib.contextmanager
def up_sign_in(j: Any, name: str) -> Iterator[str]:
    """The ``--sign-in`` pod *name*'s ``pod up`` passes, held for the length of that call.

    ``""`` on a host that is not attached (its pods sign in as they always did); on an
    attached host ``api-key`` when this pod's wait delivered a key that is still saved,
    else ``none``. The key lock is held shared meanwhile, so ``key_remove`` waits.
    """
    if not confined():
        yield ""
        return
    with _locked(j, shared=True) as held:
        delivered = j.read_state(name).get("key_state") == DELIVERED
        keyed = held and delivered and has_key(crew_dir(j))
        yield SIGN_IN_FLAG_KEY if keyed else SIGN_IN_FLAG_NONE


def remove_key(crew: str) -> bool:
    """Delete the key line from *crew*'s ``.env`` and put an ``api_key`` mode back to
    ``host``; returns whether a key line was there. Raises ``OSError`` or ``ValueError``."""
    with _crew_fd(crew) as dfd:
        kept, had = _env_without(_read_at(dfd, ".env"))
        if had:
            _write_at(dfd, ".env", "\n".join(kept) + ("\n" if kept else ""))
        config = _config(_read_at(dfd, "config.json"))
        pods = config.get("pods")
        if isinstance(pods, dict) and pods.get("sign_in") == MODE_API_KEY:
            config["pods"] = {**pods, "sign_in": MODE_AFTER_REMOVAL}
            _write_at(dfd, "config.json", json.dumps(config, indent=2) + "\n")
    return had


# ── the phase and the verbs ──


def reset(j: Any, name: str) -> None:
    """Forget an earlier wait of pod *name* (a new ``start``): its fields and private half."""
    _drop(os.path.join(j.pod_dir(name), PRIVATE_LEAF))
    if any(j.read_state(name).get(k) for k in STATE_KEYS):
        j.write_state(name, **{k: "" for k in STATE_KEYS})


def _ended(j: Any, name: str, code: str) -> None:
    j.write_state(name, key_state=NOT_DELIVERED, key_error=code)


def wait(j: Any, name: str, python: str) -> float:
    """The ``key_wait`` phase of pod *name*'s ``up``; returns the seconds it took.

    A wait that cannot start (not confined, no usable Python) or that ends without a key
    is written to the state and the ``up`` goes on: the pod starts signed out.
    """
    started = time.monotonic()
    folder = j.pod_dir(name)
    private = os.path.join(folder, PRIVATE_LEAF)
    _drop(private)
    if not confined():
        _ended(j, name, NOT_CONFINED)
        return 0.0
    public = ""
    if python:
        try:
            made = j.run([python, helper_path(), "receive", folder], timeout=HELPER_SECS, pod=True)
        except j.JobError as exc:  # it timed out or could not start: the pod goes up signed out
            if exc.code not in ("timed_out", "command_failed"):
                raise  # a stop of this job, never a helper that failed
            made = None
        if made is not None and made.returncode == 0:
            public = str(_last_json(made.stdout).get("public") or "")
    if not PUBLIC_RE.match(public) or not os.path.isfile(private):
        _drop(private)
        _ended(j, name, PYTHON_UNUSABLE)
        return time.monotonic() - started
    j.write_state(
        name,
        phase="key_wait",
        key_run=secrets.token_hex(16),
        key_public=public,
        key_python=python,
        key_state="",
        key_error="",
    )
    deadline = time.monotonic() + j.PHASE_SECS["key_wait"]
    try:
        while time.monotonic() < deadline and not j.read_state(name).get("key_state"):
            time.sleep(0.5)
    finally:
        # A helper may still be writing its result when the receive window expires.
        with _handoff(j, secs=None):
            _drop(private)
            if not j.read_state(name).get("key_state"):
                _ended(j, name, WAIT_TIMED_OUT)
            j.write_state(name, key_run="", key_public="", key_python="")
    return time.monotonic() - started


def _pack_from_stdin() -> str:
    line = sys.stdin.readline(MAX_PACK_CHARS + 2).strip()
    return line if PACK_RE.match(line) else ""


def deliver(j: Any, name: str, run_id: str) -> dict:
    """The ``key NAME RUN`` verb: open the pack on standard input for the waiting pod."""
    j.check(RUN_RE, run_id, "run")
    if not confined():
        raise j.JobError(NOT_CONFINED, "this host is not attached")
    pack = _pack_from_stdin()
    if not pack:
        raise j.JobError("invalid_argument", "pack")
    with _handoff(j):
        # A worker killed past its ``finally`` leaves the wait's fields behind: only a wait
        # whose worker runs, within its own deadline, takes a pack.
        state, alive = j.liveness(name, j.read_state(name))
        python = str(state.get("key_python") or "")
        # The monotonic reading the worker's own deadline is on (``write_state``), so a
        # wall-clock step refuses no delivery that is in time.
        mono = state.get("phase_mono")
        age = time.monotonic() - mono if isinstance(mono, float) else -1.0
        if age < 0:
            age = time.time() - float(state.get("phase_at") or 0)
        waiting = state.get("phase") == "key_wait" and not state.get("key_state")
        waiting = waiting and alive and age <= j.PHASE_SECS["key_wait"]
        if not waiting or state.get("key_run") != run_id or not os.access(python, os.X_OK):
            raise j.JobError(NOT_WAITING, "no up of this pod waits for a key in this run")
        argv = [python, helper_path(), "open", j.pod_dir(name), name, run_id, crew_dir(j)]
        done = j.run(argv, timeout=HELPER_SECS, pod=True, input=pack + "\n")
        answer = _last_json(done.stdout)
        if done.returncode == 0 and answer.get("ok") is True:
            j.write_state(name, key_state=DELIVERED, key_error="")
            return {"key": DELIVERED}
        code = str(answer.get("code") or PACK_REFUSED)
        _ended(j, name, code)
        raise j.JobError(code, str(answer.get("detail") or ""))


def remove(j: Any) -> dict:
    """The ``key_remove`` verb: the pods' key and every wait for one go from this host."""
    if not confined():
        raise j.JobError(NOT_CONFINED, "this host is not attached")
    with _locked(j) as held:
        if not held:
            raise j.JobError(KEY_BUSY, "another key verb holds the lock")
        kept = 0
        for private in glob.glob(os.path.join(j.ROOT, "pods", "*", PRIVATE_LEAF)):
            kept += not _drop(private)
            name = os.path.basename(os.path.dirname(private))
            if j.read_state(name).get("phase") == "key_wait":
                _ended(j, name, KEY_REMOVED)
        if kept:
            raise j.JobError(SAVE_FAILED, "a receive key could not be deleted")
        try:
            for folder in glob.glob(os.path.join(j.ROOT, "pods", "*")):
                name = os.path.basename(folder)
                if not j.NAME_RE.match(name):
                    continue
                if j.read_state(name).get("key_state") == DELIVERED:
                    # No later boot of this pod may read another pod's delivery as its own.
                    _ended(j, name, KEY_REMOVED)
                current = record_signed_out(j.ROOT, name)
                legacy = record_signed_out(j.ROOT, name, _LEGACY_POD_ENV_PARTS)
                if not (current or legacy):
                    state = j.read_state(name)
                    boot_recorded = state.get("phase") == "up" or bool(state.get("pod"))
                    if boot_recorded and state.get("pod_env_dir") != job_env.pod_env_dir(j.ROOT):
                        raise j.JobError(
                            SAVE_FAILED,
                            "stop the pod %s using its original registry before removing the key"
                            % name,
                        )
            # Set the restart mode first: an api_key boot with no key falls back to host.
            removed = remove_key(crew_dir(j))
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise j.JobError(SAVE_FAILED, type(exc).__name__) from None
    return {"removed": removed, "key_saved": False}


def wait_status(j: Any, name: str) -> dict:
    """The ``key_status NAME`` verb: what a delivery reads of pod *name*'s wait, no more.

    A script's output may be kept where others read it, so this answer carries the phase
    and the wait's public facts, never the pod's error or log as ``status`` does.
    """
    if not confined():
        raise j.JobError(NOT_CONFINED, "this host is not attached")
    state, _alive = j.liveness(name, j.read_state(name))
    out = {"phase": str(state.get("phase") or ""), "key_state": str(state.get("key_state") or "")}
    if out["phase"] == "key_wait":
        out["key_run"] = str(state.get("key_run") or "")
        out["key_public"] = str(state.get("key_public") or "")
    return out


def folder_holds_key(j: Any) -> bool:
    """Whether this attached host's pods folder holds a key line (the preflight's read)."""
    return confined() and has_key(crew_dir(j))


def status_fields(j: Any, state: dict) -> dict:
    """What a ``status`` answer says of the key: the wait's public facts while it waits."""
    out = {
        "key_state": str(state.get("key_state") or ""),
        "key_error": str(state.get("key_error") or ""),
        "key_saved": confined() and has_key(crew_dir(j)),
    }
    if state.get("phase") == "key_wait":
        out["key_run"] = str(state.get("key_run") or "")
        out["key_public"] = str(state.get("key_public") or "")
    return out


def fields_of(j: Any, state: dict, only: tuple = ()) -> dict:
    """What a status says of the pods' key: :func:`status_fields`, only the keys in *only*."""
    fields = status_fields(j, state)
    return {k: v for k, v in fields.items() if not only or k in only}


def cleanup_grace(j: Any, phase: str) -> float:
    """Seconds past ``key_wait``'s deadline that the worker's own cleanup may take.

    The worker ends a wait nobody answered itself (signed out, the private half deleted),
    under the key lock; a status read in that window must not stop the job.
    """
    return float(LOCK_SECS + j.GRACE_SECS) if phase == "key_wait" else 0.0


__all__ = [
    "cleanup_grace",
    "fields_of",
    "folder_holds_key",
    "DELIVERED",
    "ENV_NAME",
    "KEY_RE",
    "NOT_DELIVERED",
    "NOT_WAITING",
    "WAIT_TIMED_OUT",
    "deliver",
    "driver_python",
    "has_key",
    "remove",
    "record_signed_out",
    "remove_key",
    "reset",
    "save_key",
    "status_fields",
    "up_sign_in",
    "wait",
    "wait_status",
]
