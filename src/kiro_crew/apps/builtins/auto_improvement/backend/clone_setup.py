"""Validate a GitHub/GitLab repo URL, clone it with push DISABLED, enumerate its branches.

This is the front door of a run: the user names a repository here, and the
push-disable performed at clone time is the app's #1 safety control — the spine
refuses to run against a clone whose push remote is live.

Ported from the upstream module: the internal-host allowlist entry, the internal
SSH URL construction, and the CloudFarm code path are removed. Accepted hosts are
`github.com`, `gitlab.com`, and any self-managed GitLab host the operator
allowlisted in ``dashboard.gitlab_hosts`` (the gateway's own allowlist — see
:func:`_gitlab_hosts`). The clone URL is always rebuilt from validated
components (never raw user text) so it is safe as a single git argv element.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import unquote, urlparse

from kiro_crew.config.paths import data_home
from kiro_crew.git_tmp_packs import reap_stale_tmp_packs
from kiro_crew.hooks import is_unc_shape
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.platform.context import redact_via_context
from kiro_crew.platform_compat import (
    IS_WINDOWS,
    first_linked_ancestor,
    is_link_or_junction,
    rmtree_force,
)
from kiro_crew.sandbox import (
    _LAUNCHER_SCRIPT_SUFFIX,
    _SANDBOX_ARTIFACT_PREFIX,
    LAUNCHER_EXIT_PREFIXES,
)
from kiro_crew.subprocess_utf8 import UTF8_TEXT

from ..profiles import GITHUB_HOSTS as _GITHUB_HOSTS
from ..profiles.gitlab_repo.glab_cli import GITLAB_SAAS_HOSTS as _GITLAB_SAAS_HOSTS
from ..profiles.gitlab_repo.glab_cli import glab_prefers_ssh as _glab_prefers_ssh
from ..profiles.gitlab_repo.glab_cli import host_pinned_env as _glab_host_pinned_env
from ..spine.git_safety import GIT_SAFE_CONFIG, hook_off_args, require_pinned

#: Alias the ONE shared safe-config so this helper cannot drift from the others (the
#: structural test in `test_dogfood_learnings_clone` asserts identity). See `backend/commit.py`.
_GIT_SAFE_CONFIG = GIT_SAFE_CONFIG

logger = logging.getLogger(__name__)

#: git's access-rights advisory, printed after EVERY transport or auth fatal. It names
#: no cause, so a summary that keeps it reports "and the repository exists." instead
#: of the ``Permission denied (publickey).`` line printed above it.
_GIT_ADVISORY = re.compile(
    r"^(?:Please make sure you have the correct access rights|and the repository exists\.?)\s*$"
)

#: The progress line ``git clone`` prints first, even when stderr is not a TTY. It
#: names the absolute scratch path and says nothing about the failure, and kept, it
#: would push a single ``fatal:`` cause past the caller's length bound.
_GIT_CLONE_PROGRESS = re.compile(r"^Cloning into (?:bare repository )?'.*'\.\.\.\s*$")

#: How many diagnostic lines a git failure summary keeps, counted from the end.
_GIT_SUMMARY_LINES = 2


def _git_stderr_summary(stderr: str | None) -> str:
    """git's diagnosis from stderr, advisory removed; callers redact it before bounding it.

    Blank lines, the advisory block and the clone progress line are dropped. A first
    ``fatal:`` line outside the last ``_GIT_SUMMARY_LINES`` left is returned alone (a failed
    checkout ends on a recovery hint); else those are space-joined, or the raw last line kept.
    """
    lines = [ln.strip() for ln in (stderr or "").strip().splitlines()]
    kept = [
        ln
        for ln in lines
        if ln and not _GIT_ADVISORY.match(ln) and not _GIT_CLONE_PROGRESS.match(ln)
    ]
    tail = kept[-_GIT_SUMMARY_LINES:] or lines[-1:]
    fatal = next((ln for ln in kept if ln.startswith("fatal:") and ln not in tail), "")
    return fatal or " ".join(tail)


def _git_cwd(repo: Path | str) -> str:
    """The ONE path a host-side git spawn names as both ``-C`` and ``cwd=``.

    ``-C`` fixes the tree git reads; ``cwd=`` fixes the child's working directory, which
    would otherwise be inherited from the gateway -- the one thing about a host-side spawn
    that must never be ambient. Absolute, because git resolves ``-C`` against the child's
    cwd: a relative path handed to both would be applied twice.
    """
    return str(Path(repo).absolute())


#: Allowlists, never a denylist (defense in depth for SSRF). Exact-match only, so
#: suffix lookalikes (``evil-gitlab.com``) and subdomain confusion
#: (``gitlab.com.evil.com``) both fail.

PROVIDER_GITHUB = "github"
PROVIDER_GITLAB = "gitlab"

#: https://github.com/<owner>/<repo>[.git][/...]
_GITHUB_RE = re.compile(
    r"^https://(?:www\.)?github\.com/(?P<owner>[A-Za-z0-9._-]{1,100})"
    r"/(?P<repo>[A-Za-z0-9._-]{1,100}?)(?:\.git)?(?:/.*)?$"
)
#: The characters one GitLab namespace/project segment may hold. GitLab nests groups,
#: so the full project path is a '/'-joined run of segments (group/subgroup/project).
_GITLAB_SEGMENT_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-"
)
_GITLAB_SEGMENT_MAX = 100


def _is_gitlab_segment(seg: str) -> bool:
    """True when ``seg`` is 1-100 characters, all from :data:`_GITLAB_SEGMENT_CHARS`."""
    return 0 < len(seg) <= _GITLAB_SEGMENT_MAX and all(c in _GITLAB_SEGMENT_CHARS for c in seg)


def _keep_allowed(text: str, allowed: frozenset[str], sep: str) -> str:
    """``text`` with every run of characters outside ``allowed`` replaced by one ``sep``."""
    out: list[str] = []
    in_run = False
    for ch in text:
        if ch in allowed:
            out.append(ch)
            in_run = False
        elif not in_run:
            out.append(sep)
            in_run = True
    return "".join(out)


#: The separator of a URL PATH (always '/', on every OS) — never a filesystem path.
_URL_SEP = "/"
_MAX_URL_LEN = 400

#: The cross-cutting push-disable sentinel — matches the spine's isolation check.
DISABLED_NO_PUSH = "DISABLED_NO_PUSH"

_GIT_REPOSITORY_ENV_KEYS = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_CONFIG",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_SYSTEM",
        "GIT_DIR",
        "GIT_GRAFT_FILE",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE",
        "GIT_TEMPLATE_DIR",
        "GIT_WORK_TREE",
    }
)


def _git_env(*, network_protocol: str = "") -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in _GIT_REPOSITORY_ENV_KEYS
        and not key.startswith("GIT_CONFIG_KEY_")
        and not key.startswith("GIT_CONFIG_VALUE_")
    }
    env.update(
        {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_ALLOW_PROTOCOL": network_protocol,
        }
    )
    if not network_protocol:
        env.update(
            {
                "GIT_PROTOCOL_FROM_USER": "0",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_NO_REPLACE_OBJECTS": "1",
            }
        )
    return env


def _remote_git_auth(protocol: str, host: str) -> tuple[list[str], dict[str, str]]:
    env = _git_env(network_protocol=protocol)
    if host not in _GITHUB_HOSTS:
        return [
            "-c",
            "credential.helper=!glab auth git-credential",
        ], _glab_host_pinned_env(env, host)
    return ["-c", "credential.helper=!gh auth git-credential"], env


class IsolationProbeError(RuntimeError):
    """The push-isolation probe COULD NOT RUN — its sandbox launcher failed.

    Raised instead of the fail-closed ``False`` because the two nonzero exits
    mean opposite things: a probe that RAN and found a live url is a repository
    problem ("re-run repository setup" fixes it), while a probe whose launcher
    died before ``git`` executed says nothing about the remotes and setup
    cannot fix it. Subclasses ``RuntimeError`` so the run-start route's
    existing handler surfaces the message verbatim instead of a 500.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(
            "the push-isolation probe could not run: the sandbox launcher "
            "failed before git executed"
            + (f" ({detail})" if detail else "")
            + " — the clone's remote urls were never read, so this is a "
            "sandbox failure, not a live push url; fix the sandbox (see the "
            "gateway log) rather than re-running repository setup"
        )
        self.detail = detail


