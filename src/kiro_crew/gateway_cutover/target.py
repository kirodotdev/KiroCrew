"""The cutover's target check: the gateway decides which checkout it runs next.

A path the cutover route names is a SELECTOR, never a target on its own say-so. The
gateway's own git and its own open of the directory decide, and it accepts the path
only when it verifies all three itself:

(a) it is a worktree root that ``git worktree list`` lists for the repository the path
    itself belongs to, with that git run by the gateway: the trusted ``git``, through
    the sandboxed spawn path, the repository's config-defined hooks turned off, and no
    ``GIT_DIR`` or other location variable that could point it elsewhere. Any
    repository, not only the one the gateway runs from: a gateway on a packaged install
    runs from none, and the operator may keep the checkout they cut over to in another
    clone. A directory inside a worktree that is not its root (one that merely holds a
    copy of the package) is no target, whoever names it;
(b) it is a real directory the operator owns, opened without following a link at
    its name (``platform_compat.pin_directory``), and that very directory, by its
    device and inode, is the one git lists;
(c) it holds the package at the path a checkout keeps it (``src/kiro_crew/__init__.py``),
    with no link on the way.

Every check fails closed: a path that cannot be opened, an owner that cannot be read,
a git that does not answer and a listing that cannot be read are all refusals. A path
that is not valid UTF-8 is refused ``invalid_path`` before any of them: the service
definition a cutover writes holds the path as UTF-8 text. The
answer is ``(target, code, error)``: the checkout, or ``None`` with a refusal code
(``invalid_path``, ``unsafe_path``, ``missing_package``, ``git_failed``,
``unknown_path``) and its words.
"""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

from kiro_crew import git_config_hooks, platform_compat, sandbox
from kiro_crew.executors import subprocess_executor
from kiro_crew.gateway_cutover import host_tools
from kiro_crew.security import redact

#: Where a checkout keeps the package, below its root.
PACKAGE_PARTS = ("src", "kiro_crew", "__init__.py")

#: Variables that would point git at another repository than the one named.
_GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")

#: Budget of the one ``git worktree list`` call.
_GIT_TIMEOUT_SECS = 15


def _refuse(code: str, error: str) -> tuple[None, str, str]:
    return None, code, error


