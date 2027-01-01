"""One token that names WHICH Kiro Crew code a process is running.

Two processes that must speak the same wire protocol -- the gateway and the
MCP gateway daemon it spawns, the daemon and the pooled MCP backends it hands
out -- have no other way to tell they were started from different checkouts.
The launcher script ``.venv/bin/kirocrew`` is a byte-identical shim across every
commit of an editable install, so hashing it (the MCP stub's ``binary_version``)
says nothing about the code underneath; the package version string changes only
at a release. A daemon that outlived a ``git pull`` therefore kept answering for
a gateway on new code, and the two disagreed about the shape of a control frame
(``/api/session-directive``) for a day before anyone could see why.

The fingerprint is derived from the package tree itself, in this order:

1. **Git.** When ``kiro_crew/`` sits inside a git worktree, the git tree id of
   the package directory at HEAD plus ``+<digest of the tracked diff>`` when
   tracked files under it differ. The tree id, not the repository's HEAD
   commit: a commit that touches only files outside the package (the website,
   the docs, CI) leaves the code these processes run unchanged, and must not
   make a running daemon read as stale. A bare dirty
   bit is not enough: two edits to the same HEAD would read as the same code,
   and a daemon from the first edit would be adopted by a gateway on the
   second -- the exact miss this module exists to prevent, in the exact
   setting (an editable install being hacked on) where it matters most.
2. **Source mtimes.** Otherwise the newest ``st_mtime_ns`` over every ``*.py``
   under the package, and over the index of a desktop build's archive of them,
   mixed with the package version (``kiro_crew.__version__``). A wheel install is
   immutable until it is replaced, and replacing it moves the mtimes.

The value is opaque; the only contract is *equal iff the same code*, plus
:func:`same_scheme`, which says whether two values came from the same rule. It is
computed once per process and cached. The computation runs a ``git``
subprocess or walks the package tree, so an async caller warms the cache with
:func:`warm_code_fingerprint` (``asyncio.to_thread``) before the first
synchronous read on its event loop; every later ``code_fingerprint()`` is a
dictionary hit.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import os
import subprocess
from pathlib import Path

from kiro_crew.platform_compat import trusted_git_bin
from kiro_crew.subprocess_utf8 import UTF8_TEXT

_PACKAGE_ROOT = Path(__file__).resolve().parent

#: Bound on the mtime walk. The package holds well under this; the cap only
#: stops a pathological tree (a symlink loop planted under site-packages) from
#: turning a startup probe into a scan.
_MAX_FILES_WALKED = 20_000

#: The variables that say which global and system config files git reads.
_USER_CONFIG_VARS = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")


def hardened_git_env(**pins: str) -> dict[str, str]:
    """An environment in which git executes no program anyone could plant.

    This runs in the GATEWAY process, outside the sandbox, on a tree an agent
    can write to. A ``diff.external`` / ``core.pager`` / ``core.fsmonitor`` /
    hook in a repo, global or system config, or a ``GIT_*`` variable in the
    inherited environment, would have git run whatever it names with the
    gateway's privileges. Global and system config are switched off; the
    repository's own config cannot be, so every fixed-name exec key in it is
    pinned through ``GIT_CONFIG_*`` (``update_governance.git_neutralizer_env``),
    and the argv pins the two settings a diff can execute (``--no-ext-diff``,
    ``--no-textconv``). A repo-NAMED driver (``filter.<name>.clean``) has no
    key to pin: a caller whose command can reach one refuses first with
    ``update_governance.repo_exec_driver_reason``.

    Shared by every gateway-side git probe (the cloud launcher's release-tag
    probe reuses it) so the recipe lives once; ``pins`` adds a caller's own
    ``GIT_*`` variables on top (a ``GIT_CEILING_DIRECTORIES`` bound, say).
    """
    # Imported here, not at module top: the update seam imports far more than a
    # startup fingerprint should pay for, and nothing else in this module needs it.
    from kiro_crew.platform.update_governance import git_neutralizer_env

    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    # The two lines above silence global and system config only. The REPO's own
    # `.git/config` is still read, and a `core.fsmonitor` or `core.hooksPath`
    # there is executed by the `git diff HEAD` below (measured on git 2.47:
    # both ran). `GIT_CONFIG_*` outranks repo config, so the shared pins close
    # every fixed-name exec key; repo-NAMED drivers are refused by the caller.
    env.update(git_neutralizer_env())
    env.update(pins)
    return env


def _autocrlf_pin(git: str, root: Path) -> list[str]:
    """``-c core.autocrlf=...`` carrying the value the user's own git reads for *root*.

    :func:`hardened_git_env` switches global and system config off, and with them
    the ``core.autocrlf=true`` Git for Windows sets there, so a CRLF checkout the
    user sees as clean would diff as changed once its stat data moved. This one
    read follows the user's own config-file variables and keeps every exec-key
    pin; ``config --get`` runs no program, and only ``true`` or ``input`` is
    passed back.
    """
    env = hardened_git_env(GIT_NO_LAZY_FETCH="1")
    for name in _USER_CONFIG_VARS:
        env.pop(name, None)
        if name in os.environ:
            env[name] = os.environ[name]
    found = subprocess.run(
        [
            git,
            "-C",
            str(root),
            "-c",
            "core.pager=cat",
            "config",
            "--type=bool-or-str",
            "--get",
            "core.autocrlf",
        ],
        capture_output=True,
        timeout=5,
        check=False,
        env=env,
        **UTF8_TEXT,
    )
    value = found.stdout.strip().lower()
    return ["-c", f"core.autocrlf={value}"] if value in ("true", "input") else []


def _git_fingerprint(root: Path) -> str | None:
    """``<tree id of root at HEAD>[+<diff digest>]`` inside a git worktree, else None."""
    # Resolved from fixed system directories, never PATH: the gateway's PATH
    # can lead with agent-writable directories, and a planted ``git`` shim
    # would run with the gateway's privileges on every fingerprint. No trusted
    # git means no git branch at all; the mtime rule answers instead.
    git = trusted_git_bin()
    if git is None:
        return None
    # No lazy fetch: in a partial clone, resolving the tree or diffing a blob
    # that is not on disk would fetch it through the repository's own remote
    # settings, and a planted `remote.<name>.uploadpack` would run then.
    env = hardened_git_env(GIT_NO_LAZY_FETCH="1")
    try:
        # A repo-named driver (`filter.<name>.clean`, a remote's `uploadpack`) has
        # no environment pin that reaches it, so it is refused before ANY git
        # call below reads objects. Such a tree gets no git fingerprint; the
        # mtime rule answers instead, which is the same fallback as "no trusted git".
        from kiro_crew.platform.update_governance import repo_exec_driver_reason

        if repo_exec_driver_reason(str(root)):
            return None
        # `HEAD:./` is the tree of *root* itself (the path is relative to -C).
        # It fails when *root* is not tracked at HEAD; the mtime rule answers.
        head = subprocess.run(
            [git, "-C", str(root), "-c", "core.pager=cat", "rev-parse", "HEAD:./"],
            capture_output=True,
            timeout=5,
            check=False,
            env=env,
            **UTF8_TEXT,
        )
        if head.returncode != 0 or not head.stdout.strip():
            return None
        sha = head.stdout.strip()
        # Tracked-file changes only; an untracked scratch file is not code
        # the process runs differently for. The diff TEXT is digested, not
        # just its presence: two different uncommitted states of one HEAD
        # must not compare equal.
        dirty = subprocess.run(
            [
                git,
                "-C",
                str(root),
                "-c",
                "core.pager=cat",
                *_autocrlf_pin(git, root),
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "HEAD",
                "--",
                str(root),
            ],
            capture_output=True,
            timeout=5,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if dirty.returncode != 0:
        # git errored rather than answering; fall back rather than claim clean.
        return None
    if not dirty.stdout:
        return sha
    return f"{sha}+{hashlib.sha256(dirty.stdout).hexdigest()[:16]}"


def _mtime_fingerprint(root: Path) -> str:
    """Package version mixed with the newest source mtime under *root*."""
    # The package's own version (with any BUILD_VERSION stamp), not
    # ``importlib.metadata.version("kiro-crew")``: every MCP stub of a Crew
    # server computes this at start, and importlib.metadata costs each stub
    # about 1.6 MB and 70-100 ms (it pulls email, zipfile and csv) to read the
    # same release string.
    from kiro_crew import __version__ as dist

    newest = 0
    walked = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            # A desktop build keeps most sources in an archive (packed_modules), and its
            # index is as new as the newest of them.
            if not name.endswith((".py", "_packed_modules.idx")):
                continue
            walked += 1
            if walked > _MAX_FILES_WALKED:
                break
            try:
                st = os.stat(os.path.join(dirpath, name))
            except OSError:
                continue
            if st.st_mtime_ns > newest:
                newest = st.st_mtime_ns
        if walked > _MAX_FILES_WALKED:
            break
    digest = hashlib.sha256(f"{dist}|{newest}".encode("utf-8")).hexdigest()[:24]
    return f"mtime:{digest}"


def same_scheme(a: str, b: str) -> bool:
    """Whether *a* and *b* were both made by the git rule or both by the mtime rule.

    A source checkout answers with the git rule and a wheel or app build with
    the mtime rule, so values from different rules name different installs.
    They are never equal, and that says nothing about either one being stale.
    """
    return a.startswith("mtime:") == b.startswith("mtime:")


@functools.lru_cache(maxsize=1)
def code_fingerprint() -> str:
    """The fingerprint of the ``kiro_crew`` package THIS process imported."""
    return _git_fingerprint(_PACKAGE_ROOT) or _mtime_fingerprint(_PACKAGE_ROOT)


async def warm_code_fingerprint() -> str:
    """Compute :func:`code_fingerprint` off the event loop and return it.

    The first computation runs ``git`` or walks the package tree; an async
    caller awaits this once at startup so the synchronous reads that follow on
    its loop (a ping reply, an adoption check) hit the cache.
    """
    return await asyncio.to_thread(code_fingerprint)


def fingerprint_of(root: Path) -> str:
    """Uncached fingerprint of an arbitrary package root; for tests."""
    return _git_fingerprint(root) or _mtime_fingerprint(root)