#: Signatures only the namespace-sandbox launcher emits on stderr, matched
#: STRUCTURALLY so repository-influenced text cannot satisfy them: a repo may legally be NAMED
#: ``kirocrew_sandbox_x`` (``_GITHUB_RE`` admits ``_``), which puts that
#: substring into the clone PATH that git echoes on path-printing fatals — so
#: the script-filename marker only counts inside a real Python traceback frame
#: (``File "…kirocrew_sandbox_….py"`` plus the ``Traceback`` banner, a shape
#: git never prints), and the launcher's deliberate refusal prefixes must
#: START a stderr line (owner/repo names cannot contain a space or colon, so
#: no echoed path can begin a line with ``sandbox: ``). ``sandbox: WARNING``
#: is deliberately NOT classified: the launcher warns and then still runs the
#: command, so a warning can coexist with git's own exit code and must not
#: reclassify it. The prefixes are owned by ``kiro_crew.sandbox`` — the module
#: that generates the launcher — so this classifier and the gateway's own
#: launcher-refusal reader cannot disagree about what the launcher says, and
#: the one tuple is pinned against the generated launcher by a round-trip test
#: so it cannot drift silently.
_LAUNCHER_EXIT_PREFIXES = LAUNCHER_EXIT_PREFIXES
#: Built from ``sandbox``'s own tempfile prefix and suffix rather than repeating them,
#: for the same reason :data:`_LAUNCHER_EXIT_PREFIXES` is imported: the module that
#: GENERATES the launcher owns what its filename looks like, and a copy here goes quiet
#: on a rename -- the classifier stops recognising real launcher deaths and falls back to
#: the misleading push-isolation refusal this pairing exists to prevent. Escaped because
#: both values are literal filename text, not pattern syntax.
_LAUNCHER_TRACEBACK_RE = re.compile(
    r'^\s*File "[^"\n]*'
    + re.escape(_SANDBOX_ARTIFACT_PREFIX)
    + r'[^"\n]*'
    + re.escape(_LAUNCHER_SCRIPT_SUFFIX)
    + '"',
    re.MULTILINE,
)


def _launcher_failure_detail(stderr: str) -> str | None:
    """The bounded, redacted detail line when *stderr* shows the sandbox
    launcher itself failed, else ``None`` (the exit code is git's own)."""
    lines = [line.strip() for line in stderr.strip().splitlines() if line.strip()]
    launcher_failed = any(line.startswith(_LAUNCHER_EXIT_PREFIXES) for line in lines) or (
        "Traceback (most recent call last)" in stderr
        and _LAUNCHER_TRACEBACK_RE.search(stderr) is not None
    )
    if not launcher_failed:
        return None
    # The surfaced message carries only a bounded tail; the full (redacted,
    # bounded) stderr goes to the log here, at the one classification site, so
    # "see the gateway log" in the raised message is a promise that is kept.
    logger.error(
        "push-isolation probe could not run — sandbox launcher stderr (redacted): %s",
        redact_via_context(stderr.strip())[:2000],
    )
    # The last line is the significant one for both failure shapes: a Python
    # traceback ends with the exception ("ModuleNotFoundError: ..."), and the
    # launcher's own sys.exit messages lead with their prefix.
    tail = lines[-1] if lines else ""
    # Redact BEFORE the bound, same as every stderr surface in this module.
    return redact_via_context(tail)[:200]


def _origin_urls(repo: Path, *, push: bool) -> list[str] | None:
    """Read origin's fetch/push urls from the clone's local config, as data.

    Returns the url list, ``[]`` when the key is absent, or ``None`` for an
    ambiguous git failure (callers fail closed on ``None``). Raises
    :class:`IsolationProbeError` for the one nonzero exit that is NOT evidence
    about the remotes at all: a namespace-sandbox launcher dying before git
    executed, identified by the launcher's own stderr signature. This module
    spawns git directly, so no launcher exists in this probe's chain on a
    stock install — the signature appears only on deployments that route the
    gateway's subprocesses through the sandbox, where every ``git remote
    get-url`` probe carries the launcher's traceback, and the classification is
    inert everywhere else because the structural matching in
    :func:`_launcher_failure_detail` cannot be satisfied by git's own output.
    Collapsing that crash into the fail-closed path would report "push is not
    disabled" for a clone whose remotes were never read — a misleading 409.
    """
    key = "remote.origin.pushurl" if push else "remote.origin.url"
    return _local_config_values(repo, key)


def _local_config_values(repo: Path, key: str) -> list[str] | None:
    """Every value of ``key`` in the clone's local config; same contract as
    :func:`_origin_urls`."""
    where = _git_cwd(repo)
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                where,
                *_GIT_SAFE_CONFIG,
                "config",
                "--local",
                "--no-includes",
                "--get-all",
                key,
            ],
            capture_output=True,
            timeout=30,
            shell=False,
            env=_git_env(),
            cwd=where,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        detail = _launcher_failure_detail(proc.stderr or "")
        if detail is not None:
            raise IsolationProbeError(detail)
    if proc.returncode == 1:
        return []
    if proc.returncode != 0:
        return None
    return [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]


def _repository_is_safe(repo: Path) -> bool:
    """True iff the clone's Git metadata and local config are safe to reuse.

    Fails CLOSED (``False``) for ambiguous git errors and for any unsafe
    filesystem shape, but raises :class:`IsolationProbeError` when the
    unsafe-keys probe's sandbox launcher died before git executed — a crashed
    launcher exits 1, indistinguishable from git's own "no unsafe keys", so
    reading the exit code alone would report an unscanned config as safe (the
    one probe in the isolation chain that would otherwise fail OPEN).
    """
    git_dir = repo / ".git"
    if first_linked_ancestor(git_dir) or is_link_or_junction(git_dir):
        return False
    if not git_dir.is_dir():
        return False
    for directory in (
        git_dir / "objects",
        git_dir / "objects" / "info",
        git_dir / "info",
    ):
        if first_linked_ancestor(directory) or is_link_or_junction(directory):
            return False
    for forbidden in (
        git_dir / "commondir",
        git_dir / "config.worktree",
        git_dir / "objects" / "info" / "alternates",
        git_dir / "objects" / "info" / "http-alternates",
        git_dir / "info" / "grafts",
    ):
        if os.path.lexists(forbidden):
            return False
    object_dir = git_dir / "objects"
    errors: list[OSError] = []
    for current, directories, files in os.walk(
        git_dir, topdown=True, followlinks=False, onerror=errors.append
    ):
        current_path = Path(current)
        for name in directories:
            if is_link_or_junction(current_path / name):
                return False
        for name in files:
            path = current_path / name
            if is_link_or_junction(path):
                return False
            try:
                metadata = path.lstat()
            except OSError:
                return False
            if not stat.S_ISREG(metadata.st_mode):
                return False
            if not path.is_relative_to(object_dir) and metadata.st_nlink != 1:
                return False
    if errors:
        return False

    unsafe_keys = (
        r"^(include\.path|includeif\..*\.path|"
        r"url\..*\.(insteadof|pushinsteadof)|"
        r"credential\..*|"
        r"core\.(alternaterefscommand|askpass|attributesfile|editor|excludesfile|fsmonitor|"
        r"gitproxy|hookspath|pager|sshcommand|worktree)|"
        r"diff\..*|difftool\..*|"
        r"filter\..*\.(clean|process|smudge)|gpg\..*|"
        r"merge\..*\.driver|mergetool\..*|sequence\.editor|ssh\..*|"
        r"https?\..*|protocol\..*|"
        r"remote\..*\.(proxy|receivepack|uploadpack)|"
        r"extensions\.worktreeconfig)$"
    )
    where = _git_cwd(repo)
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                where,
                *_GIT_SAFE_CONFIG,
                "config",
                "--local",
                "--no-includes",
                "--name-only",
                "--get-regexp",
                unsafe_keys,
            ],
            capture_output=True,
            timeout=30,
            shell=False,
            env=_git_env(),
            cwd=where,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        # Exit 1 means "no unsafe keys" only when git itself ran. A sandbox
        # launcher that dies before git executes also exits 1, so reading the
        # exit code alone makes this the one probe in the isolation chain that
        # fails OPEN during a launcher outage: metadata unsafety
        # becomes invisible exactly when the host cannot run the probes. Same
        # classifier as :func:`_origin_urls` — the structural stderr match is
        # what keeps git's own output unable to satisfy it, and the raise says
        # "the probe could not run" instead of an isolation verdict.
        detail = _launcher_failure_detail(proc.stderr or "")
        if detail is not None:
            raise IsolationProbeError(detail)
    return proc.returncode == 1


_UNSAFE_CLONE_RETENTION = 3


def _prune_unsafe_clone_retirements(parent: Path, repo_name: str, current: Path) -> None:
    """Keep the current incident plus the two newest prior retired clones."""
    prefix = f".{repo_name}.unsafe-"
    try:
        candidates = [
            path
            for path in parent.iterdir()
            if path.name.startswith(prefix)
            and path != current
            and not is_link_or_junction(path)
            and path.is_dir()
        ]
        candidates.sort(key=lambda path: path.lstat().st_mtime_ns, reverse=True)
    except OSError:
        logger.warning("could not inventory retired clones under %s", parent)
        return
    for stale in candidates[_UNSAFE_CLONE_RETENTION - 1 :]:
        if not rmtree_force(stale):
            logger.warning("could not prune retired clone %s", stale)


