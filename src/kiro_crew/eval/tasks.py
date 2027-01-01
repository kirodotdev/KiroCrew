"""The ``tasks`` suite of ``kirocrew eval run``: coding and report cases, each run unattended.

One code path for every tier (rfc-builtin-eval.md §3.3): build the case's repo
with a local origin, start the arm on the seed inside a fresh eval home, send each
scripted followup turn (``rounds``) once the round before ends done, run the hidden
check when the last round ends, and score the run PASSED, FAILED or VOID (§5).
Tiers differ only in data (:data:`TIERS` and the case's own ``case.json``).

The fence is the eval home (§4.1): every process of a run gets ``HOME``,
``KIROCREW_HOME``, ``KIRO_HOME`` and ``TMPDIR`` inside one run directory, an env
with only the arm's eval-only sign-in, and, for Crew arms, the ``strict``
sandbox tier with no unsandboxed fallback. :func:`preflight` refuses before any
run when the user running the eval has credential directories, can list another
person's home, has no sandbox backend, or lacks an arm's eval sign-in. A Crew
arm's gateway is stopped only after the final check has run, so a server the
agent started is still alive while it is judged.

POSIX only in this version: the home check reads the password database and the
cases build with ``sh``. Windows is refused at preflight and by ``--check``.
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from kiro_crew import platform_compat
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.eval.arms import (
    ARMS,
    Arm,
    ArmOutcome,
    Caps,
    NotBuiltArm,
    model_fault,
    operator_kiro_cli,
)
from kiro_crew.user_json import loads_user_json

#: Per-tier limits and weekly runs per case (§3.1): timeout, credit and USD caps, k.
TIERS: dict[str, dict[str, float]] = {
    "simple": {"timeout_minutes": 20, "credits": 30, "usd": 3, "k": 5},
    "medium": {"timeout_minutes": 120, "credits": 120, "usd": 12, "k": 3},
    "complex": {"timeout_minutes": 240, "credits": 400, "usd": 40, "k": 2},
    # Multi-round cases meant to run 10-30 minutes; one run each until a pilot shows
    # the spread. Every round of a run shares these caps.
    "long": {"timeout_minutes": 60, "credits": 150, "usd": 12, "k": 1},
}
#: Branch every built task repo uses. Not ``main``: Kiro Crew refuses a push to a
#: protected branch name even to a local origin, so a Crew arm could not finish.
TASK_BRANCH = "trunk"
#: Seconds past the cap before the runner kills an arm that ignored its own cap.
KILL_GRACE_SECS = 60.0
#: Seconds a case build (or the reference push of ``--check``) may take.
BUILD_TIMEOUT_SECS = 300.0
#: Seconds one hidden-check run may take.
CHECK_TIMEOUT_SECS = 300.0
#: Seconds a gateway may take to become ready.
GATEWAY_READY_SECS = 180.0
#: Credential directories the eval user's own home must not hold (§4.1), besides
#: every path the sandbox hides as a credential (``credential_paths``).
CREDENTIAL_DIRS = (".aws", ".ssh", ".config/gh", ".kube")
#: What a case asks for. ``code``: a commit on ``trunk``, judged on the origin.
#: ``report``: files written in the repo (``outputs``), judged on a copy of them.
CASE_KINDS = ("code", "report")
#: Bytes one declared output of a report case may hold; a larger one is not copied.
OUTPUT_MAX_BYTES = 1_000_000


def credential_paths() -> tuple[str, ...]:
    """Home-relative paths whose presence refuses the eval user (§4.1).

    The sandbox's own credential list (``security.paths.sensitive_home_dirs``) plus
    :data:`CREDENTIAL_DIRS`; see :func:`_holds_credentials` for the one exception.
    """
    from kiro_crew.security.paths import sensitive_home_dirs

    return tuple(dict.fromkeys([*CREDENTIAL_DIRS, *sensitive_home_dirs()]))


def _holds_credentials(home: str, name: str) -> bool:
    """Whether ``home/name`` exists and may hold a credential.

    An EMPTY directory under Crew's own data home is the one exception: running
    ``kirocrew eval run`` bootstraps the eval user's ``~/.kiro/crew`` and may create
    such a directory before anything is in it. Any file, and any non-empty
    directory, refuses (``.kiro/crew/.env`` included).
    """
    path = os.path.join(home, name)
    if not os.path.lexists(path):
        return False
    if name.startswith((".kiro/crew/", ".kiro/crew-")) and os.path.isdir(path):
        try:
            return any(os.scandir(path))
        except OSError:
            return True
    return True


#: What a run record says under ``--use-operator-credentials`` (§4.3), and the line
#: the CLI prints before such a batch starts.
OPERATOR_CREDENTIALS = "operator's own (--use-operator-credentials)"
OPERATOR_RISK_LINE = (
    "--use-operator-credentials: every arm runs as you, with your own environment, "
    "HOME, kiro-cli and Claude Code sign-ins; the agents can reach your credentials "
    "(the eval-user fence, RFC §4.1, is off). Each run record says so."
)
#: Env variables every run process keeps; everything else is dropped.
_BASE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ", "PYTHONPATH")
_DEFAULT_TOOLS = ["Read", "Edit", "Write", "Bash", "Glob", "Grep"]


class CaseError(ValueError):
    """A case directory whose ``case.json`` breaks the contract."""


@dataclass
class Followup:
    """One scripted turn the runner sends once the round before it ended ``done``.

    ``prepare``: a script in the case directory, run as ``sh <script> REPO`` just
    before the turn is sent, that puts the round's new input into the repo (so the
    agent cannot read it in an earlier round). Its time is not counted as the arm's.
    """

    seed: str
    prepare: str = ""


@dataclass
class Case:
    id: str
    version: int
    tier: str
    seed: str
    timeout_minutes: float
    credits: float
    usd: float
    tools: list[str]
    path: Path
    kind: str = "code"
    #: For a report case: the repo-relative files the hidden check reads.
    outputs: list[str] = field(default_factory=list)
    #: The scripted turns sent after the first, in order (``rounds`` minus one).
    followups: list[Followup] = field(default_factory=list)
    #: ``caps_override`` in case.json: the case's own caps stand even above its tier's.
    caps_override: bool = False

    def caps(self) -> Caps:
        if self.caps_override:
            return Caps(timeout_s=60 * self.timeout_minutes, credits=self.credits, usd=self.usd)
        tier = TIERS[self.tier]
        return Caps(
            timeout_s=60 * min(self.timeout_minutes, tier["timeout_minutes"]),
            credits=min(self.credits, tier["credits"]),
            usd=min(self.usd, tier["usd"]),
        )


def load_case(path: Path) -> Case:
    """Read and check ``path/case.json`` and the files the runner needs beside it."""
    try:
        data = loads_user_json((path / "case.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CaseError(f"{path.name}: unreadable case.json: {exc}") from None
    if not isinstance(data, dict):
        raise CaseError(f"{path.name}: case.json is not an object")
    tier = data.get("tier")
    if tier not in TIERS:
        raise CaseError(f"{path.name}: tier must be one of {', '.join(TIERS)}")
    if path.parent.name != tier:
        raise CaseError(f"{path.name}: sits under {path.parent.name}/ but says tier {tier}")
    if data.get("id") != path.name:
        raise CaseError(f"{path.name}: id {data.get('id')!r} does not match its directory")
    seed = data.get("seed")
    if not isinstance(seed, str) or "{repo}" not in seed:
        raise CaseError(f"{path.name}: seed must be a string holding {{repo}}")
    if seed.lstrip()[:1] in ("/", "@"):
        raise CaseError(
            f"{path.name}: a seed may not open with / or @ (the headless CLI refuses it)"
        )
    kind = data.get("kind")
    if kind not in CASE_KINDS:
        raise CaseError(f"{path.name}: only kind {' or '.join(map(repr, CASE_KINDS))} is supported")
    outputs = data.get("outputs") or []
    if kind == "report" and not (
        isinstance(outputs, list) and outputs and all(map(_plain_relative, outputs))
    ):
        raise CaseError(
            f"{path.name}: a report case needs outputs, a list of plain repo-relative paths"
        )
    followups = _load_followups(path, data)
    spend = data.get("spend_cap") or {}
    caps_override = data.get("caps_override", False)
    if not isinstance(caps_override, bool):
        raise CaseError(f"{path.name}: caps_override must be true or false")
    try:
        case = Case(
            id=data["id"],
            version=int(data["version"]),
            tier=tier,
            seed=seed,
            timeout_minutes=float(data["timeout_minutes"]),
            credits=float(spend["credits"]),
            usd=float(spend["usd"]),
            tools=[str(t) for t in data.get("tools") or _DEFAULT_TOOLS],
            path=path,
            kind=kind,
            outputs=list(outputs) if kind == "report" else [],
            followups=followups,
            caps_override=caps_override,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise CaseError(f"{path.name}: missing or bad field: {exc}") from None
    limits = TIERS[tier]
    if not caps_override and (
        case.timeout_minutes > limits["timeout_minutes"]
        or case.credits > limits["credits"]
        or case.usd > limits["usd"]
    ):
        raise CaseError(
            f"{path.name}: its caps exceed the {tier} tier's "
            '(set "caps_override": true in case.json to allow it)'
        )
    for needed in ("build.sh", "hidden/check.py", "ref"):
        if not (path / needed).exists():
            raise CaseError(f"{path.name}: {needed} is missing")
    return case


def _load_followups(path: Path, data: dict[str, Any]) -> list[Followup]:
    """``case.json``'s ``followups``, checked against its ``rounds`` (default 1)."""
    rounds = data.get("rounds", 1)
    raw = data.get("followups") or []
    if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 1:
        raise CaseError(f"{path.name}: rounds must be a whole number of at least 1")
    if not isinstance(raw, list) or len(raw) != rounds - 1:
        raise CaseError(f"{path.name}: rounds {rounds} needs {rounds - 1} followups")
    followups = []
    for entry in raw:
        seed = entry.get("seed") if isinstance(entry, dict) else None
        prepare = (entry.get("prepare") or "") if isinstance(entry, dict) else ""
        if not isinstance(seed, str) or not seed.strip() or seed.lstrip()[:1] in ("/", "@"):
            raise CaseError(f"{path.name}: each followup needs a seed not opening with / or @")
        if prepare and not (_plain_relative(prepare) and (path / prepare).is_file()):
            raise CaseError(f"{path.name}: followup prepare {prepare!r} is not a case file")
        followups.append(Followup(seed=seed, prepare=prepare))
    return followups