def _syntax_refusal(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return "'path' must be a non-empty string"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return "the path contains control characters"
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        # A lone surrogate (no name the system can open) or a name that is not UTF-8
        # (a byte-named directory, escaped): neither can be written in the service
        # definition a cutover writes, so it is no target, said before any open or git.
        return "the path is not valid UTF-8"
    if not os.path.isabs(raw):
        return "the path must be absolute"
    return None


def _owner_refusal(path: str, st: os.stat_result) -> str | None:
    """Why the directory *st* describes is not the operator's own, or ``None``.

    POSIX reads the owner off the descriptor that was opened. Windows has no uid, so
    the owner comes from the directory's security descriptor, under the host's one
    owner-trust rule (``windows_acl.owner_is_trusted_allocator``: the operator's own
    SID, or ``BUILTIN\\Administrators`` on a local volume, which owns what an elevated
    session creates). An owner that cannot be read is no owner.
    """
    if platform_compat.IS_POSIX:
        if platform_compat.stat_owned_by_current_user(st):
            return None
        return "it is not owned by the account the gateway runs as"
    from kiro_crew import windows_acl

    try:
        security = windows_acl.describe(Path(path))
    except Exception:  # noqa: BLE001 -- an unreadable owner is never trusted
        return "its owner cannot be read"
    current = platform_compat.current_user_sid() or ""
    if windows_acl.owner_is_trusted_allocator(
        security.owner_sid, security.volume_is_local, current
    ):
        return None
    return "it is not owned by the account the gateway runs as"


def _opened_directory(path: str) -> tuple[tuple[int, int] | None, str]:
    """``(device, inode)`` of the real directory at *path*, or ``None`` and why not.

    Opened with no link followed at the name, then read off the descriptor.
    Blocking, so callers run it off the loop.
    """
    try:
        fd = platform_compat.pin_directory(path)
    except OSError as exc:
        return None, f"it is not a real directory (a link at its name, or no directory): {exc}"
    try:
        st = os.fstat(fd)
    except OSError as exc:
        return None, f"it cannot be read: {exc}"
    finally:
        os.close(fd)
    if not stat.S_ISDIR(st.st_mode):
        return None, "it is not a directory"
    refusal = _owner_refusal(path, st)
    if refusal is not None:
        return None, refusal
    return (st.st_dev, st.st_ino), ""


def _is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _package_refusal(root: str) -> str | None:
    """Why *root* does not hold the package at ``src/kiro_crew/__init__.py``, or ``None``.

    Each part is read without following a link at its name: a ``src`` or
    ``kiro_crew`` that is a link would put another checkout's package there.
    """
    current = Path(root)
    for index, part in enumerate(PACKAGE_PARTS):
        current = current / part
        last = index == len(PACKAGE_PARTS) - 1
        try:
            st = os.lstat(current)
        except OSError:
            return f"it has no {'/'.join(PACKAGE_PARTS)}"
        if _is_link(current):
            return f"its {'/'.join(PACKAGE_PARTS[: index + 1])} is a link"
        if not (stat.S_ISREG(st.st_mode) if last else stat.S_ISDIR(st.st_mode)):
            return f"it has no {'/'.join(PACKAGE_PARTS)}"
    return None


def _prepare_scan(
    argv: list[str], *, mode: str, env: dict[str, str] | None
) -> tuple[list[str], dict[str, str], str | None]:
    # The chokepoint is read at call time, so a sandbox tightened later wraps the scan too.
    return sandbox.sandboxed_spawn_argv(argv, mode, env=env)


def _git_env(git: str) -> dict[str, str]:
    """This process's environment, with ``PATH`` led by the trusted git's own directory.

    The hook scan runs ``git`` by name, so its ``PATH`` must find the trusted one; the
    location variables are dropped so neither call is pointed at another repository.
    """
    env = {key: value for key, value in os.environ.items() if key not in _GIT_LOCATION_VARS}
    trusted = platform_compat.trusted_system_path()
    entries = [os.path.dirname(git), *(trusted.split(os.pathsep) if trusted else ())]
    if trusted is None:
        # Windows: helpers resolve from their own install, so the inherited entries stay
        # after the trusted git's directory.
        entries += [entry for entry in env.get("PATH", "").split(os.pathsep) if entry]
    env["PATH"] = os.pathsep.join(dict.fromkeys(entry for entry in entries if entry))
    return env


async def _trusted_git(checkout: Path, *args: str, what: str) -> tuple[str | None, str]:
    """``git -C <checkout> <args>``'s output, run the one way this module runs git, or why not.

    *what* names the call in the refusal (``git <what> failed: ...``).

    The trusted ``git``, its location variables dropped, through the sandboxed spawn
    path, with the repository's config-defined hooks turned off.
    """
    loop = asyncio.get_running_loop()
    git = await loop.run_in_executor(subprocess_executor(), platform_compat.trusted_git_bin)
    if git is None:
        return None, "git is not installed in a trusted system directory"
    env = _git_env(git)
    try:
        hooks_off = await git_config_hooks.config_hook_disable_args_sandboxed_async(
            checkout, spawn_argv=_prepare_scan, mode="standard", env=env
        )
    except Exception as exc:  # noqa: BLE001 -- a scan that cannot finish runs no git
        return None, f"the repository's git config could not be read safely: {redact(str(exc))}"
    rc, out, err = await host_tools.run_tool(
        [git, "-C", str(checkout), *hooks_off, *args],
        timeout=_GIT_TIMEOUT_SECS,
        env=env,
    )
    if rc != 0:
        detail = redact(err.strip())[-200:] or f"exit {rc}"
        return None, f"git {what} failed: {detail}"
    return out, ""


async def _listed_worktrees(checkout: Path) -> tuple[list[str] | None, str]:
    """The paths ``git worktree list`` names for *checkout*'s repository, or why not."""
    out, failure = await _trusted_git(
        checkout, "worktree", "list", "--porcelain", what="worktree list"
    )
    if out is None:
        return None, failure
    return [
        line[len("worktree ") :] for line in out.splitlines() if line.startswith("worktree ")
    ], ""


async def repository_of(raw: str) -> str:
    """The git common directory of the repository *raw* belongs to, or ``""``.

    What the cutover route's security event log row names beside the target, so the
    record says which repository a cutover reached. The same cheap checks run first, so
    a path that is no real directory of the operator's runs no git, and the same
    trusted git asks; anything that cannot be read is ``""``.
    """
    if _syntax_refusal(raw) is not None:
        return ""
    loop = asyncio.get_running_loop()
    identity, _why = await loop.run_in_executor(subprocess_executor(), _opened_directory, raw)
    if identity is None:
        return ""
    out, _failure = await _trusted_git(
        Path(raw), "rev-parse", "--path-format=absolute", "--git-common-dir", what="rev-parse"
    )
    return out.strip() if out else ""


def _match(raw: str, identity: tuple[int, int], listed: list[str]) -> Path | None:
    """The listed worktree that IS the opened directory, or ``None``.

    Both must agree: the path resolves to the same place, and the directory there
    has the device and inode the no-follow open read. Blocking.
    """
    try:
        wanted = Path(raw).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    for entry in listed:
        try:
            candidate = Path(entry).resolve()
            st = os.stat(candidate)
        except (OSError, ValueError, RuntimeError):
            continue
        if candidate != wanted:
            continue
        if st.st_ino and identity[1] and (st.st_dev, st.st_ino) != identity:
            continue
        return candidate
    return None


async def verify_cutover_target(raw: str) -> tuple[Path | None, str, str]:
    """Check *raw* as a cutover target; answer ``(target, code, error)``.

    The order is the cheap, local checks first, then the one git call: a path that is
    no real directory of the operator's, or holds no package, never reaches git.
    """
    refusal = _syntax_refusal(raw)
    if refusal is not None:
        return _refuse("invalid_path", refusal)
    loop = asyncio.get_running_loop()
    identity, why = await loop.run_in_executor(subprocess_executor(), _opened_directory, raw)
    if identity is None:
        return _refuse("unsafe_path", f"refusing {raw!r} as a cutover target: {why}")
    missing = await loop.run_in_executor(subprocess_executor(), _package_refusal, raw)
    if missing is not None:
        return _refuse("missing_package", f"refusing {raw!r} as a cutover target: {missing}")
    # The path's own repository, asked by the gateway's own git, must list the very
    # directory opened above.
    listed, failure = await _listed_worktrees(Path(raw))
    if listed is None:
        return _refuse("git_failed", failure)
    found = await loop.run_in_executor(subprocess_executor(), _match, raw, identity, listed)
    if found is None:
        return _refuse("unknown_path", f"{raw!r} is not a worktree of its repository")
    return found, "", ""


__all__ = ("PACKAGE_PARTS", "repository_of", "verify_cutover_target")