def _retire_unsafe_clone(repo: Path) -> Path | None:
    """Atomically remove an unsafe clone from its canonical name without Git.

    This is an incident boundary, not setup recovery: it runs only when a clone that
    was safe before an agent/build step fails validation afterwards. Renaming the root
    directory does not dereference the now-hostile Git metadata, prevents a later run
    from adopting a rejected provisional commit, and preserves bytes for diagnosis.
    """
    repo = Path(repo)
    parent = repo.parent
    if (
        first_linked_ancestor(parent)
        or is_link_or_junction(parent)
        or is_link_or_junction(repo)
        or not repo.is_dir()
    ):
        return None
    container = parent / f".{repo.name}.unsafe-{secrets.token_hex(8)}"
    retired = container / repo.name
    try:
        if os.name == "nt":
            # mkdir is the no-replace reservation. Windows rename cannot replace a
            # non-empty destination and never follows a destination symlink.
            container.mkdir(mode=0o700)
            os.rename(repo, retired)
        else:
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
            parent_fd = os.open(parent, flags)
            container_fd = -1
            try:
                os.mkdir(container.name, mode=0o700, dir_fd=parent_fd)
                container_fd = os.open(container.name, flags, dir_fd=parent_fd)
                # Both names are descriptor-relative. If a same-UID racer creates
                # `retired` first, rename either replaces only that directory entry
                # (never its target) or fails on a non-empty directory.
                os.rename(
                    repo.name,
                    repo.name,
                    src_dir_fd=parent_fd,
                    dst_dir_fd=container_fd,
                )
            finally:
                if container_fd >= 0:
                    os.close(container_fd)
                os.close(parent_fd)
    except OSError:
        logger.exception("could not retire unsafe clone %s", repo)
        try:
            container.rmdir()
        except OSError:
            pass
        return None
    _prune_unsafe_clone_retirements(parent, repo.name, container)
    return retired


#: The quarantine markers' root: a TOP-LEVEL crew-home leaf, not a path under
#: ``apps/auto-improvement/data/``. Two structural reasons.
#:
#: The leaf is bind-masked from every agent sandbox (``sandbox._CREW_HIDDEN_LEAVES``) and
#: fenced from agent file tools (``security.sensitive_home_dirs``), which is what makes the
#: marker something an agent cannot plant, rewrite or delete. Nothing inside a sandbox reads
#: it -- the marker is written and read host-side by this module -- so HIDDEN is the right
#: disposition of the three that list offers.
#:
#: A mask covers the name it is bound over, not that name's ancestors, so a leaf under
#: ``apps/auto-improvement/data/`` would sit beneath a directory an agent CAN rename, taking
#: the mount with it. At the top level the only ancestors are the data home and ``$HOME``,
#: the residual every other fenced leaf already stands on. This mirrors
#: ``aws_control.storage.STAGING_DIR_LEAF``, top-level for exactly this reason.
_QUARANTINE_DIR_LEAF = "quarantined-clones"


def _quarantine_root() -> Path | None:
    """The masked directory quarantine markers live in, or ``None`` if it is unusable.

    On a sandboxed host this exists before any agent runs: the sandbox materialises it ahead
    of every namespace spawn (``sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES``), because a mask
    can only bind over a name that exists. The ``mkdir`` here therefore matters only where
    nothing is masking anything -- sandbox off, or Windows.

    The root itself must be a REAL directory: a link planted at the root would put every
    marker outside the fence, and no per-marker check can see that. Same guard
    ``aws_control.storage._preview_staging_parent`` stands on.

    IT MUST ALSO PROVE IT IS WRITABLE, by creating and removing a probe entry. A root that
    exists and can be READ but not written is the one state where this guard fails OPEN: the
    marking open fails, so nothing is recorded, while the reuse check finds no marker and
    certifies the clone -- the poisoned tree is then reused with both halves of the mechanism
    reporting nothing wrong. Proving writability at every call collapses that case into a
    refusal, because the same root that could not take the write cannot pass the probe either.
    ``os.access`` is not enough: it answers from the permission bits and is wrong under an ACL
    or a read-only mount. Raised by the GPT review of this branch.
    """
    root = data_home() / _QUARANTINE_DIR_LEAF
    try:
        if is_link_or_junction(root) or first_linked_ancestor(root):
            logger.error("quarantine marker root %s is under a link; refusing to use it", root)
            return None
        mkdirs_owner_only(root)
        if is_link_or_junction(root):
            return None
        probe = root / f".probe-{secrets.token_hex(8)}"
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        probe.unlink()
    except OSError:
        logger.exception("quarantine marker root %s is not usable for recording", root)
        return None
    return root


def _quarantine_marker(repo: Path) -> Path | None:
    """Where the refusal-to-reuse marker for *repo* lives, or ``None`` if unusable.

    Keyed by the HASH of the clone's absolute path, so the name cannot be steered by a
    repository name: it is fixed-length, has no separators to traverse with, and cannot
    collide with another clone's marker.
    """
    root = _quarantine_root()
    if root is None:
        return None
    digest = hashlib.sha256(str(repo.absolute()).encode("utf-8", "surrogateescape")).hexdigest()
    return root / f"{digest}.json"


def _mark_clone_quarantined(repo: Path, reason: str) -> Path | None:
    """Persist "this clone must never be reused". The marker path, or ``None``.

    WRITTEN BEFORE RETIREMENT IS ATTEMPTED, not after it fails. :func:`_retire_unsafe_clone`
    renaming the tree aside is the primary guard and needs no marker, because a clone renamed
    away from its canonical name is not found and not reused. The marker covers the window
    that guard cannot: the caller persists it first, so a process that dies between the two
    steps, or a rename that fails outright, still leaves a durable refusal behind rather than a
    poisoned tree sitting at the name the next run looks up. A marker whose clone is retired or
    removed clears itself, which is what the next paragraph is about.

    WHEN IT CLEARS is the question a persisted latch has to answer, and this one answers it
    structurally rather than on a timer or an event: the marker names a specific DIRECTORY, so
    :func:`_clone_is_quarantined` reports it only while that directory still exists. A later
    successful retirement, or an operator removing the tree, therefore clears the guard as a
    side effect of removing the thing it guards -- there is no state where the bytes are gone
    and the refusal outlives them, and none where the bytes are present and the refusal has
    expired.

    ``O_EXCL``, NEVER ``O_TRUNC``: this open must not be able to shorten an existing file, so
    the truncating flag is simply not in the set. An existing ENTRY at the marker name is then
    not a failure but the guard already standing, and it is reported as such.

    THE TWO SIDES MUST AGREE ON WHAT "PRESENT" MEANS, which is why the reader below uses
    ``lstat`` and not ``exists``. A DANGLING SYMLINK is an existing entry to this open --
    ``O_CREAT|O_EXCL`` refuses it -- and an absent file to ``exists``. Split that way, a
    planted dangling link would make marking report success while the guard read no marker at
    all. Raised by the GPT review of this branch.

    Best-effort by construction: if even this write fails there is nothing further to try, and
    the caller logs that the clone is unsafe in place.
    """
    marker = _quarantine_marker(repo)
    if marker is None:
        return None
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    body = json.dumps({"clone": str(repo.absolute()), "reason": reason}, ensure_ascii=True)
    try:
        fd = os.open(marker, flags, 0o600)
        try:
            os.write(fd, body.encode("ascii", "replace")[:4096])
        finally:
            os.close(fd)
    except FileExistsError:
        return marker  # an entry already stands here; presence is the signal, not contents
    except OSError:
        logger.exception("could not mark clone %s as quarantined", repo)
        return None
    return marker


def _clone_is_quarantined(repo: Path) -> bool:
    """Is *repo* marked unreusable AND still the tree that was marked?

    ``lstat`` rather than ``exists``: the question is whether an ENTRY stands at the marker
    name, not whether it resolves to a readable file -- see
    :func:`_mark_clone_quarantined` for why the two sides have to agree. Anything at that
    name counts, so a planted entry can only make this MORE conservative: it reports the
    clone quarantined, which refuses it.

    Fails CLOSED on an unusable root, and on an ``lstat`` that raises for any reason other
    than absence: "I could not look" is not "I looked and it was clean". A marker whose clone
    is gone is stale -- that is how the guard clears -- and it is removed on the way past so
    the directory does not accumulate one file per clone the app has ever retired.
    """
    marker = _quarantine_marker(repo)
    if marker is None:
        return True  # the guard cannot be consulted, so do not certify the clone
    try:
        os.lstat(marker)
    except FileNotFoundError:
        return False
    except OSError:
        logger.exception("could not read the quarantine marker for %s", repo)
        return True
    try:
        if repo.exists():
            return True
    except OSError:
        logger.exception("could not stat the quarantined clone %s", repo)
        return True
    try:
        marker.unlink()
    except OSError:
        logger.warning("could not prune the stale quarantine marker %s", marker)
    return False


def _push_disabled(repo: Path) -> bool:
    return _origin_urls(repo, push=True) == [DISABLED_NO_PUSH] and _origin_urls(
        repo, push=False
    ) == [DISABLED_NO_PUSH]


def _repository_is_isolated(repo: Path) -> bool:
    """True only when metadata/config is safe and every origin URL is disabled.

    Fails CLOSED (``False``) for ambiguous git errors, but raises
    :class:`IsolationProbeError` when the probe's sandbox launcher crashed
    before git executed — that exit is not evidence about the remotes, and
    reporting it as "push is not disabled" would hide the real failure. Both
    outcomes refuse to start; only the surfaced reason differs.
    """
    return _repository_is_safe(repo) and _push_disabled(repo)