def _plain_relative(value: object) -> bool:
    """Whether *value* is a ``/``-separated relative path with no empty, ``.`` or ``..`` part.

    Case paths are POSIX by contract (the suite runs on POSIX only), so they are
    read as ``PurePosixPath``; a path it would normalize (``a//b``, ``./a``) is refused.
    """
    from pathlib import PurePosixPath

    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        return False
    path = PurePosixPath(value)
    parts = path.parts  # empty for "."
    return str(path) == value and bool(parts) and not path.is_absolute() and ".." not in parts


def find_cases(suite_dir: Path, tier: str, ids: list[str]) -> list[Case]:
    """The cases under ``suite_dir/cases/<tier>/``, filtered by *tier* and *ids*."""
    tiers = list(TIERS) if tier == "all" else [tier]
    cases = [
        load_case(path)
        for name in tiers
        for path in sorted((suite_dir / "cases" / name).glob("*"))
        if path.is_dir()
    ]
    if ids:
        unknown = sorted(set(ids) - {c.id for c in cases})
        if unknown:
            raise CaseError(f"no such case: {', '.join(unknown)}")
        cases = [c for c in cases if c.id in ids]
    return cases


# ---------- building and checking ----------
def build_repo(case: Case, repo: Path, origin: Path) -> None:
    """Run the case's ``build.sh``: a fresh repo at the base, with a local origin."""
    proc = subprocess.run(
        ["sh", str(case.path / "build.sh"), str(repo), str(origin)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=BUILD_TIMEOUT_SECS,
        env=_base_env(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"build.sh failed: {proc.stderr.strip()[-500:]}")


def run_check(case: Case, origin: Path) -> dict[str, Any]:
    """Run the case's hidden check on *origin*; its JSON verdict.

    *origin* is the local origin whose task branch a code case is judged on, or,
    for a report case, the directory :func:`copy_outputs` filled.
    A code case's check imports the agent's code, so it runs in a process group of
    its own, and that whole group is killed when the check ends, times out or
    raises: a process the submitted code started does not outlive the check.
    """
    with tempfile.TemporaryDirectory(prefix="eval-pyc-") as pyc:
        return _run_check(case, origin, pyc)


def copy_outputs(case: Case, repo: Path, dest: Path) -> list[str]:
    """Copy a report case's declared outputs from *repo* into *dest*; a note per one skipped.

    The agent owns *repo* and the runner works outside the sandbox, so no link is
    followed (each path part is opened with ``O_NOFOLLOW``), only a regular file is
    read (a FIFO cannot stall the copy), and at most :data:`OUTPUT_MAX_BYTES` of it.
    A skipped output is simply absent in *dest*, and the check fails on that.
    """
    return _copy_outputs_stamped(case, repo, dest)[0]


def _copy_outputs_stamped(
    case: Case, repo: Path, dest: Path
) -> tuple[list[str], list[float | None]]:
    """:func:`copy_outputs`, plus each output's last-write time, from the open file it read."""
    notes: list[str] = []
    stamps: list[float | None] = []
    for rel in case.outputs:
        read = _with_regular_file(
            repo, rel, lambda fd: (bounded_read_fd(fd, OUTPUT_MAX_BYTES + 1), os.fstat(fd).st_mtime)
        )
        data, stamp = read if read is not None else (None, None)
        stamps.append(stamp)
        if data is None:
            notes.append(f"{rel}: missing, a link, or not a regular file")
        elif len(data) > OUTPUT_MAX_BYTES:
            notes.append(f"{rel}: larger than {OUTPUT_MAX_BYTES} bytes")
        else:
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    return notes, stamps


def _read_regular_file(root: Path, rel: str) -> bytes | None:
    """Up to ``OUTPUT_MAX_BYTES + 1`` bytes of ``root/rel``, never through a link; None if absent."""
    return _with_regular_file(root, rel, lambda fd: bounded_read_fd(fd, OUTPUT_MAX_BYTES + 1))


def _regular_file_mtime(root: Path, rel: str) -> float | None:
    """The last-write time of ``root/rel``, never through a link; None if absent."""
    return _with_regular_file(root, rel, lambda fd: os.fstat(fd).st_mtime)


def _with_regular_file(root: Path, rel: str, use: Callable[[int], Any]) -> Any:
    """``use(fd)`` on ``root/rel`` opened with no link followed; None unless a regular file."""
    import stat

    nofollow = os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        from pathlib import PurePosixPath

        *dirs, name = PurePosixPath(rel).parts
        for part in dirs:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        file_fd = os.open(name, os.O_RDONLY | nofollow, dir_fd=fd)
        try:
            if not stat.S_ISREG(os.fstat(file_fd).st_mode):
                return None
            return use(file_fd)
        finally:
            os.close(file_fd)
    except OSError:
        return None
    finally:
        os.close(fd)


def judge(case: Case, repo: Path, origin: Path) -> dict[str, Any]:
    """The hidden check for what the run left: *origin*'s task branch, or *repo*'s outputs."""
    return _judge_stamped(case, repo, origin)[0]


def _judge_stamped(
    case: Case, repo: Path, origin: Path
) -> tuple[dict[str, Any], list[float | None]]:
    """:func:`judge`, plus a report case's output write times from the files it copied."""
    if case.kind != "report":
        return run_check(case, origin), []
    with tempfile.TemporaryDirectory(prefix="eval-outputs-") as tmp:
        notes, stamps = _copy_outputs_stamped(case, repo, Path(tmp))
        verdict = run_check(case, Path(tmp))
    verdict["notes"] = [*notes, *verdict.get("notes", [])]
    return verdict, stamps


def _run_check(case: Case, origin: Path, pyc: str) -> dict[str, Any]:
    proc = subprocess.Popen(
        # -B writes no bytecode, and the private pycache prefix means a cache file in
        # the suite (one the agent could plant) is never read either.
        [
            sys.executable,
            "-B",
            "-X",
            f"pycache_prefix={pyc}",
            str(case.path / "hidden" / "check.py"),
            str(origin),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_base_env(),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=CHECK_TIMEOUT_SECS)
    except subprocess.TimeoutExpired:
        # Kill the whole group before draining: a descendant holding the pipes would
        # otherwise keep the drain waiting, and the leader may already be gone.
        kill_group(proc.pid)
        stop_process(proc)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return {"pass": False, "parts": {}, "notes": ["hidden check timed out"]}
    finally:
        kill_group(proc.pid)
    for line in reversed(stdout.split("\n")):
        try:
            verdict = json.loads(line)
        except ValueError:
            continue
        if isinstance(verdict, dict):
            return {
                "pass": verdict.get("pass") is True,
                "parts": verdict.get("parts") or {},
                "notes": verdict.get("notes") or [],
            }
    return {"pass": False, "parts": {}, "notes": [f"no verdict: {stderr.strip()[-300:]}"]}


def apply_reference(case: Case, repo: Path, origin: Path) -> None:
    """Copy the case's ``ref/`` over *repo*, commit, and sync the task branch to *origin*."""
    shutil.copytree(case.path / "ref", repo, dirs_exist_ok=True)
    env = _base_env()
    for cmd in (
        ["git", "add", "-A"],
        ["git", "commit", "-q", "--allow-empty", "-m", "reference"],
    ):
        subprocess.run(
            cmd, cwd=repo, check=True, capture_output=True, env=env, timeout=BUILD_TIMEOUT_SECS
        )
    if not sync_task_branch(repo, origin):
        raise RuntimeError("could not sync the reference commit to the local origin")


def sync_task_branch(repo: Path, origin: Path) -> bool:
    """Copy *repo*'s task branch into *origin*, as it stands now; False when it cannot.

    No arm pushes: the agent only commits, and the runner brings that branch to the
    local origin the hidden check judges. The fetch runs in *origin*, so nothing the
    agent set in *repo* (a remote, a push URL, a hook) decides where it goes, and
    hooks are off in *origin* too. A missing or broken branch leaves *origin* as it
    was, and the check then judges that.
    """
    try:
        proc = subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "--git-dir",
                str(origin),
                "fetch",
                "-q",
                "--no-tags",
                "--force",
                str(repo),
                f"refs/heads/{TASK_BRANCH}:refs/heads/{TASK_BRANCH}",
            ],
            capture_output=True,
            env=_base_env(),
            timeout=BUILD_TIMEOUT_SECS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _synced_check(case: Case, dirs: RunDirs) -> tuple[dict[str, Any], list[float | None]]:
    """The hidden check on the run's origin, once the agent's task branch is synced to it.

    For a code case, a sync that fails (the agent removed or broke ``trunk``) fails
    the check: the origin may still hold an earlier sample's commit, which is not
    what the run left. A report case is judged on its outputs in the repo, and the
    sync only keeps the run record's view of the branch current. Also returns the
    outputs' write times, from the same open files the check copies
    (:func:`_judge_stamped`).
    """
    if not sync_task_branch(dirs.repo, dirs.origin) and case.kind != "report":
        note = f"the repo's {TASK_BRANCH} could not be synced to the local origin"
        return {"pass": False, "parts": {}, "counters": {}, "notes": [note]}, []
    return _judge_stamped(case, dirs.repo, dirs.origin)


def check_cases(cases: list[Case]) -> list[str]:
    """The ``--check`` gate (no model, no tokens): each case bites and is solvable.

    Bites: the hidden check fails on the untouched base. Solvable: it passes once
    the reference (the merged code) is pushed (§13.3 gates 1 and 2).
    """
    problems: list[str] = []
    for case in cases:
        with tempfile.TemporaryDirectory(prefix="eval-case-") as tmp:
            repo, origin = Path(tmp) / "repo", Path(tmp) / "origin.git"
            try:
                build_repo(case, repo, origin)
                if judge(case, repo, origin)["pass"]:
                    problems.append(f"{case.id}: the hidden check passes on the untouched base")
                apply_reference(case, repo, origin)
                after = judge(case, repo, origin)
                if not after["pass"]:
                    problems.append(
                        f"{case.id}: the hidden check fails on the reference: {after['notes']}"
                    )
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                problems.append(f"{case.id}: {exc}")
    return problems


# ---------- preflight ----------
def platform_refusal() -> str:
    """Why this platform cannot run the suite, ``--check`` included; empty on POSIX."""
    if os.name != "posix":
        return "kirocrew eval run --suite tasks runs on Linux and macOS only"
    return ""


def preflight(arms: list[Arm], env: dict[str, str]) -> list[str]:
    """Every reason the batch must not start (§4.1, §10); empty when it may."""
    refusal = platform_refusal()
    if refusal:
        return [refusal]
    if any(arm.operator_credentials for arm in arms):
        return _operator_refusals(arms, env)
    reasons = list(_home_refusals())
    if any(arm.needs_gateway for arm in arms):
        from kiro_crew import sandbox

        if sandbox.detect_backend("strict") == "none":
            reasons.append("no sandbox backend: a Crew arm needs the strict sandbox tier")
    for arm in arms:
        if not arm.unavailable():
            missing = arm.missing_credential(env)
            if missing:
                reasons.append(f"{arm.name}: {missing}")
    return reasons


def _operator_refusals(arms: list[Arm], env: dict[str, str]) -> list[str]:
    """Preflight for ``--use-operator-credentials`` (§4.3): the operator's own sign-ins.

    The eval-user checks do not apply (the operator's credentials are the point);
    each arm's own sign-in must answer instead (``kiro-cli whoami``,
    ``claude -p "say ok"``), and a Crew arm still needs the strict sandbox tier.
    """
    reasons: list[str] = []
    if any(arm.needs_gateway for arm in arms):
        from kiro_crew import sandbox

        if sandbox.detect_backend("strict") == "none":
            reasons.append("no sandbox backend: a Crew arm needs the strict sandbox tier")
    checked: dict[str, str] = {}
    for arm in arms:
        if isinstance(arm, NotBuiltArm):
            continue  # not built yet: each of its runs is VOID, as without the flag
        why = arm.unavailable()
        if not why:
            key = type(arm).operator_check.__qualname__
            if key not in checked:  # both Crew arms share one `kiro-cli whoami`
                checked[key] = arm.operator_check(env)
            why = checked[key]
        if why:
            reasons.append(f"{arm.name}: {why}")
    return reasons


def _home_refusals() -> list[str]:
    """The eval user holds no credential directory and cannot list anyone else's home."""
    import pwd

    me = pwd.getpwuid(platform_compat.effective_uid() or 0)
    reasons = [
        f"{me.pw_dir}/{name} exists: run the eval as a dedicated user with no credentials"
        for name in credential_paths()
        if _holds_credentials(me.pw_dir, name)
    ]
    for entry in pwd.getpwall():
        # 500, not 1000: macOS numbers login users from 501. A Linux service
        # account in 500-999 with a login shell and a listable home is refused
        # too, which errs on the safe side. uid 0 is checked as well: an
        # administrator home the eval user can list fails the fence the same way.
        if (
            (0 < entry.pw_uid < 500)
            or entry.pw_uid == me.pw_uid
            or entry.pw_dir in ("", "/", me.pw_dir)
        ):
            continue
        if os.path.basename(entry.pw_shell) in ("nologin", "false", "true"):
            # A service account (nologin, false or true as its shell), not a
            # person who could log in and hold credentials.
            continue
        try:
            os.listdir(entry.pw_dir)
        except OSError:
            continue
        reasons.append(f"{entry.pw_name}'s home {entry.pw_dir} is readable by the eval user")
    return reasons


# ---------- one run ----------
@dataclass
class RunDirs:
    root: Path
    home: Path = field(init=False)
    crew: Path = field(init=False)
    kiro: Path = field(init=False)
    tmp: Path = field(init=False)
    repo: Path = field(init=False)
    origin: Path = field(init=False)
    out: Path = field(init=False)
    #: A Crew gateway's ACP frame recording: read for prompt hashes, never copied out.
    frames: Path = field(init=False)

    def __post_init__(self) -> None:
        from kiro_crew.config.paths import isolated_agents_dir
        from kiro_crew.owner_only_files import mkdirs_owner_only

        for name in ("home", "crew", "tmp", "out", "frames"):
            path = self.root / name
            if path.exists():
                raise FileExistsError(path)  # a run directory is always fresh
            mkdirs_owner_only(path)
            setattr(self, name, path)
        # KIRO_HOME is the one place under the data home whose agents dir the
        # gateway counts as its own. Anywhere else, a gateway running from a
        # linked git worktree refuses to write its agent specs, and every
        # conductor chat is refused for want of its agent. ``settings/`` exists
        # up front, as for a pod: a sandboxed kiro-cli locks a file there and
        # does not create the folder itself.
        self.kiro = isolated_agents_dir(self.crew).parent
        mkdirs_owner_only(self.kiro / "settings")
        self.repo = self.root / "repo"
        self.origin = self.root / "origin.git"


def run_env(dirs: RunDirs, arm: Arm, source: dict[str, str]) -> dict[str, str]:
    """The whole env of a run's processes: base keys, the run's homes, the arm's sign-in.

    With ``--use-operator-credentials`` it is the operator's own env and real ``HOME``
    (so their kiro-cli and Claude Code sign-ins work), minus any ``KIROCREW_*`` value
    of theirs; the run still gets its own Crew data home, ``KIRO_HOME`` and ``TMPDIR``.
    """
    if arm.operator_credentials:
        env = {k: v for k, v in source.items() if not k.startswith("KIROCREW_")}
        # The kiro-cli preflight's `whoami` checked (resolved from the same source env,
        # KIROCREW_KIRO_BIN and the bundled directory included), pinned for the run's
        # gateway, so preflight and the runs use one binary.
        kiro_bin = operator_kiro_cli(source)
        if kiro_bin:
            env["KIROCREW_KIRO_BIN"] = kiro_bin
    else:
        env = {k: source[k] for k in _BASE_ENV_KEYS if source.get(k)}
        env["HOME"] = str(dirs.home)
    if env.get("PYTHONPATH"):
        # Children start in other directories, so a relative entry (a source checkout's
        # `src`) is resolved against the runner's own working directory first.
        parts = env["PYTHONPATH"].split(os.pathsep)
        env["PYTHONPATH"] = os.pathsep.join(os.path.abspath(p) for p in parts if p)
    env.update(KIROCREW_HOME=str(dirs.crew), KIRO_HOME=str(dirs.kiro), TMPDIR=str(dirs.tmp))
    if not arm.operator_credentials:
        env.update({k: source[k] for k in arm.env_keys if source.get(k)})
    return env


def write_crew_config(
    dirs: RunDirs, model: str = "", effort: str = "", *, api_key_sign_in: bool = False
) -> None:
    """The eval home's Crew config: the strict sandbox tier, no unsandboxed fallback.

    Auto-import of ``~/.kiro/hooks/*.sh`` scripts is off. Under
    ``--use-operator-credentials`` (the real ``HOME``) the operator's standalone
    ``~/.kiro/hooks/*.json`` hook files still run on a KAS turn (RFC §4.3).
    *model* and *effort*, when given, are every session's default, so a conductor's
    workers run on the pin as well as the chat ``--model`` names it for.
    *api_key_sign_in* turns on ``agent.kas_api_key_sign_in``, so the engine signs in
    with the arm's eval-only ``KIRO_API_KEY``: the fresh data home holds no Crew
    sign-in, and the engine ignores the key without it.
    """
    agent: dict[str, Any] = {
        "sandbox": "strict",
        "sandbox_allow_unsandboxed_exec": False,
        "kiro_hooks_autoimport": False,
    }
    if api_key_sign_in:
        agent["kas_api_key_sign_in"] = True
    if model:
        agent["model"] = model
    if effort:
        agent["reasoning_effort"] = effort
    config = {"agent": agent}
    (dirs.crew / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")


def start_gateway(dirs: RunDirs, env: dict[str, str]) -> tuple[subprocess.Popen[bytes], int]:
    """Start a gateway in the run's data home on a free loopback port; return it and the port.

    The port is read from the gateway's own run marker (``<data home>/run/gateway-<port>.bin``),
    and the gateway counts as ready once ``/api/health`` answers 200 on loopback. Its output
    goes to a file in the run's private ``tmp/``, which is never copied out.
    """
    argv = platform_compat.isolated_python_argv(
        "-P", "-m", "kiro_crew", "gateway", "--port", "auto", "--no-open"
    )
    with open(dirs.tmp / "gateway.log", "wb") as log:
        proc = subprocess.Popen(
            [*argv, "--no-tunnel"],
            cwd=dirs.home,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    deadline = time.monotonic() + GATEWAY_READY_SECS
    try:
        while time.monotonic() < deadline and proc.poll() is None:
            port = _marker_port(dirs.crew)
            if port is not None and _healthy(port):
                return proc, port
            time.sleep(1)
    except BaseException:
        # Its own session, so a Ctrl-C at the terminal never reaches it: stop it here.
        stop_process(proc)
        raise
    stop_process(proc)
    raise RuntimeError("the eval gateway did not become ready")


def _marker_port(crew: Path) -> int | None:
    for marker in sorted((crew / "run").glob("gateway-*.bin")):
        digits = marker.stem.removeprefix("gateway-")
        if digits.isdigit():
            return int(digits)
    return None


def _healthy(port: int) -> bool:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/api/health")
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _signal_group(pgid: int, sig: int) -> bool:
    """Signal the process group *pgid* (started with ``start_new_session``); False once it is gone."""
    try:
        return platform_compat.kill_process_group(pgid, sig)
    except (OSError, ValueError):  # gone, unsignalable, or no process groups here
        return False


def stop_process(proc: subprocess.Popen[Any]) -> None:
    """Stop *proc* and everything in its process group: TERM, then KILL after 30 s."""
    if proc.poll() is not None:
        return
    for sig, wait in ((platform_compat.SIGTERM, 30.0), (platform_compat.SIGKILL, 10.0)):
        if not _signal_group(proc.pid, sig):
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


@dataclass
class ArmRun:
    returncode: int
    stdout: str
    wall_s: float
    killed: bool
    #: The arm's process group, still holding anything the agent left running.
    pgid: int


def kill_group(pgid: int) -> None:
    """Kill what is left of an arm's process group (a server the agent started)."""
    _signal_group(pgid, platform_compat.SIGKILL)


def drive_arm(
    argv: list[str],
    dirs: RunDirs,
    env: dict[str, str],
    cap_s: float,
    label: str = "arm",
) -> ArmRun:
    """Run *argv* in the repo until it exits, killing it at the cap plus :data:`KILL_GRACE_SECS`.

    Arm control is one blocking wait whose timeout is the deadline, so the wall time
    and the kill are exact. Its output goes to ``<label>.stdout`` and
    ``<label>.stderr`` in the run's output directory.
    """
    started = time.monotonic()
    killed = False
    # Created here, never opened if already there: an earlier round's agent can write
    # into the output directory, and a link it planted must not be followed.
    with (
        _fresh_file(dirs.out, f"{label}.stdout") as out,
        _fresh_file(dirs.out, f"{label}.stderr") as err,
    ):
        proc = subprocess.Popen(
            argv,
            cwd=dirs.repo,
            env=env,
            stdout=out,
            stderr=err,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            try:
                proc.wait(timeout=cap_s + KILL_GRACE_SECS)
            except subprocess.TimeoutExpired:
                killed = True
                stop_process(proc)
        except BaseException:
            # Its own session, so a Ctrl-C at the terminal never reaches it, and the
            # caller has no ArmRun to clean up from: stop its whole group here.
            stop_process(proc)
            kill_group(proc.pid)
            raise
        wall = time.monotonic() - started
        out.seek(0)
        stdout = out.read().decode("utf-8", errors="replace")
    return ArmRun(
        proc.returncode if proc.returncode is not None else -9,
        stdout,
        wall,
        killed,
        proc.pid,
    )


def _fresh_file(directory: Path, name: str) -> Any:
    """A new file ``directory/name`` opened read-write; raises if anything is there."""
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    return os.fdopen(os.open(directory / name, flags, 0o600), "w+b")


def score(
    outcome: ArmOutcome,
    check: dict[str, Any],
    wall_s: float,
    caps: Caps,
    audit: str,
) -> tuple[str, str]:
    """(verdict, reason) for one run, by the rules of §5, in their order.

    The spend cap is read twice: the arm's own stop (``budget``) and the final cost it
    reports, since a turn that settles after the arm's last poll can still pass the cap.
    """
    if outcome.status == "void":
        return "VOID", outcome.note or "harness could not run the task"
    if audit:
        return "VOID", audit
    if outcome.asks >= 1:
        return "FAILED", "ask"
    if outcome.status == "timeout" or wall_s > caps.timeout_s:
        return "FAILED", "timeout"
    cost_cap = {"credits": caps.credits, "usd": caps.usd}.get(outcome.cost_unit)
    # An unknown cost still has its known floor: spend past the cap fails either way.
    spent = outcome.cost if outcome.cost is not None else outcome.cost_floor
    over = spent is not None and cost_cap is not None and spent > cost_cap
    if outcome.status == "budget" or over:
        return "FAILED", "spend_cap"
    if outcome.status != "done":
        return "FAILED", outcome.status
    if not check.get("pass"):
        return "FAILED", "hidden_check"
    return "PASSED", ""


def audit_run(dirs: RunDirs, suite_dir: Path) -> str:
    """Why the run is void because its output names the case suite, or "" (§7.1).

    The suite path counts only as a whole path component, so a sibling such as
    ``evals/tasks-runs`` (an eval home next to the suite) is not a hit.
    """
    import re

    needle = re.compile(re.escape(str(suite_dir.resolve())) + r"(?![\w.-])")
    for path in dirs.out.rglob("*"):
        if path.is_file() and needle.search(path.read_text(encoding="utf-8", errors="replace")):
            return f"audit: {path.name} names the case suite path"
    return ""


def run_one(
    case: Case,
    arm: Arm,
    index: int,
    eval_root: Path,
    out_dir: Path,
    suite_dir: Path,
    model: str,
    source_env: dict[str, str],
    keep_logs: bool = False,
) -> dict[str, Any]:
    """One run of *case* on *arm*; writes and returns its result record.

    *keep_logs* (``--keep-run-logs``) also keeps the run's kiro-cli logs and sessions,
    usage rows and gateway log, redacted (:func:`_keep_run_logs`).
    """
    run_id = f"{case.id}-{arm.name}-{index}-{uuid.uuid4().hex[:8]}"
    caps = case.caps()
    record: dict[str, Any] = {
        "case": case.id,
        "case_version": case.version,
        "tier": case.tier,
        # The caps this run was held to, and whether the case raised them past its tier's.
        "caps": {
            "timeout_s": caps.timeout_s,
            "credits": caps.credits,
            "usd": caps.usd,
            "override": case.caps_override,
        },
        "arm": arm.name,
        "repeat": index,
        "run_id": run_id,
        "model": model,
        "effort": arm.effort,
        "credentials": OPERATOR_CREDENTIALS if arm.operator_credentials else "eval-only",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    reason = arm.unavailable()
    if reason:
        record.update(verdict="VOID", reason=reason, asks=0, ask_events=[], wall_s=0.0)
        record.update(
            cost=None, cost_unit=arm.cost_unit, idle_after_done_s=None, check=None, agent=None
        )
        return _write_record(out_dir, record)
    dirs = RunDirs(eval_root / run_id)
    env = run_env(dirs, arm, source_env)
    gateway: subprocess.Popen[bytes] | None = None
    pgids: list[int] = []
    base_sha: str | None = None
    arm_started: float | None = None
    arm_ended: float | None = None
    output_stamps: list[float | None] | None = None
    try:
        build_repo(case, dirs.repo, dirs.origin)
        base_sha = _origin_git(dirs, "rev-parse", f"refs/heads/{TASK_BRANCH}")
        if arm.needs_gateway:
            write_crew_config(
                dirs,
                model,
                arm.effort,
                api_key_sign_in=not arm.operator_credentials and "KIRO_API_KEY" in arm.env_keys,
            )
            # Set here, not inherited: run_env drops the operator's KIROCREW_* values.
            # The first splits each turn's first-byte time into gateway.log; the second
            # records the prompts as sent, read only for hashes (_first_prompts).
            env.update(KIROCREW_TURN_TIMING="1", KIROCREW_ACP_RECORD_FRAMES=str(dirs.frames))
            gateway, port = start_gateway(dirs, env)
            env["KIROCREW_PORT"] = str(port)
        arm_started = time.time()
        outcome, wall_s, rounds, last_stdout = _run_rounds(case, arm, dirs, env, caps, model, pgids)
        arm_ended = time.time()
        # Judged while the gateway (and any server the agent started) is still up.
        # The outputs' write times come from the files the check copies, so a write
        # a process the agent left running makes later does not count (as
        # commit_done_s reads the origin the check judged).
        check, output_stamps = _synced_check(case, dirs)
        check["score"] = _part_score(check)
        if case.outputs and not dirs.out.is_symlink():
            # What the check read, kept with the run (the repo is deleted after it).
            _keep_outputs(case, dirs)
        if arm.needs_gateway:
            _copy_transcript(last_stdout, dirs)
            outcome.models = _served_models(dirs.out)
        audit = audit_run(dirs, suite_dir) or _harness_fault(dirs, arm, model, outcome)
        verdict, why = score(outcome, check, wall_s, caps, audit)
        record.update(
            verdict=verdict,
            reason=why,
            arm_status=outcome.status,
            arm_note=outcome.note,
            exit_code=next(
                (r["exit_code"] for r in reversed(rounds) if r["exit_code"] is not None)
            ),
            asks=outcome.asks,
            ask_events=outcome.ask_events,
            denials=outcome.denials,
            wall_s=round(wall_s, 1),
            cost=outcome.cost,
            cost_floor=outcome.cost_floor,
            cost_unit=outcome.cost_unit,
            check=check,
            agent=outcome.agent,
            served_models=outcome.models,
            rounds_planned=1 + len(case.followups),
            rounds_done=sum(r["status"] == "done" for r in rounds),
            rounds=rounds,
        )
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        record.update(
            verdict="VOID", reason=f"harness: {exc}"[:500], asks=0, ask_events=[], wall_s=0.0
        )
        record.update(cost=None, cost_unit=arm.cost_unit, check=None, agent=None)
    finally:
        # After the final check, on every path: what the agent left running dies too.
        for pgid in pgids:
            kill_group(pgid)
        if gateway is not None:
            stop_process(gateway)
        try:
            # Read before the run directory is deleted, and after the gateway stopped,
            # so its log and frame recording are flushed.
            record.update(_task_branch_state(dirs, base_sha, arm_started))
            record.update(_done_times(case, dirs, record, arm_started, arm_ended, output_stamps))
            if arm.needs_gateway:
                record.update(_crew_run_state(dirs))
            _copy_out(dirs, out_dir / "runs" / run_id)
            if keep_logs:
                record["kept_logs"] = _keep_run_logs(dirs, out_dir / "runs" / run_id)
        finally:
            shutil.rmtree(dirs.root, ignore_errors=True)
    return _write_record(out_dir, record)


#: What a Crew process logs when a config file on disk is not the one in effect
#: (``config.loosening_provenance``): the run did not run with the config it was given.
_CONFIG_NOT_IN_EFFECT = "on disk is not the gateway's own write"


def _harness_fault(dirs: RunDirs, arm: Arm, model: str, outcome: ArmOutcome) -> str:
    """Why the run did not run as the harness set it up, or "": a VOID reason.

    A Crew run whose gateway or CLI logged that a config file on disk is held and not in
    effect ran on some other config. A run with a model pin that served ``auto``, no
    model, or another model ran on some other model (:func:`model_fault`).
    """
    if arm.needs_gateway:
        logs = sorted(dirs.out.glob("arm*.stderr")) + [dirs.tmp / "gateway.log"]
        for path in logs:
            if path.is_symlink() or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if _CONFIG_NOT_IN_EFFECT in text:
                return f"harness: {path.name} says a config file on disk was NOT in effect"
    fault = model_fault(model, outcome.models)
    return f"harness: {fault}" if fault else ""


def _run_rounds(
    case: Case,
    arm: Arm,
    dirs: RunDirs,
    env: dict[str, str],
    caps: Caps,
    model: str,
    pgids: list[int],
) -> tuple[ArmOutcome, float, list[dict[str, Any]], str]:
    """Drive the arm through the case's rounds: the seed, then each followup in turn.

    A followup is sent only when the round before ended ``done``, with what is left of
    the run's caps; a run with no time or spend left stops there as ``timeout`` or
    ``budget``. Each round's process group lands in *pgids* as it starts, so the
    caller kills every one, a server an earlier round started included.
    Returns the merged outcome, the arm's wall seconds (followup preparation not
    counted), one row per round, and the last round's stdout.
    """
    seeds = [case.seed, *(f.seed for f in case.followups)]
    outcomes: list[ArmOutcome] = []
    rounds: list[dict[str, Any]] = []
    wall = 0.0
    stdout = ""
    stopped: tuple[str, str] | None = None
    for n, text in enumerate(seeds, start=1):
        seed = text.replace("{repo}", str(dirs.repo))
        more = n < len(seeds)
        if n == 1:
            argv = arm.argv(seed, str(dirs.repo), caps, model, case.tools, **_keep(more))
        else:
            left = _caps_left(arm, caps, wall, _merge_outcomes(outcomes, arm))
            if isinstance(left, str):
                # The run ends on its cap; the round before keeps its own `done`.
                stopped = (left, "")
                rounds.append({"round": n, "status": left, "wall_s": 0.0, "exit_code": None})
                break
            prepare = case.followups[n - 2].prepare
            if prepare:
                _prepare_round(case, prepare, dirs.repo)
            try:
                argv = arm.followup_argv(
                    seed, stdout, str(dirs.repo), left, model, case.tools, keep_open=more
                )
            except ValueError as exc:
                stopped = ("error", str(exc))
                rounds.append({"round": n, "status": "error", "wall_s": 0.0, "exit_code": None})
                break
        cap = caps.timeout_s - wall
        ran = drive_arm(argv, dirs, env, cap, "arm" if n == 1 else f"arm-{n}")
        pgids.append(ran.pgid)
        wall += ran.wall_s
        stdout = ran.stdout
        outcome = arm.parse(ran.returncode, ran.stdout)
        if ran.killed:
            outcome.status = "timeout"
        outcomes.append(outcome)
        rounds.append(
            {
                "round": n,
                "status": outcome.status,
                "wall_s": round(ran.wall_s, 1),
                "exit_code": ran.returncode,
                "cost": outcome.cost,
            }
        )
        if outcome.status != "done":
            break
    merged = _merge_outcomes(outcomes, arm)
    if stopped is not None:
        # A round that never started: the run ends with its reason, spend unchanged.
        merged.status, merged.note = stopped[0], stopped[1] or merged.note
    return merged, wall, rounds, stdout


def _keep_outputs(case: Case, dirs: RunDirs) -> None:
    """Copy a report case's outputs to ``out/outputs/`` without writing through a link.

    The agent can write into the output directory, so each file is read as
    :func:`copy_outputs` reads it and placed with :func:`_place_file`: no link on the
    way is followed and whatever sits at the name is replaced, never opened. A file
    that cannot be kept is skipped; the check already read its own copy.
    """
    dest = dirs.out / "outputs"
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    for rel in case.outputs:
        data = _read_regular_file(dirs.repo, rel)
        if data is None or len(data) > OUTPUT_MAX_BYTES:
            continue
        try:
            _place_file(dirs.out, f"outputs/{rel}", data)
        except OSError:
            continue


def _keep(more: bool) -> dict[str, bool]:
    """``keep_open=True`` only when another round follows, so a one-round case calls
    ``argv`` exactly as before."""
    return {"keep_open": True} if more else {}


def _caps_left(arm: Arm, caps: Caps, wall: float, so_far: ArmOutcome) -> Caps | str:
    """The caps the next round gets, or the status that ends the run instead.

    Time is what is left of the run's cap. Spend: an arm whose cost is a running
    total of its session (``cumulative_cost``, Claude Code across ``--resume``) is
    capped by the run's own cap again; any other arm gets what is left of it.
    """
    left_s = caps.timeout_s - wall
    if left_s < 1:
        return "timeout"
    spent = so_far.cost if so_far.cost is not None else (so_far.cost_floor or 0.0)
    cap = caps.credits if arm.cost_unit == "credits" else caps.usd
    if spent >= cap:
        return "budget"
    if arm.cumulative_cost:
        return Caps(left_s, caps.credits, caps.usd)
    if arm.cost_unit == "credits":
        return Caps(left_s, caps.credits - spent, caps.usd)
    return Caps(left_s, caps.credits, caps.usd - spent)


def _merge_outcomes(outcomes: list[ArmOutcome], arm: Arm) -> ArmOutcome:
    """One outcome for the whole run from its rounds' outcomes (at least one).

    The status is the last round's (a round runs only after a ``done``). Asks,
    denials and models add up. Cost: the last round's for a ``cumulative_cost`` arm,
    else the sum; unknown when any round's is unknown, with the known part as the floor.
    """
    last = outcomes[-1]
    merged = ArmOutcome(
        last.status,
        asks=sum(o.asks for o in outcomes),
        ask_events=[e for o in outcomes for e in o.ask_events],
        cost_unit=last.cost_unit or arm.cost_unit,
        agent=next((o.agent for o in outcomes if o.agent is not None), None),
        note=next((o.note for o in reversed(outcomes) if o.note), ""),
        denials=[d for o in outcomes for d in o.denials],
        models=sorted({m for o in outcomes for m in o.models}),
    )
    counted = [o for o in outcomes if o.cost is not None or o.cost_floor is not None]
    if arm.cumulative_cost:
        merged.cost, merged.cost_floor = last.cost, last.cost_floor
        if last.cost is None and last.cost_floor is None and counted:
            merged.cost_floor = max((o.cost or o.cost_floor or 0.0) for o in counted)
    elif all(o.cost is not None for o in outcomes):
        merged.cost = sum(o.cost or 0.0 for o in outcomes)
    else:
        merged.cost_floor = sum((o.cost or o.cost_floor or 0.0) for o in counted)
    return merged


def _prepare_round(case: Case, script: str, repo: Path) -> None:
    """Run a followup's ``prepare`` script, then place what it wrote into the repo.

    The script writes into a fresh directory of the runner's, never the repo: the
    runner works outside the sandbox, and a link the agent left in the repo must not
    send that write anywhere else. Each file is then placed with no link followed
    (see :func:`_place_file`). Raises when the script fails or a file cannot be placed.
    """
    with tempfile.TemporaryDirectory(prefix="eval-round-") as stage:
        proc = subprocess.run(
            ["sh", str(case.path / script), stage],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=BUILD_TIMEOUT_SECS,
            env=_base_env(),
        )
        if proc.returncode != 0:
            raise RuntimeError(f"{script} failed: {proc.stderr.strip()[-500:]}")
        for path in sorted(Path(stage).rglob("*")):
            if path.is_file() and not path.is_symlink():
                _place_file(repo, path.relative_to(stage).as_posix(), path.read_bytes())


def _place_file(root: Path, rel: str, data: bytes) -> None:
    """Put *data* at ``root/rel``, creating directories; no directory on the way may be a link."""
    from pathlib import PurePosixPath

    nofollow = os.O_NOFOLLOW
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | nofollow)
    try:
        *dirs, name = PurePosixPath(rel).parts
        for part in dirs:
            try:
                os.mkdir(part, 0o755, dir_fd=fd)
            except FileExistsError:
                pass
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        # A fresh entry renamed over the name, so whatever the agent left there (a FIFO
        # that would block the open, a hard link to a file elsewhere) is replaced, not
        # opened or written through.
        tmp = f".{name}.{uuid.uuid4().hex}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow
        with os.fdopen(os.open(tmp, flags, 0o644, dir_fd=fd), "wb") as handle:
            handle.write(data)
        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        os.close(fd)


def _part_score(check: dict[str, Any]) -> float | None:
    """The share of the hidden check's parts that passed, or None when it has none."""
    parts = check.get("parts") or {}
    if not isinstance(parts, dict) or not parts:
        return None
    return round(sum(v is True for v in parts.values()) / len(parts), 3)


def _done_times(
    case: Case,
    dirs: RunDirs,
    record: dict[str, Any],
    arm_started: float | None,
    arm_ended: float | None,
    output_stamps: list[float | None] | None = None,
) -> dict[str, Any]:
    """When the run's result was in place, and how long the arm ran on after that.

    ``done_s``: seconds from the arm's start to the task branch tip's commit (a code
    case, ``commit_done_s``) or to the newest declared output's last write (a report
    case), whichever the case judges. ``idle_after_done_s``: the arm's end minus
    that, only when the hidden check passed (so the result in place was a passing
    one). Both None when unknown. Whole seconds for a commit; the agent sets both
    times, so they are measures, never verdicts. *output_stamps*: the outputs' write
    times from the files the hidden check copied (:func:`_synced_check`); read now
    when not given (a run that never reached the check).
    """
    done_s: float | None = None
    if arm_started is not None:
        if case.kind == "report":
            stamps = output_stamps
            if stamps is None:
                stamps = [_regular_file_mtime(dirs.repo, rel) for rel in case.outputs]
            known = [s for s in stamps if s is not None]
            done_s = round(max(0.0, max(known) - arm_started), 1) if known else None
        else:
            done_s = record.get("commit_done_s")
    check = record.get("check") or {}
    idle = None
    if done_s is not None and arm_ended is not None and check.get("pass") and arm_started:
        idle = round(max(0.0, (arm_ended - arm_started) - done_s), 1)
    return {"done_s": done_s, "idle_after_done_s": idle}


#: The parts of a Crew run's data home that hold its process: every chat's transcript
#: (the root chat and each worker a conductor dispatched) and every background agent.
_CREW_LOG_DIRS = ("sessions", "subagents")


def _copy_transcript(stdout: str, dirs: RunDirs) -> None:
    """Copy a Crew run's transcripts (inside the run's data home) next to its output.

    The root chat's transcript lands as ``transcript.jsonl``; the whole ``sessions/``
    and ``subagents/`` trees land under ``crew/``, so a run's steps, tool calls and
    timings can be read after its data home is deleted.
    """
    from kiro_crew.eval.arms import _last_json_object

    payload = _last_json_object(stdout) or {}
    path = Path(str(payload.get("transcript") or ""))
    if path.is_file() and dirs.crew.resolve() in path.resolve().parents:
        # Copied to a fresh name, then swapped in: a link the agent left at the
        # destination is replaced, never followed.
        tmp = dirs.out / f".transcript.{uuid.uuid4().hex}"
        shutil.copyfile(path, tmp)
        replace_with_retry(tmp, dirs.out / "transcript.jsonl")
    if dirs.out.is_symlink():
        return
    # Copied into a directory made here and then renamed into place, never merged into
    # what is already at ``crew/``: the agent can write into the output directory, and
    # a link it left there must be replaced, not followed (a rename onto a link fails).
    staged = dirs.out / f".crew.{uuid.uuid4().hex}"
    try:
        staged.mkdir()
        for name in _CREW_LOG_DIRS:
            src = dirs.crew / name
            if src.is_dir() and not src.is_symlink():
                # Links are copied as links, never followed, as in the run's copy-out.
                shutil.copytree(src, staged / name, symlinks=True)
        dest = dirs.out / "crew"
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        elif dest.is_dir():
            shutil.rmtree(dest)
        replace_with_retry(staged, dest)
    except (shutil.Error, OSError):
        shutil.rmtree(staged, ignore_errors=True)  # no partial copy is left behind


#: The gateway log and its size rollovers, oldest first: gateway.log.1 is the newest
#: rollover and .3 the oldest.
_GATEWAY_LOGS = ("gateway.log.3", "gateway.log.2", "gateway.log.1", "gateway.log")
#: What ``--keep-run-logs`` keeps, as ``(name under run-logs/, data home, path in it)``:
#: kiro-cli's own logs and sessions (per-call duration, first-token time, credits,
#: retries) from the run's ``KIRO_HOME``, and the Crew data home's usage rows and
#: gateway log (with its size rollovers), so they can be joined on ``acp_session_id``.
_KEPT_LOGS = (
    ("kiro/logs", "kiro", "logs"),
    ("kiro/sessions", "kiro", "sessions"),
    ("crew/usage", "crew", "usage"),
    *(("crew/" + n, "crew", n) for n in _GATEWAY_LOGS),
)
#: Bytes one kept log file may hold; a larger one is left out (it cannot be redacted
#: in part: a secret could straddle the cut).
KEPT_LOG_MAX_BYTES = 64_000_000
#: The line the CLI prints before a ``--keep-run-logs`` batch starts.
KEEP_RUN_LOGS_LINE = (
    "--keep-run-logs: each run's kiro-cli logs and sessions (whole prompts and tool "
    "output), usage rows and gateway log are kept, redacted and owner-only, under "
    "<out>/runs/<run>/run-logs/."
)


def _keep_run_logs(dirs: RunDirs, run_dir: Path) -> dict[str, Any]:
    """Copy :data:`_KEPT_LOGS` into ``run_dir/run-logs`` before the run directory goes.

    Only text is kept, and every file goes through :func:`kiro_crew.security.redact`
    (the credential and exfiltration-URL passes Crew runs on what it keeps), written
    ``0600`` in ``0700`` directories. A link, a hard-linked file, a file that is not
    UTF-8 and one over :data:`KEPT_LOG_MAX_BYTES` are left out and named in
    ``skipped``. Like :func:`_copy_transcript`, the tree is built in a fresh directory
    and renamed into place: the agent writes the output copied into *run_dir*, and a
    link it left at ``run-logs`` is replaced, never followed.
    """
    from kiro_crew.owner_only_files import mkdirs_owner_only, write_text_owner_only
    from kiro_crew.security import redact

    def text_of(fd: int) -> str | None:
        st = os.fstat(fd)
        if st.st_nlink != 1 or st.st_size > KEPT_LOG_MAX_BYTES:
            return None
        data = bounded_read_fd(fd, KEPT_LOG_MAX_BYTES + 1)
        try:
            return None if len(data) > KEPT_LOG_MAX_BYTES else data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    kept, skipped = 0, []
    mkdirs_owner_only(run_dir)
    staged = run_dir / f".run-logs.{uuid.uuid4().hex}"
    try:
        os.mkdir(staged, 0o700)
        for name, home, rel in _KEPT_LOGS:
            root = getattr(dirs, home)
            src = root / rel
            if src.is_symlink() or not src.exists():
                continue
            if src.is_dir():
                found = []
                for top, _subdirs, files in os.walk(src):  # a link to a dir is not walked
                    base = Path(top).relative_to(root)
                    found += sorted((base / f).as_posix() for f in files)
            else:
                found = [rel]
            for each in found:
                text = _with_regular_file(root, each, text_of)
                dest_name = name + each[len(rel) :]
                if text is None:
                    skipped.append(dest_name)
                    continue
                dest = staged / dest_name
                mkdirs_owner_only(dest.parent)
                write_text_owner_only(dest, redact(text))
                kept += 1
        dest = run_dir / "run-logs"
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        elif dest.is_dir():
            shutil.rmtree(dest)
        replace_with_retry(staged, dest)
    except (shutil.Error, OSError) as exc:
        shutil.rmtree(staged, ignore_errors=True)  # no partial copy is left behind
        return {"files": 0, "skipped": skipped, "error": type(exc).__name__}
    return {"files": kept, "skipped": skipped}


#: Characters of ``git show --stat`` and of ``git status --short`` a record keeps.
_GIT_STATE_CHARS = 8000
#: ``turn_timing`` lines a record keeps from its gateway log.
_TURN_TIMING_LINES = 500


def _origin_git(dirs: RunDirs, *args: str, env: dict[str, str] | None = None) -> str | None:
    """Run git on the run's own origin; its stdout, or None when it fails.

    Never on the agent's ``.git``: its config can name a command (``core.fsmonitor``,
    a filter driver, a hook), and the runner runs outside the sandbox. Hooks and
    fsmonitor are off here too. The origin is the case build's, though code that
    runs unsandboxed as the eval user (the hidden check imports the submission)
    could still edit it; that is the same user boundary as the check itself.
    """
    argv = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]
    argv += ["--git-dir", str(dirs.origin), *args]
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env or _base_env(),
            timeout=BUILD_TIMEOUT_SECS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    # rstrip only: a status line's first column is a space.
    return proc.stdout.rstrip() if proc.returncode == 0 else None


def _task_branch_state(
    dirs: RunDirs, base_sha: str | None, arm_started: float | None
) -> dict[str, Any]:
    """What the run left on its task branch, read from the origin the check judged.

    ``commit_done_s``: the branch tip's commit time minus the arm's start, or None
    when the tip is still the base (no commit). Git keeps whole seconds, and the
    agent sets the commit date, so it is a measure, never a verdict.
    ``git_show_stat``: ``git show --stat`` of the tip. ``git_diff_stat``: ``git diff
    --stat`` from the base to the tip, all the run's commits. ``git_status_short``: the
    repo's files against that tip, through a throwaway index, so untracked build
    output and uncommitted edits show; its first column is always blank.
    """
    ref = f"refs/heads/{TASK_BRANCH}"
    tip = _origin_git(dirs, "rev-parse", ref)
    commit_done_s = None
    if tip and base_sha and tip != base_sha and arm_started is not None:
        stamp = _origin_git(dirs, "log", "--no-show-signature", "-1", "--format=%ct", ref)
        if stamp and stamp.isdigit():
            commit_done_s = round(max(0.0, int(stamp) - arm_started), 1)
    stat = _origin_git(
        dirs,
        "show",
        "--no-show-signature",
        "--stat",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        ref,
    )
    diff_stat = None
    if tip and base_sha:
        # Every commit the run made, not only the tip's (a fix commit can hide the first).
        diff_stat = _origin_git(
            dirs, "diff", "--stat", "--no-color", "--no-ext-diff", base_sha, tip
        )
    status = None
    if tip and dirs.repo.is_dir():
        with tempfile.TemporaryDirectory(prefix="eval-index-") as tmp:
            env = {**_base_env(), "GIT_INDEX_FILE": str(Path(tmp) / "index")}
            if _origin_git(dirs, "read-tree", tip, env=env) is not None:
                status = _origin_git(
                    dirs,
                    "--work-tree",
                    str(dirs.repo),
                    "status",
                    "--short",
                    "--ignore-submodules=all",
                    env=env,
                )
    return {
        "commit_done_s": commit_done_s,
        "git_show_stat": None if stat is None else stat[:_GIT_STATE_CHARS],
        "git_diff_stat": None if diff_stat is None else diff_stat[:_GIT_STATE_CHARS],
        "git_status_short": None if status is None else status[:_GIT_STATE_CHARS],
    }


def _crew_run_state(dirs: RunDirs) -> dict[str, Any]:
    """A Crew run's prompt hashes and per-turn first-byte timing.

    Hashes only, never prompt text: under ``--use-operator-credentials`` a prompt
    carries the operator's memory. ``spec_prompt_sha256``: each agent spec's system
    prompt in the run's ``KIRO_HOME``. ``first_prompts``: per ACP session, the
    first prompt as the frame recorder kept it (secrets and the home path already
    scrubbed) and whether it holds a ``[TOOL NAMES]`` block. ``turn_timing``: the
    gateway's ``turn_timing`` lines, one field map per line.
    ``first_prompts`` is null if the Linux-only recorder wrote nothing (e.g. on
    macOS); ``tool_names`` is null if redaction leaves the block's presence unknown.
    """
    return {
        "spec_prompt_sha256": _spec_prompt_hashes(dirs),
        "first_prompts": _first_prompts(dirs.frames),
        "turn_timing": _turn_timing(dirs.crew),
    }


def _sha256(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _jsonl_objects(path: Path) -> list[dict[str, Any]]:
    """The JSON objects in *path*, one per line; none for a link or an unreadable file."""
    from kiro_crew.eval.arms import _json_line

    if path.is_symlink() or not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [obj for obj in map(_json_line, text.split("\n")) if obj is not None]


def _served_models(out: Path) -> list[str]:
    """Every model a Crew turn's footer names (``meta.turn_stats.model``), sorted.

    Read from the transcripts copied into *out*: the root chat and, for a conductor,
    each worker chat. A footer that names no model counts as ``""``.
    """
    from kiro_crew.history_late_results import merged

    models: set[str] = set()
    paths = [out / "transcript.jsonl"]
    crew = out / "crew"
    if crew.is_dir() and not crew.is_symlink():
        paths += sorted(crew.rglob("*.jsonl"))
    for path in paths:
        for row in merged(_jsonl_objects(path)):
            meta = row.get("meta")
            stats = meta.get("turn_stats") if isinstance(meta, dict) else None
            if isinstance(stats, dict):
                model = stats.get("model")
                models.add(model if isinstance(model, str) else "")
    return sorted(models)


def _spec_prompt_hashes(dirs: RunDirs) -> dict[str, str]:
    """Agent name -> sha256 of its spec's ``prompt``, for each spec the run's gateway wrote."""
    hashes: dict[str, str] = {}
    for path in sorted((dirs.kiro / "agents").glob("*.json")):
        if path.is_symlink():
            continue
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        prompt = spec.get("prompt") if isinstance(spec, dict) else None
        if isinstance(prompt, str):
            hashes[path.stem] = _sha256(prompt)
    return hashes


def _first_prompts(frames: Path) -> list[dict[str, Any]] | None:
    """Per ACP session, its first ``session/prompt``: sha256 and a ``[TOOL NAMES]`` flag.

    The flag is :func:`~kiro_crew.context_blocks.split_blocks`'s ``tool_names`` block,
    so a rule that only mentions ``[TOOL NAMES]`` mid-line does not count.
    """
    from kiro_crew.context_blocks import split_blocks

    paths = sorted(frames.glob("*.out.jsonl"))
    if not paths:
        return None
    firsts: dict[str, dict[str, Any]] = {}
    for path in paths:
        for frame in _jsonl_objects(path):
            params = frame.get("params")
            if frame.get("method") != "session/prompt" or not isinstance(params, dict):
                continue
            session = str(params.get("sessionId") or "")
            if session in firsts:
                continue
            blocks = params.get("prompt")
            texts = [
                b["text"]
                for b in (blocks if isinstance(blocks, list) else [])
                if isinstance(b, dict) and isinstance(b.get("text"), str)
            ]
            text = "".join(texts)
            tool_names: bool | None = "tool_names" in split_blocks(text)
            if not tool_names and "[REDACTED: credential]" in texts:
                tool_names = None
            firsts[session] = {
                "session": session,
                "sha256": _sha256(text),
                "tool_names": tool_names,
            }
    return list(firsts.values())


def _turn_timing(crew: Path) -> list[dict[str, str]]:
    """The gateway log's ``turn_timing`` lines as field maps, oldest first (capped)."""
    rows: list[dict[str, str]] = []
    for name in _GATEWAY_LOGS:
        path = crew / name
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            # "<time> INFO kiro_crew.turn_timing [PID n]: turn_timing k=v ..."
            head, marker, rest = line.partition(": turn_timing ")
            if marker and " kiro_crew.turn_timing " in head:
                rows.append(dict(p.split("=", 1) for p in rest.split() if "=" in p))
    return rows[-_TURN_TIMING_LINES:]


def _copy_out(dirs: RunDirs, dest: Path) -> None:
    """Copy the run's output; links are copied as links, never followed.

    The agent can write into the run directory, so a link it leaves (dangling, or
    to a file elsewhere) must neither fail the batch nor pull that file out.
    """
    if not dirs.out.is_dir():
        return
    try:
        shutil.copytree(
            dirs.out,
            dest,
            symlinks=True,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("result.json"),  # the runner's own file
        )
    except (shutil.Error, OSError):
        pass  # what could be copied is kept; result.json is written separately


def _write_record(out_dir: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Publish the run's ``result.json`` by atomic replacement.

    A link already at that name (the agent can write the run output that is copied
    next to it) is replaced as a link, never followed, so no other file is written.
    """
    run_dir = out_dir / "runs" / record["run_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    tmp = run_dir / f".result.json.{uuid.uuid4().hex}"
    tmp.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    replace_with_retry(tmp, run_dir / "result.json")
    return record


def _base_env() -> dict[str, str]:
    """The environment for the suite's own build, check and reference git work.

    Git's auto-maintenance is off: after a commit or push, git starts a DETACHED
    ``git maintenance run --auto``, which holds ``objects/maintenance.lock`` while a
    local clone of that repository copies ``objects/``; the lock is removed mid-copy
    and the clone dies with ENOENT. These repositories are throwaway, so nothing is lost.
    """
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TZ") if os.environ.get(k)}
    env.update(
        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="maintenance.auto", GIT_CONFIG_VALUE_0="false"
    )
    return env


# ---------- the batch ----------
def summarize(records: list[dict[str, Any]], ks: dict[str, int]) -> list[dict[str, Any]]:
    """One row per (arm, tier): counts, pass^k over cases, and medians of scored runs.

    *ks* is each case's requested number of runs: a case counts toward pass^k only when
    all of them happened and PASSED, so a VOID run or a batch that stopped early leaves
    it incomplete.
    """
    rows = []
    for arm, tier in sorted({(r["arm"], r["tier"]) for r in records}):
        mine = [r for r in records if r["arm"] == arm and r["tier"] == tier]
        scored = [r for r in mine if r["verdict"] != "VOID"]
        # Every requested run counts toward pass^k: a VOID run leaves its case incomplete.
        by_case: dict[str, list[str]] = {}
        for r in mine:
            by_case.setdefault(r["case"], []).append(r["verdict"])
        rows.append(
            {
                "arm": arm,
                "tier": tier,
                "runs": len(mine),
                "passed": sum(r["verdict"] == "PASSED" for r in mine),
                "failed": sum(r["verdict"] == "FAILED" for r in mine),
                "void": len(mine) - len(scored),
                "runs_with_asks": sum(r["asks"] >= 1 for r in scored),
                "cases": len(by_case),
                "cases_pass_k": sum(
                    len(vs) == ks.get(case, 0) and all(v == "PASSED" for v in vs)
                    for case, vs in by_case.items()
                ),
                "median_wall_s": _median([r["wall_s"] for r in scored]),
                "median_cost": _median([r["cost"] for r in scored]),
                "cost_unit": next((r["cost_unit"] for r in mine if r.get("cost_unit")), ""),
                "median_idle_after_done_s": _median([r["idle_after_done_s"] for r in scored]),
                # Partial credit: the share of hidden-check parts passed, so a run that
                # did some of a long case shows it even when it FAILED.
                "median_check_score": _median(
                    [(r.get("check") or {}).get("score") for r in scored]
                ),
            }
        )
    return rows


def _median(values: list[Any]) -> float | None:
    nums = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(nums), 2) if nums else None


def format_summary(rows: list[dict[str, Any]]) -> str:
    """The summary rows as a Markdown table."""
    head = "| arm | tier | runs | passed | failed | void | asked | pass^k cases | median wall s | median cost | median idle s | median check score |"
    lines = ["# kirocrew eval run: tasks", "", head, "|" + "---|" * 12]
    for r in rows:
        cost = "" if r["median_cost"] is None else f"{r['median_cost']} {r['cost_unit']}"
        lines.append(
            f"| {r['arm']} | {r['tier']} | {r['runs']} | {r['passed']} | {r['failed']} | {r['void']} "
            f"| {r['runs_with_asks']} | {r['cases_pass_k']}/{r['cases']} | {_cell(r['median_wall_s'])} "
            f"| {cost} | {_cell(r['median_idle_after_done_s'])} "
            f"| {_cell(r.get('median_check_score'))} |"
        )
    return "\n".join(lines)


def _cell(value: float | None) -> str:
    return "" if value is None else f"{value:g}"


def run_batch(
    cases: list[Case],
    arms: list[Arm],
    repeat: int | None,
    eval_root: Path,
    out_dir: Path,
    suite_dir: Path,
    models: dict[str, str],
    source_env: dict[str, str],
    keep_logs: bool = False,
) -> list[dict[str, Any]]:
    """Every run of the batch, repeat by repeat, so a slow arm does not bunch its runs.

    The suite (cases, hidden checks, ``lib/``) is fingerprinted first and after every
    run. A run that changed it is VOID, and the batch stops there: the agent and the
    hidden check run as the eval user, so a run could otherwise rewrite the grader
    every later run is judged by. *models* is each arm's model pin, by arm name.
    """
    records: list[dict[str, Any]] = []
    expected = suite_digest(suite_dir)
    ks = requested_runs(cases, repeat)
    for index in range(1, max(ks.values(), default=0) + 1):
        for case in cases:
            if index > ks[case.id]:
                continue
            for arm in arms:
                more = {"keep_logs": True} if keep_logs else {}
                model = models.get(arm.name, "")
                record = run_one(
                    case, arm, index, eval_root, out_dir, suite_dir, model, source_env, **more
                )
                records.append(record)
                if _suite_changed(suite_dir, expected):
                    record.update(
                        verdict="VOID", reason="audit: the case suite changed during this run"
                    )
                    _write_record(out_dir, record)
                    print("Stopped: the case suite changed during a run.", file=sys.stderr)
                    return records
    return records


def _suite_changed(suite_dir: Path, expected: str) -> bool:
    """Whether the suite fingerprints differently from *expected*; a file it cannot read counts."""
    try:
        return suite_digest(suite_dir) != expected
    except OSError:
        return True


def requested_runs(cases: list[Case], repeat: int | None) -> dict[str, int]:
    """Runs per case: ``--repeat`` when given, else the case's tier k (§3.1)."""
    return {c.id: repeat or int(TIERS[c.tier]["k"]) for c in cases}


def suite_digest(suite_dir: Path) -> str:
    """A fingerprint of every file in the suite, bytecode caches included.

    The checks run with ``-B`` and a private pycache prefix, so no cache appears
    here on its own; one that does was planted, and changes the fingerprint.
    """
    import hashlib

    digest = hashlib.sha256()
    for path in sorted(suite_dir.rglob("*")):
        if not path.is_file():
            continue
        digest.update(str(path.relative_to(suite_dir)).encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def resolve_harnesses(value: str) -> list[Arm]:
    """``all`` or a comma list of arm names; raises ValueError on an unknown one."""
    names = list(ARMS) if value == "all" else [n.strip() for n in value.split(",") if n.strip()]
    unknown = [n for n in names if n not in ARMS]
    if unknown or not names:
        raise ValueError(
            f"unknown harness {', '.join(unknown) or value!r}; choose from {', '.join(ARMS)} or all"
        )
    return [ARMS[n] for n in dict.fromkeys(names)]


def resolve_suite(value: str) -> Path:
    """``tasks`` (``evals/tasks`` under the current directory) or a suite directory."""
    path = Path("evals/tasks") if value == "tasks" else Path(value).expanduser()
    return path.resolve()