#: Local git config key holding which project a clone was made from. `_disable_push`
#: replaces both origin urls with the sentinel, so after setup the origin cannot say
#: which repository the clone holds; this key does. It stores a digest, not the url, so
#: agent-run Bash in the clone cannot read the real remote from git (see `_ok`).
_CLONE_IDENTITY_KEY = "kirocrew.cloneidentity"

#: Local git config key a clone carries when it was made over HTTPS after ssh refused to
#: authenticate, so reusing it keeps giving the HTTPS url to later fetches and pushes. Any
#: value it holds only picks between the two urls of the same validated repository.
_CLONE_TRANSPORT_KEY = "kirocrew.clonetransport"


def _clone_identity(spec: CloneSpec) -> str:
    """The digest a clone of ``spec`` records. Lower-cased: both forges fold case."""
    return hashlib.sha256(f"{spec.host}/{spec.path}".lower().encode("utf-8")).hexdigest()


def _record_local_value(repo: Path, key: str, value: str) -> bool:
    """Write ``value`` as the clone's only local value of ``key``. True on success."""
    where = _git_cwd(repo)
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                where,
                *_GIT_SAFE_CONFIG,
                "config",
                "--local",
                "--no-includes",
                "--replace-all",
                key,
                value,
            ],
            capture_output=True,
            timeout=30,
            shell=False,
            env=_git_env(),
            cwd=where,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    try:
        return proc.returncode == 0 and _local_config_values(repo, key) == [value]
    except IsolationProbeError:
        return False


@dataclass
class CloneSpec:
    """The validated, derived clone target, built only from validated components."""

    display: str  # human label: the full project path (owner/repo or group/sub/project)
    clone_url: str  # the URL git clones FROM (https, or scp-like ssh)
    dir_name: str  # local dir name under scratch
    provider: str  # PROVIDER_GITHUB | PROVIDER_GITLAB
    host: str  # canonical network host, with :port when non-443
    path: str  # full project path, '/'-separated, no .git


def _gitlab_hosts() -> frozenset[str]:
    """The operator's self-managed GitLab allowlist (``dashboard.gitlab_hosts``).

    Reuses the gateway's allowlist (``dashboard.source_providers.hosts``) rather than
    growing a second list here: the cached snapshot while it is fresh, else one
    blocking config read (this validator already blocks on DNS). Imported lazily
    because this module is also imported by the MCP server. Callers check the SaaS
    hosts first, so a github.com or gitlab.com URL never reaches this. Fails closed
    to an empty set on any import or read error.
    """
    try:
        from kiro_crew.dashboard.source_providers.hosts import gitlab_hosts_blocking

        return frozenset(gitlab_hosts_blocking())
    except Exception:
        logger.debug("self-managed GitLab allowlist unavailable", exc_info=True)
        return frozenset()


def _host_candidate(host: str, port: int | None) -> str:
    """``host`` or ``host:port`` in the allowlist's canonical spelling.

    An explicit :443 is treated as absent, matching the gateway's source-provider
    matcher, so the same URL resolves identically on both sides. An entry without
    a port never authorizes an arbitrary port on the same host.
    """
    return f"{host}:{port}" if port and port != 443 else host


#: Longest accepted GitLab ``host/path``. The same as the longest GitHub ``owner/repo``
#: (39 + 1 + 100), so every name derived from a target (clone directory, workspace key,
#: chat session key) stays within the limits GitHub targets already fit.
_GITLAB_DISPLAY_MAX = 140


def _gitlab_dir_name(host: str, path: str) -> str:
    """A bounded clone directory name for a GitLab project, unique per host and path.

    Starts with ``gitlab+``, and ``+`` is a character no GitHub owner or repository name
    (nor the rest of this name) can hold, so it can never equal a GitHub ``owner--repo``
    name; it
    ends with a digest of the lower-cased ``host/path`` (GitLab paths are
    case-insensitive), so two projects whose readable parts fold together stay apart.
    """
    readable = _keep_allowed(f"{host}--{path}", _GITLAB_SEGMENT_CHARS, "--").strip("-.")
    # 128 bits: wide enough that no two projects share a name, short enough that the
    # longest accepted host/path still fits a 255-byte file name.
    digest = hashlib.sha256(f"{host}/{path}".lower().encode("utf-8")).hexdigest()[:32]
    return f"gitlab+{readable}--{digest}"


def _parse_gitlab_path(raw_path: str) -> str:
    """The full validated project path from a GitLab URL path, or ``""``.

    Supports nested groups (group/subgroup/project). Cut at GitLab's reserved
    ``/-/`` marker so a deep link (…/-/tree/main) still names its project — the
    GitHub regex ignores trailing segments the same way. ``.git`` is stripped from
    the last segment only; ``.``/``..`` are refused because the path becomes a
    local directory name.
    """
    trimmed = raw_path.split("/-/", 1)[0]
    segments = trimmed.strip(_URL_SEP).split(_URL_SEP)
    if segments and segments[-1].endswith(".git"):
        segments[-1] = segments[-1][: -len(".git")]
    if len(segments) < 2:
        return ""
    for seg in segments:
        if seg in {".", ".."} or not _is_gitlab_segment(seg):
            return ""
    return "/".join(segments)


def _gh_prefers_ssh() -> bool:
    """True iff the ``gh`` CLI uses SSH for git against github.com.

    The host-scoped setting is checked first because it is commonly per-host: on
    the dev host this was written against, the global default is ``https`` while
    github.com is explicitly ``ssh``, and reading only the global value would pick
    a transport that cannot authenticate a private clone.
    """
    if shutil.which("gh") is None:
        return False
    for args in (
        ["gh", "config", "get", "git_protocol", "-h", "github.com"],
        ["gh", "config", "get", "git_protocol"],
    ):
        try:
            proc = subprocess.run(args, capture_output=True, timeout=15, **UTF8_TEXT)
        except (OSError, subprocess.SubprocessError):
            return False
        value = (proc.stdout or "").strip().lower()
        if proc.returncode == 0 and value:
            return value == "ssh"
    return False


def _https_clone_url(host: str, path: str) -> str:
    """The HTTPS clone address of a validated forge host and project path."""
    return f"https://{host}/{path}.git"


#: ssh's own refusals: the server took none of the keys offered, or its host key could not
#: be verified. Either way ssh cannot authenticate from this host, while the same
#: repository may still clone over HTTPS (any public repo, or a private one through the
#: CLI's HTTPS login). Other ssh failures (no network, no such repository) are reported
#: as they are.
_SSH_AUTH_REFUSED = re.compile(
    r"^\S+: Permission denied \([\w,-]+\)\.\s*$|^Host key verification failed\.\s*$",
    re.MULTILINE,
)


def _clone_attempts(spec: CloneSpec) -> list[str]:
    """The urls a fresh clone tries, in order: ``spec.clone_url``, then HTTPS for ssh.

    The ssh address exists only because ``gh`` or ``glab`` prefers ssh, and the person
    typed an HTTPS one, so after an ssh refusal the clone is tried once over HTTPS. Both
    are built from the same validated host and path, so neither can retarget the clone.
    """
    if spec.clone_url.startswith("git@"):
        return [spec.clone_url, _https_clone_url(spec.host, spec.path)]
    return [spec.clone_url]


def _host_is_blocked(host: str) -> bool:
    """SSRF defense-in-depth: refuse a host that resolves to a private/loopback/
    metadata address, even though the allowlist already excludes it by name. Guards
    against an allowlisted name being pointed at an internal address (DNS rebinding).
    Fail closed on any resolution error."""
    if not host:
        return True
    low = host.lower()
    if low in {"localhost", "metadata.google.internal"}:
        return True
    if low in {"169.254.169.254", "fd00:ec2::254"}:  # cloud metadata
        return True
    try:
        for fam, _, _, _, sockaddr in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(sockaddr[0])
            if (
                ip.is_loopback
                or ip.is_private
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_unspecified
            ):
                return True
    except (OSError, ValueError):
        return True
    return False


def validate_target_url(url: str) -> tuple[CloneSpec | None, str]:
    """Validate a user-supplied GitHub/GitLab URL. Returns ``(CloneSpec, "")`` or
    ``(None, reason)``. Pure validation — the only I/O is a read-only DNS resolve
    and, for a self-managed GitLab host, the allowlist read."""
    if not isinstance(url, str) or not url.strip():
        return None, "Enter a GitHub or GitLab repository URL."
    url = url.strip()
    if len(url) > _MAX_URL_LEN:
        return None, "URL is too long."

    parsed = urlparse(url)
    if parsed.scheme != "https":
        return None, "Only https:// repository URLs are supported."
    if "@" in parsed.netloc:
        # `https://oauth2:<token>@gitlab.com/...` is a documented clone form, but the
        # url is stored and shown as typed, so a credential in it would be persisted.
        return None, (
            "Remove the user name or token from the URL; the forge CLI (gh or glab) "
            "supplies the credentials."
        )
    try:
        # `.port` raises on a non-numeric port; treat that as malformed input,
        # not a crash surfaced to the route as a 500.
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return None, "URL host or port is malformed."

    if host in _GITHUB_HOSTS:
        if _host_is_blocked(host):
            return None, "URL host is not allowed (blocked address)."
        match = _GITHUB_RE.match(url)
        if not match:
            return None, "URL did not match a github.com/<owner>/<repo> URL."
        owner, repo = match.group("owner"), match.group("repo")
        path = f"{owner}/{repo}"
        # Clone over whichever transport is actually authenticated. HTTPS is the
        # natural default, but a PRIVATE repo needs credentials — and on a host where
        # git's credential helper points elsewhere and ``gh`` is configured for SSH
        # (observed here: the HTTPS clone died with "could not read Username"), only
        # SSH authenticates. The owner/repo still come from the validated match, so
        # the transport swap cannot retarget the clone.
        if _gh_prefers_ssh():
            clone_url = f"git@github.com:{path}.git"
        else:
            clone_url = _https_clone_url("github.com", path)
        return (
            CloneSpec(
                display=path,
                clone_url=clone_url,
                dir_name=f"{owner}--{repo}",
                provider=PROVIDER_GITHUB,
                host="github.com",
                path=path,
            ),
            "",
        )

    candidate = _host_candidate(host, port)
    if host in _GITLAB_SAAS_HOSTS or (host and candidate in _gitlab_hosts()):
        # gitlab.com is canonicalized like github.com above (www and any explicit
        # port dropped — the clone URL is rebuilt against the real SaaS host). A
        # self-managed host keeps its allowlisted spelling, port included.
        gl_host = "gitlab.com" if host in _GITLAB_SAAS_HOSTS else candidate
        if _host_is_blocked(host):
            return None, "URL host is not allowed (blocked address)."
        # The url is stored and shown as typed, so a `?private_token=...` query (or a
        # `;`-params / `#` fragment carrying one) would put a credential in the app's
        # config. Validation reads only the path, so refuse anything after it.
        if parsed.query or parsed.fragment or parsed.params:
            return None, (
                "Remove the query or fragment (anything after ? or #) from the URL; "
                "the forge CLI (gh or glab) supplies the credentials."
            )
        path = _parse_gitlab_path(parsed.path)
        if not path:
            return None, "URL did not match a GitLab <host>/<group>/<project> URL."
        if len(f"{gl_host}/{path}") > _GITLAB_DISPLAY_MAX:
            return None, (
                f"GitLab project paths longer than {_GITLAB_DISPLAY_MAX} characters "
                "(host included) are not supported."
            )
        # scp-like ssh syntax cannot carry a port, so a port-carrying allowlist
        # entry always clones over https.
        if ":" not in gl_host and _glab_prefers_ssh(gl_host):
            clone_url = f"git@{gl_host}:{path}.git"
        else:
            clone_url = _https_clone_url(gl_host, path)
        return (
            CloneSpec(
                # The host is part of a GitLab project's name here: the same path on
                # another forge is another project, and `display` keys the workspace.
                display=f"{gl_host}/{path}",
                clone_url=clone_url,
                dir_name=_gitlab_dir_name(gl_host, path),
                provider=PROVIDER_GITLAB,
                host=gl_host,
                path=path,
            ),
            "",
        )

    return None, (
        "Only github.com, gitlab.com, or an allowlisted self-managed GitLab host is "
        f"supported. Got host: {host or '<none>'}. To use a self-managed GitLab, add its "
        "host to dashboard.gitlab_hosts in ~/.kiro/crew/config.json."
    )


def setup_safe_clone(url: str, scratch_root: Path, *, timeout_s: int = 300) -> tuple[dict, str]:
    """Public entry: clone (or reuse) with push disabled. Returns ``(result, err)``.

    A probe whose sandbox launcher crashed surfaces as the error string, not as
    an exception: this function's callers consume ``(result, err)`` tuples off
    a worker thread, and a raise here would turn a diagnosable sandbox failure
    into a 500. The clone (when one exists) is deliberately left in place —
    its remotes were never read, so there is no isolation verdict to act on,
    and deleting a good clone over an unrelated sandbox failure only forces a
    re-download after the sandbox is fixed.
    """
    try:
        return _setup_safe_clone(url, scratch_root, timeout_s=timeout_s)
    except IsolationProbeError as exc:
        return {}, str(exc)


def _setup_safe_clone(url: str, scratch_root: Path, *, timeout_s: int = 300) -> tuple[dict, str]:
    """Validate and install/reuse the canonical push-disabled clone.

    Reuse attests only enforceable properties: canonical location, safe Git
    metadata/config, and exactly one disabled fetch/push URL. Clone contents stay
    agent-writable by design and are never represented as cryptographically trusted.
    """
    spec, err = validate_target_url(url)
    if not spec:
        return {}, err
    if is_link_or_junction(scratch_root) or first_linked_ancestor(scratch_root):
        return {}, "Clone scratch directory is under a link or junction (refused for safety)."

    scratch_root.mkdir(parents=True, exist_ok=True)
    if is_link_or_junction(scratch_root) or first_linked_ancestor(scratch_root):
        return {}, "Clone scratch directory failed safety verification."
    dest = scratch_root / spec.dir_name

    if is_link_or_junction(dest):
        return {}, f"Destination is a link or junction (refused for safety): {dest}"

    # REFUSE A QUARANTINED CLONE BEFORE ANY OTHER JUDGEMENT ABOUT IT. The marker is written
    # whenever a rollback fails, before retirement is attempted, and it is what stops reuse
    # when that retirement then fails or never runs -- so a clone still sitting at this name
    # carries a provisional commit that was REFUSED and never scanned. Every reuse
    # attestation below is about the clone's git metadata and remotes -- none of them look at
    # what the branch tip points AT -- so a poisoned clone passes all of them and the next
    # run commits its winner on top of the refused commit and publishes it as an unscanned
    # ancestor. Checked ahead of the `.git` probe because the name is burned, not just its
    # metadata: a tree whose `.git` was destroyed by the same failure must not fall through
    # to the fresh-clone path and reuse the directory either.
    if _clone_is_quarantined(dest):
        return {}, (
            f"Existing clone at {dest} is quarantined after a failed rollback and must not "
            "be reused -- remove the directory to clear the marker and clone fresh."
        )

    git_dir = dest / ".git"
    if is_link_or_junction(git_dir):
        return {}, f"Existing clone at {dest} has a linked Git directory — refusing reuse."
    if git_dir.is_dir():
        if not _repository_is_safe(dest):
            return {}, f"Existing clone at {dest} failed Git metadata safety verification."
        # The origin cannot prove identity on reuse: after setup it is always the
        # sentinel. The recorded identity can. A clone made before identities were
        # recorded has none; it is adopted once (its name is all it was ever checked on).
        identity = _clone_identity(spec)
        recorded = _local_config_values(dest, _CLONE_IDENTITY_KEY)
        if recorded is None or len(recorded) > 1:
            return {}, f"Existing clone at {dest} has an ambiguous identity — refusing reuse."
        if recorded and recorded[0] != identity:
            return {}, (
                f"Existing clone at {dest} was made from a different repository than "
                f"{spec.display!r} — refusing to reuse it."
            )
        origins = _origin_urls(dest, push=False)
        if origins is None or len(origins) != 1:
            return {}, f"Existing clone at {dest} has ambiguous origin URLs — refusing reuse."
        actual_origin = origins[0]
        if actual_origin not in {DISABLED_NO_PUSH, spec.clone_url}:
            return {}, (
                f"Existing clone at {dest} has origin {actual_origin!r}, which does not "
                f"match the requested {spec.clone_url!r} — refusing to reuse it."
            )
        if not recorded and not _record_local_value(dest, _CLONE_IDENTITY_KEY, identity):
            return {}, f"Could not record the identity of the clone at {dest} — refusing reuse."
        if spec.clone_url.startswith("git@") and _local_config_values(
            dest, _CLONE_TRANSPORT_KEY
        ) == ["https"]:
            spec = replace(spec, clone_url=_https_clone_url(spec.host, spec.path))
        _disable_push(dest)
        result = _ok(spec, dest, reused=True)
        if not result.get("push_disabled"):
            return {}, "clone push could not be disabled — refusing reuse"
        return result, ""

    if dest.exists():
        return {}, f"Destination already exists and is not a git repo: {dest}"

    # ``clone`` has no ``-C`` to pin the child's working directory, so the destination's
    # parent (the scratch root, created above) is named as ``cwd``; the operand is made
    # absolute so it is not re-resolved against that cwd.
    dest_where = _git_cwd(dest)
    failures: list[tuple[str, str]] = []
    cloned = ""
    for clone_url in _clone_attempts(spec):
        protocol = "ssh" if clone_url.startswith("git@") else urlparse(clone_url).scheme
        if protocol not in {"file", "https", "ssh"}:
            return {}, "validated clone URL has no supported transport"
        # A retry is a new connection, so the host is resolved and checked again. Only an
        # ssh url is retried, and it never carries a port.
        if failures and _host_is_blocked(spec.host):
            failures.append((protocol, "URL host is not allowed (blocked address)."))
            break
        # The credential helper belongs to the target's forge (`glab` for GitLab, `gh` for
        # GitHub) and, with global/system git config disabled, is a private clone's only
        # login; glab runs host-pinned so an ambient gitlab.com token never answers a
        # self-managed host. The isolation also drops a user's `core.longpaths`, so on
        # Windows the clone writes it into its own config, which the checkout and every
        # later git call in the clone honour.
        auth, clone_env = _remote_git_auth(protocol, spec.host)
        try:
            proc = subprocess.run(
                [
                    "git",
                    *_GIT_SAFE_CONFIG,
                    *auth,
                    "clone",
                    *(["--config", "core.longpaths=true"] if IS_WINDOWS else []),
                    "--origin",
                    "origin",
                    clone_url,
                    dest_where,
                ],
                capture_output=True,
                timeout=timeout_s,
                shell=False,
                env=clone_env,
                cwd=os.path.dirname(dest_where),
                **UTF8_TEXT,
            )
        except subprocess.TimeoutExpired:
            rmtree_force(dest)
            if not failures:
                return {}, f"git clone timed out after {timeout_s}s."
            failures.append((protocol, f"timed out after {timeout_s}s."))
            break
        except OSError as exc:
            # No child started, so this setup attempt cannot own anything at `dest`.
            # Do not race-delete a path another same-UID process may have created.
            if not failures:
                return {}, f"git clone could not start: {exc}"
            failures.append((protocol, f"could not start: {exc}"))
            break
        if proc.returncode == 0:
            cloned = clone_url
            break
        # Redact BEFORE the bound (here and at every sibling site below): a slice can cut
        # a credential in the echoed URL mid-match. 500, not 200: a checkout fatal names a
        # tracked path, which alone can pass Windows' 260-character path limit.
        detail = redact_via_context(_git_stderr_summary(proc.stderr))[:500]
        failures.append((protocol, detail))
        rmtree_force(dest)
        if not (protocol == "ssh" and _SSH_AUTH_REFUSED.search(proc.stderr or "")):
            break
    if not cloned:
        if len(failures) == 1:
            return {}, f"git clone failed: {failures[0][1]}"
        return {}, "git clone failed: " + "; ".join(f"over {p}: {d}" for p, d in failures)
    try:
        safe = _repository_is_safe(dest)
    except IsolationProbeError:
        # This attempt created `dest` and has not disabled push yet, so unlike
        # the reuse path there is no good clone to preserve — remove it rather
        # than leaving a live origin url at the canonical location.
        rmtree_force(dest)
        raise
    if not safe:
        rmtree_force(dest)
        return {}, "cloned repository failed Git metadata safety verification"
    if not _record_local_value(dest, _CLONE_IDENTITY_KEY, _clone_identity(spec)):
        rmtree_force(dest)
        return {}, "could not record the clone's identity — refusing"
    if cloned != spec.clone_url:
        # Later fetches and pushes are given the url that cloned. The mark keeps it on a
        # reuse; losing it costs only that, so a failed write is logged, not fatal.
        if not _record_local_value(dest, _CLONE_TRANSPORT_KEY, "https"):
            logger.warning("could not record the https fallback of the clone at %s", dest)
        spec = replace(spec, clone_url=cloned)

    _disable_push(dest)
    result = _ok(spec, dest, reused=False)
    if not result.get("push_disabled"):
        rmtree_force(dest)
        return {}, "clone push could not be disabled — refusing"
    return result, ""


#: Shape check for a user-selected branch: allowlisted charset, no leading dash
#: (option injection), no ``..``/``@{`` ref sequences, no segment starting/ending
#: with a dot. Callers additionally require the name to be in the clone's own
#: enumerated set, so an unknown ref is rejected even when well-shaped.
_BRANCH_NAME_RE = re.compile(
    r"^(?!-)(?!.*\.\.)(?!.*@\{)(?!.*(?:^|/)\.)(?!.*\.(?:/|$))[A-Za-z0-9._/-]{1,200}$"
)


def is_valid_branch_name(name: str) -> bool:
    """True iff ``name`` is a safe git branch ref token (shape check)."""
    return bool(
        isinstance(name, str)
        and name
        and _BRANCH_NAME_RE.match(name)
        and not name.endswith("/")
        and not name.endswith(".lock")
    )


def _branch_choice(refname: str) -> str:
    """The picker's name for a full ref: ``origin/<branch>``, or ``<branch>`` for a local one.

    Built from the full name, never git's short form: beside a local branch called
    ``origin/main``, git shortens the remote's ``refs/remotes/origin/main`` to
    ``remotes/origin/main``, which ``normalize_branch`` and ``checkout_branch`` do not
    map back to the remote's branch.
    """
    for prefix in ("refs/remotes/", "refs/heads/"):
        if refname.startswith(prefix):
            return refname[len(prefix) :]
    return refname


def _live_branch_refs(where: str, remote: str, *, timeout_s: int) -> tuple[set[str], str] | None:
    if remote.startswith("git@"):
        protocol, host = "ssh", ""
    elif IS_WINDOWS and _WINDOWS_DRIVE_PATH.match(remote):
        protocol, host = "file", ""
    else:
        parsed = urlparse(remote)
        protocol = parsed.scheme or "file"
        host = _host_candidate((parsed.hostname or "").lower().rstrip("."), parsed.port)
    if protocol == "https":
        auth, env = _remote_git_auth(protocol, host)
    else:
        auth, env = [], _git_env(network_protocol=protocol)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            [
                "git",
                *_GIT_SAFE_CONFIG,
                *auth,
                "ls-remote",
                "--symref",
                "--",
                remote,
                "HEAD",
                "refs/heads/*",
            ],
            capture_output=True,
            timeout=timeout_s,
            shell=False,
            env=env,
            cwd=where,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.debug("Remote branch query raised %s; using clone refs", type(exc).__name__)
        return None
    if proc.returncode != 0:
        logger.debug("Remote branch query exited %s; using clone refs", proc.returncode)
        return None
    prefix = "refs/heads/"
    names: set[str] = set()
    default = ""
    for line in proc.stdout.splitlines():
        value, _, ref = line.partition("\t")
        if ref == "HEAD" and value.startswith(f"ref: {prefix}"):
            default = value.removeprefix(f"ref: {prefix}")
        elif ref.startswith(prefix):
            names.add(ref.removeprefix(prefix))
    return names, default


def list_clone_branches(
    clone: Path, *, config: dict | None = None, timeout_s: int = 30
) -> tuple[list[str], str]:
    """List checkout-ready clone branches, using the remote's branch list when available."""
    clone = Path(clone)
    if not (clone / ".git").is_dir():
        return [], f"Not a git clone: {clone}"
    try:
        if not _repository_is_safe(clone):
            return [], "clone Git metadata failed safety verification"
        disabled = _push_disabled(clone)
    except IsolationProbeError as exc:
        return [], str(exc)
    if not disabled:
        return [], "clone is not push-disabled"
    where = _git_cwd(clone)
    proc = subprocess.run(
        [
            "git",
            "-C",
            where,
            "for-each-ref",
            "--format=%(refname)",
            "refs/remotes/origin",
            "refs/heads",
        ],
        capture_output=True,
        timeout=timeout_s,
        shell=False,
        env=_git_env(),
        cwd=where,
        **UTF8_TEXT,
    )
    if proc.returncode != 0:
        detail = _git_stderr_summary(proc.stderr)
        return [], f"could not list branches: {redact_via_context(detail)[:160]}"
    names: list[str] = []
    seen: set[str] = set()
    for raw in (proc.stdout or "").splitlines():
        b = _branch_choice(raw.strip())
        if not b or b.endswith("/HEAD"):
            continue
        # Skip the spine's own throwaway candidate branches and a local branch named `origin`.
        if b == "origin" or b.startswith("cand/") or "/cand/" in b:
            continue
        if b in seen or not is_valid_branch_name(b):
            continue
        seen.add(b)
        names.append(b)
    if not names:
        return [], "no branches found in the clone"
    remote = resolve_origin_url(config) if config is not None else ""
    live = _live_branch_refs(where, remote, timeout_s=min(timeout_s, 5)) if remote else None
    if live is not None:
        live_names, live_default = live
        names = [name for name in names if name.removeprefix("origin/") in live_names]
        default = f"origin/{live_default}" if f"origin/{live_default}" in names else live_default
        return sorted(names, key=lambda name: (name != default, name)), ""
    head = subprocess.run(
        ["git", "-C", where, "symbolic-ref", "-q", "refs/remotes/origin/HEAD"],
        capture_output=True,
        timeout=timeout_s,
        shell=False,
        env=_git_env(),
        cwd=where,
        **UTF8_TEXT,
    )
    default = _branch_choice((head.stdout or "").strip())
    ordered = ([default] if default in names else []) + sorted(n for n in names if n != default)
    return ordered, ""


#: Network hosts this app may push to. Mirrors the hosts `validate_target_url` accepts for the
#: SETUP url, applied to the STORED value and expressed over both shapes `setup_safe_clone`
#: can persist (https and scp-like ssh). The operator's self-managed GitLab allowlist is
#: consulted at check time (`_is_allowed_remote_host`) so both stay single-sourced.
_ALLOWED_REMOTE_HOSTS = frozenset({"github.com", "gitlab.com"})


def _is_allowed_remote_host(host: str) -> bool:
    """True iff a stored remote may name ``host``: a SaaS forge, or an allowlisted one.

    The SaaS check runs first so the common github.com/gitlab.com remote never reads
    the self-managed allowlist.
    """
    return host in _ALLOWED_REMOTE_HOSTS or (bool(host) and host in _gitlab_hosts())


#: A Windows drive-absolute path (`C:\x` or `C:/x`), which git on Windows reads as local.
_WINDOWS_DRIVE_PATH = re.compile(r"[A-Za-z]:[\\/].*\S")


def _is_allowed_remote(url: str) -> bool:
    """Whether a stored ``origin_url`` is safe to use as a push destination.

    ``resolve_origin_url`` cannot simply re-run :func:`validate_target_url` here: that helper
    accepts only ``https://`` INPUT, while :func:`setup_safe_clone` writes ``spec.clone_url``
    — the SSH form ``git@<host>:<path>.git`` whenever the forge CLI prefers ssh. Re-validating
    would have refused every ssh-configured install's own remote and silently degraded it to
    queue-only. (Found by measuring both shapes instead of assuming they were interchangeable.)

    The rule is therefore about the NETWORK HOST, which is the property that matters: a
    tampered config must not be able to redirect a push to a host the operator never chose.

    * A remote NETWORK url must be on the allowlist — exact host match, not ``endswith``, so
      ``evilgithub.com`` and ``github.com.attacker.net`` both fail — and must carry at least
      two path segments (a project always has a namespace, so ``https://github.com/x`` names
      nothing pinnable and is refused rather than escaping the identity check below).
    * A LOCAL path (``/tmp/x.git``, ``file://``, a relative path, or on Windows a drive path
      such as ``C:\\work\\repo.git``) is allowed: it cannot
      exfiltrate anywhere, it is what the app's own tests push to, and an operator pointing at
      a local bare repo is a legitimate offline setup. A value git reads as remote is not
      local: scp-like ``user@host:path``, ``file:`` without ``//``, a ``file://`` url with
      a host other than ``localhost``, or on Windows a UNC path.
    * The ``DISABLED_NO_PUSH`` sentinel is refused — it is a marker, not a destination.
    """
    raw = (url or "").strip()
    if not raw or raw == DISABLED_NO_PUSH:
        return False

    def _multi_segment(path: str) -> bool:
        return len([p for p in path.strip(_URL_SEP).split(_URL_SEP) if p]) >= 2

    if raw.startswith("git@"):
        # scp-like syntax: git@HOST:group[/subgroup]/repo(.git) — no port slot.
        host, sep, path = raw[len("git@") :].partition(":")
        return bool(sep) and _is_allowed_remote_host(host.lower()) and _multi_segment(path)
    if IS_WINDOWS and _WINDOWS_DRIVE_PATH.match(raw):
        # `C:\work\repo.git`: urlparse reads the drive letter as a one-letter scheme, but git
        # on Windows treats a drive prefix as a local path. Windows-only on purpose: git on
        # POSIX parses `C:path` as scp-like ssh to a host named `C`, so it stays refused there.
        return True
    try:
        parsed = urlparse(raw)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme in ("", "file"):
        # Local only when git reads it as a local path that names no network host.
        if raw.startswith("file://"):
            # Judged on what git reads, the percent-decoded text after `file://`, not on
            # urlparse's split: only `file:///path` and `file://localhost/path` name no host.
            rest = unquote(raw[len("file://") :])
            if rest.lower().startswith("localhost/"):
                rest = rest[len("localhost") :]
            return rest.startswith("/") and not (IS_WINDOWS and is_unc_shape(rest))
        # git's scp-like rule: a `:` before any `/` is ssh (`user@host:path`, `file:x`). On
        # Windows a UNC path (`\\host\share`, `//host/share`) names a network host; on POSIX
        # the same text is a local path.
        colon, slash = raw.find(":"), raw.find("/")
        if (colon != -1 and not -1 < slash < colon) or (IS_WINDOWS and is_unc_shape(raw)):
            return False
        return bool((parsed.path or raw).strip())
    if parsed.scheme not in ("https", "ssh"):
        # http:// (cleartext), git://, ftp://, … are never our push transport.
        return False
    # `hostname` strips any userinfo (`x-access-token:TOK@host`) and port; the port is
    # re-attached for the allowlist match so a port-carrying self-managed entry works.
    return _is_allowed_remote_host(_host_candidate(hostname, port)) and _multi_segment(parsed.path)


def _remote_slug(url: str) -> str:
    """The full project path (lower-cased, no ``.git``) for a remote url, or ``""``.

    Transport-agnostic on purpose: ``setup_safe_clone`` stores whichever form the forge
    CLI is authenticated for, so `git@<host>:o/r.git` and `https://<host>/o/r.git` must
    compare EQUAL. The WHOLE path is the identity, not the first two segments — GitLab
    nests groups, so `g/sub/p` and `g/sub2/p` are different projects and truncating to
    `g/sub` would let a sibling-group swap pass the pin. Returns ``""`` for a local path
    (nothing to compare — a local bare repo cannot exfiltrate, which is why the caller
    allows it outright).
    """
    raw = (url or "").strip()
    if not raw or raw == DISABLED_NO_PUSH:
        return ""
    if raw.startswith("git@"):
        _host, sep, path = raw[len("git@") :].partition(":")
        if not sep:
            return ""
    else:
        parsed = urlparse(raw)
        if parsed.scheme in ("", "file") or not parsed.hostname:
            return ""  # local path: no identity to pin
        path = parsed.path
    parts = [p for p in path.strip("/").split("/") if p]
    if len(parts) < 2:
        return ""
    if parts[-1].endswith(".git"):
        parts[-1] = parts[-1][: -len(".git")]
    return "/".join(p.lower() for p in parts)


#: The SaaS hosts' alternate spellings, folded to the one host `validate_target_url` stores.
_CANONICAL_SAAS_HOST = {"www.github.com": "github.com", "www.gitlab.com": "gitlab.com"}


def _remote_host_matches(url: str, spec_host: str) -> bool:
    """True iff network remote ``url`` names the same host as the validated ``spec_host``.

    The path alone is not an identity once the push allowlist spans several forges:
    ``victim/repo`` on gitlab.com and on github.com are different projects, so a tampered
    ``origin_url`` that keeps the path and swaps the host must not pass the pin. An https
    remote must match host AND port (``_host_candidate`` spelling, an explicit :443 being
    absent), so a port-carrying self-managed entry cannot be swapped for another port on
    the same machine. An ssh remote (scp-like or ``ssh://``) has its own port space and
    no https port to compare, so it must match the host name. Fails closed on anything
    unparseable.
    """
    want = spec_host.lower()
    want_name = want.rsplit(":", 1)[0] if ":" in want else want
    raw = (url or "").strip()
    if raw.startswith("git@"):
        host = raw[len("git@") :].partition(":")[0].lower().rstrip(".")
        return _CANONICAL_SAAS_HOST.get(host, host) == want_name
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return False
    host = _CANONICAL_SAAS_HOST.get(host, host)
    if not host:
        return False
    if parsed.scheme == "ssh":
        return host == want_name
    return _host_candidate(host, port) == want


def resolve_origin_url(config: dict) -> str:
    """The real remote for a trusted publisher, or ``""``.

    Prefers ``origin_url`` (written by :func:`setup_safe_clone`). Falls back to
    re-VALIDATING the retained ``target_url`` so a config written before both remote urls
    were neutralized keeps working without a re-setup — otherwise every existing install
    would silently degrade to queue-only after upgrading.

    BOTH keys are re-run through :func:`validate_target_url` rather than trusted as stored:
    that rebuilds the clone url from validated components (host restricted to the forge
    allowlists), so a hand-edited ``config.json`` cannot smuggle in an arbitrary push
    destination. Returns ``""`` when it does not validate, and every caller treats ``""``
    as "no push target" — fail closed.

    ``origin_url`` must be validated on this path too, not returned VERBATIM: an
    ``{"origin_url": "https://attacker.example.com/exfil.git"}`` that is passed through
    unchanged becomes the push destination. This is the one place the push destination is
    resolved for the draft-PR push, the F10 direct push and one-click commit, so an
    unvalidated value here redirects all three — allowlist the destination rather than
    trusting persisted input.
    """
    direct = str((config or {}).get("origin_url") or "").strip()
    if direct:
        if not _is_allowed_remote(direct):
            logger.warning("stored origin_url is not an allowed remote — no push target")
            return ""
        # HOST-allowlisting alone is not enough: `github.com` is an allowed host, so an
        # injected `config.json` could keep the host and swap the PATH — pushing the
        # operator's code to `https://github.com/attacker/exfil.git`. Pin the IDENTITY too:
        # a network origin must name the same full project path as the validated
        # `target_url`. Compared transport-agnostically (see `_remote_slug`) because setup
        # stores the ssh form whenever the forge CLI prefers it, and refusing that would
        # degrade every ssh install to queue-only. A LOCAL path has no slug and stays
        # allowed — it cannot exfiltrate. Fail closed: when the two disagree, or
        # `target_url` is missing/invalid so there is nothing to pin against, there is no
        # push target.
        direct_slug = _remote_slug(direct)
        if direct_slug:
            pinned = str((config or {}).get("target_url") or "").strip()
            spec, err = validate_target_url(pinned) if pinned else (None, "no target_url")
            if err or spec is None:
                logger.warning(
                    "stored origin_url names a remote repo but target_url does not validate, "
                    "so its identity cannot be pinned — no push target: %s",
                    err,
                )
                return ""
            # The HOST is part of the identity too (see `_remote_host_matches`): the
            # allowlist spans github.com, gitlab.com and the self-managed hosts, so the
            # same path on another forge is another project.
            if direct_slug != spec.path.lower() or not _remote_host_matches(direct, spec.host):
                logger.warning(
                    "stored origin_url points at a different repository than the configured "
                    "target — no push target"
                )
                return ""
        return direct
    legacy = str((config or {}).get("target_url") or "").strip()
    if not legacy:
        return ""
    spec, err = validate_target_url(legacy)
    if err or spec is None:
        logger.warning("stored target_url did not validate — no push target: %s", err)
        return ""
    return spec.clone_url


def _disable_push(repo: Path) -> None:
    """Neutralize BOTH origin URLs so the clone cannot reach the remote at all.

    Disabling only the PUSH url is not enough. ``git push --push`` is honored only when
    the caller pushes *by remote name*; ``git push "$(git remote get-url origin)" HEAD``
    ignores the push url entirely and writes to the fetch url. The loop's agent runs with
    auto-approved Bash inside this clone, so a repository instruction could do exactly
    that. Verified against a local bare repo: pushing by name is refused, pushing to the
    fetch url lands a new branch upstream. Raised by review of this branch.

    The trusted publishers (the PR-draft recipe, the driver's F10 direct push, the
    operator's one-click commit) do NOT read the url out of this clone any more — it is
    carried in config as ``origin_url`` and handed to them explicitly, which is what keeps
    "one generated ref" a property of the code path rather than of the clone's config.

    Idempotent and best-effort across git versions: the caller re-verifies via
    :func:`_ok` / ``assert_push_disabled`` and fails closed if either url survives.
    """
    env = _git_env()
    where = _git_cwd(repo)
    for key in ("remote.origin.pushurl", "remote.origin.url"):
        subprocess.run(
            [
                "git",
                "-C",
                where,
                *_GIT_SAFE_CONFIG,
                "config",
                "--local",
                "--no-includes",
                "--unset-all",
                key,
            ],
            capture_output=True,
            timeout=30,
            shell=False,
            env=env,
            cwd=where,
            **UTF8_TEXT,
        )
        subprocess.run(
            [
                "git",
                "-C",
                where,
                *_GIT_SAFE_CONFIG,
                "config",
                "--local",
                "--no-includes",
                "--add",
                key,
                DISABLED_NO_PUSH,
            ],
            capture_output=True,
            timeout=30,
            shell=False,
            env=env,
            cwd=where,
            **UTF8_TEXT,
        )


def checkout_branch(clone: Path, branch: str, *, timeout_s: int = 120) -> tuple[bool, str]:
    """Put the clone's working tree on ``branch`` before a run reads its HEAD.

    A fresh clone sits on the repo's DEFAULT branch (usually ``main``). The run,
    however, targets ``config.branch`` — and when they differ the clone holds the
    wrong tree: dogfooding the app targets ``feat/auto-improvement-app`` but the
    clone was on ``main``, which does not even contain the app subtree, so the
    edit-allowlist focus matched zero files and discovery read code it could never
    fix. This fetches the branch and checks it out so ``head_sha()`` is the branch
    the user actually chose.

    ``branch`` may be given as ``origin/x`` or bare ``x`` (the config stores the
    former); both resolve to the same local branch tracking ``origin/x``.

    Fail-soft: if the fetch fails (offline) but a local ref already exists, check
    that out rather than aborting the run; only a branch we can locate NOWHERE is a
    hard error. Push stays disabled throughout — this never contacts the push URL.
    """
    clone = Path(clone)
    bare = branch.split("/", 1)[1] if branch.startswith("origin/") else branch
    if not bare or not is_valid_branch_name(bare):
        return False, f"invalid branch name: {branch!r}"
    try:
        if not _repository_is_safe(clone):
            return False, "clone Git metadata failed safety verification"
        disabled = _push_disabled(clone)
    except IsolationProbeError as exc:
        return False, str(exc)
    if not disabled:
        return False, "clone is not push-disabled"

    def _run(*args: str, tmo: int = timeout_s) -> subprocess.CompletedProcess:
        # Harden every host-side git over this clone: `checkout -B` below runs `post-checkout`
        # hooks and `git` consults `core.fsmonitor`, and this clone may already hold a tree a
        # prior agent pass edited — a repo-planted hook/fsmonitor program would execute
        # host-side. The two `-c` flags alone do NOT stop an attribute-bound
        # `filter.<n>.smudge`/`diff.<n>.textconv` (only `.git/info/attributes` does, and
        # `checkout` runs the smudge filter), so this must ALSO fail-closed-pin the attributes
        # via `require_pinned` — exactly like the other host-side helpers, through the ONE
        # shared config. Was re-declaring the `-c` pair inline, which both missed the
        # attribute vector and re-introduced the per-call-site drift the shared module removed.
        require_pinned(clone)
        where = _git_cwd(clone)
        return subprocess.run(
            [
                "git",
                "-C",
                where,
                f"--work-tree={where}",
                *_GIT_SAFE_CONFIG,
                *hook_off_args(where, env=_git_env()),
                *args,
            ],
            capture_output=True,
            timeout=tmo,
            shell=False,
            env=_git_env(),
            cwd=where,
            **UTF8_TEXT,
        )

    # Already there? Nothing to do — avoids a needless network fetch every run.
    cur = _run("rev-parse", "--abbrev-ref", "HEAD", tmo=30)
    if (cur.stdout or "").strip() == bare:
        return True, f"already on {bare}"

    # The fetch is subject to `_run`'s timeout, and a fetch killed by a timeout
    # leaves its in-progress ``tmp_pack_*`` in this clone (TerminateProcess
    # gives git no cleanup chance), and those orphans accumulate without bound.
    # Reap in a ``finally`` so the raised ``TimeoutExpired`` is covered too; the
    # reaper's mtime threshold protects a live pack.
    try:
        fetched = _run("fetch", "--quiet", "origin", bare)
    finally:
        reap_stale_tmp_packs(str(clone))
    if fetched.returncode == 0:
        co = _run("checkout", "-B", bare, f"refs/remotes/origin/{bare}")
        if co.returncode == 0:
            return True, f"checked out {bare} @ origin/{bare}"
        detail = _git_stderr_summary(co.stderr)
        return False, f"could not check out {bare}: {redact_via_context(detail)[:160]}"
    # The fetch failed. That is the NORMAL case here, not an edge case: this clone's
    # origin is neutralized to DISABLED_NO_PUSH (both urls — see `_disable_push`), so
    # `git fetch origin <branch>` always exits 128. Measured against a local bare repo.
    #
    # Try the REMOTE-TRACKING ref before the local one. A fresh clone has
    # `origin/<branch>` for every branch on the remote but a LOCAL branch only for the
    # default one, so checking only for a local ref meant any non-default branch fell
    # through to "could not fetch" — and the caller's non-scoped path logs a warning and
    # starts anyway, which means the run discovers, edits and measures the DEFAULT branch
    # while the operator believes it is working on the one they configured. No network is
    # needed to fix it: the ref is already in the clone.
    #
    # Same root cause as the one-click-commit fetch in `commit.py`: code inside a
    # deliberately push-disabled clone cannot
    # reach the remote for READS either.
    remote_ref = f"refs/remotes/origin/{bare}"
    if _run("rev-parse", "--verify", "--quiet", remote_ref, tmo=30).returncode == 0:
        co = _run("checkout", "-B", bare, remote_ref)
        if co.returncode == 0:
            return True, f"checked out {bare} @ origin/{bare} (no fetch — origin is disabled)"

    # Then a local branch, so an already-fetched branch still runs offline.
    local = _run("rev-parse", "--verify", "--quiet", bare, tmo=30)
    if local.returncode == 0:
        co = _run("checkout", bare)
        if co.returncode == 0:
            return True, f"checked out local {bare} (fetch failed — offline?)"
    detail = _git_stderr_summary(fetched.stderr)
    return False, f"could not fetch {bare}: {redact_via_context(detail)[:160]}"


def _ok(spec: CloneSpec, dest: Path, *, reused: bool) -> dict:
    """Report success only after every origin URL is exactly the sentinel."""
    push_disabled = _push_disabled(dest)
    return {
        "ok": True,
        "display": spec.display,
        "clone": str(dest),
        "push_disabled": push_disabled,
        "reused": reused,
        # The real remote, for the trusted publishers only. Kept in config rather than in
        # the clone so agent-run Bash inside the clone cannot discover it from git.
        "origin_url": spec.clone_url,
        # Rebuilt from the validated host and project path, so nothing else in the pasted
        # URL is stored. A GitLab `display` already carries its host, so it cannot be used.
        "target_url": f"https://{spec.host}/{spec.path}",
    }
