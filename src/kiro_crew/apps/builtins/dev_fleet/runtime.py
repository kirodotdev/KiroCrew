"""Secure command execution and background-process lifecycle for Dev Fleet."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from kiro_crew import platform_compat
from kiro_crew.apps.builtins.dev_fleet import npm_preflight, sync_runner
from kiro_crew.apps.builtins.dev_fleet._host import (
    APP_NAME,
    INSTALL_SANDBOX_MODE,
    IS_POSIX,
    IS_WINDOWS,
    GitHookScanError,
    SandboxUnavailableError,
    audit_log,
    find_node_tool,
    git_hook_disable_args,
    git_hook_disable_args_async,
    isolated_python_argv,
    kill_and_reap,
    node_bin_dirs,
    sandboxed_argv_async,
    scrub_outbound,
    trusted_system_bin,
)
from kiro_crew.apps.builtins.dev_fleet._vendored import PodEnvFiles, env_key_allowed, pod_env_files
from kiro_crew.apps.builtins.dev_fleet.thread_pool import blocking_executor
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.sandbox import RLIMIT_PROFILE_BUILD, create_subprocess_limited

logger = logging.getLogger("kiro_crew.apps.builtins.dev_fleet.server")


def _spawn_takes_keep_session_services() -> bool:
    """Whether this gateway's ``sandboxed_argv_async`` accepts ``keep_session_services``.

    Decided on the function itself, not on an App Kit level: a level says how many seams
    have shipped, not that this keyword is one of them. A signature that cannot be read
    leaves the keyword out, which is the behaviour before it existed.
    """
    try:
        params = inspect.signature(sandboxed_argv_async).parameters
    except (TypeError, ValueError):
        return False
    return "keep_session_services" in params


def _redact(text: str) -> str:
    """*text* with credentials and exfiltration URLs removed, by the gateway's outbound pass.

    The backend SDK's ``scrub_outbound``, the pass an app's context runs: the two
    baseline passes (credentials, exfiltration URLs), then the active policy's own
    patterns, then each link the dashboard would hold back replaced whole. Only its text
    is kept.
    """
    return scrub_outbound(text).text


def _redact_pr(pr: dict | None) -> dict | None:
    """Redact string display fields of a PR status dict (url, state, etc.)."""
    if not pr:
        return pr
    return {
        k: (_redact(v) if isinstance(v, str) else v)
        for k, v in pr.items()
        if not k.startswith("_")  # _repo etc. stay internal
    }


# --- the one home of "what part of a git remote URL may be derived from" ---
#
# It lives HERE, in the module both ``repository`` and ``fleet_state`` already
# import, because ``fleet_state`` imports ``repository`` and so the reverse
# import is a cycle -- and a rule that cannot be shared gets copied, which is
# what left three derivation sites each carrying their own suffix pattern.


def remote_url_locator(remote_url: str) -> str:
    """The locator half of a git remote URL: everything before a ``?`` or ``#``.

    ``git remote set-url`` accepts a query or fragment and smart-HTTP transports
    honour it, so an operator's own remote can legitimately hold
    ``?access_token=...`` -- a personal access token in the URL is a common way to
    make https pushes work unattended. No derivation this app makes from a remote
    URL wants that credential: one becomes a browser URL rendered into an
    issue-link ``href``, the others become an ``owner/repo`` name handed to
    ``gh --repo`` in a child process's argv.

    The cut must PRECEDE any pattern that anchors on ``$``. A retained ``?...``
    sits between a trailing ``.git`` and the end of the string, so a suffix the
    pattern means to strip survives, and one remote then derives a different name
    than the same remote written without a query.
    """
    return re.split(r"[?#]", remote_url or "", maxsplit=1)[0].strip()


# --- stream watchdog deadline (module constant so tests can patch it) ---
_RUN_DEADLINE_S = 1800


# --- pod availability ---
# Two distinct flags, because they gate different things:
#   _POD_IMPORTED  — the ``kiro_crew.pod`` modules are importable, so the
#                    PLATFORM-NEUTRAL helpers (``prov.has_venv`` /
#                    ``prov.has_dist``, present-AND-built-from-current-inputs
#                    checks) may be called. True on every platform unless the
#                    import failed.
#   _POD_AVAILABLE — pods can actually RUN here: this platform's pod service
#                    manager (systemd, launchd or Task Scheduler) is present.
# Conflating the two reports every worktree as "not built" off Linux,
# even though the build state is knowable everywhere.
_POD_IMPORTED = False
_POD_AVAILABLE = False
_POD_ERROR = ""
try:
    from kiro_crew.pod import provision as prov

    _POD_IMPORTED = True
    # Pods are per-user service-manager units: systemd --user on Linux, launchd
    # user agents on macOS, scheduled tasks on Windows. On a platform with none,
    # skip pod-state checks entirely instead of failing closed on every removal.
    #
    # NOTE this gate is about PODS only. Make-live (repointing the LIVE gateway's
    # unit) is a separate feature with its own Linux-only gates further down —
    # macOS support for pods deliberately does not imply macOS make-live.
    #
    # On Windows the check is the pod CLI's own: ``schtasks.exe`` found in the fixed
    # system folders, never through PATH (the backend SDK's ``trusted_system_bin``).
    if sys.platform == "linux" and shutil.which("systemctl"):
        _POD_AVAILABLE = True
    elif sys.platform == "darwin" and shutil.which("launchctl"):
        _POD_AVAILABLE = True
    elif sys.platform == "win32" and trusted_system_bin("schtasks"):
        _POD_AVAILABLE = True
    elif sys.platform == "darwin":
        _POD_ERROR = (
            "Pods are launchd user agents on macOS, but no `launchctl` was found " "on PATH."
        )
    elif sys.platform == "linux":
        _POD_ERROR = "Pods require `systemctl --user`, but no `systemctl` was found on PATH."
    elif sys.platform == "win32":
        _POD_ERROR = (
            "Pods are per-user Task Scheduler tasks on Windows, but no trusted "
            "`schtasks.exe` was found."
        )
    else:
        _POD_ERROR = (
            f"Pods need systemd --user (Linux), launchd (macOS) or Task Scheduler "
            f"(Windows); this host is {sys.platform}. Preview a worktree with "
            f"./dev-backend.sh instead."
        )
except ImportError as exc:
    _POD_ERROR = f"the pod subsystem could not be imported: {exc}"


# --- async run tracking ---
_RUNS: dict[str, dict] = {}
_RUNS_LOCK = LoopBoundLock()
_SYNC_LOCK = LoopBoundLock()


def _find_cli() -> list[str]:
    """Invoke the kirocrew CLI as a module of OUR interpreter.

    Never resolved through the filesystem: a `kirocrew` shim planted in an
    agent-writable PATH entry (or venv bin) would become an absolute path
    that bypasses the trusted-binary gate. `sys.executable -m` pins the CLI
    to the exact code identity this backend is already running.

    Targets the ``kiro_crew`` PACKAGE (its ``__main__``), NOT ``kiro_crew.cli``:
    ``cli.py`` has no ``if __name__ == "__main__"`` guard, so
    ``python -m kiro_crew.cli <cmd>`` imports the module, runs no ``main()`` and
    exits 0 with NO output — turning every pod op (up/down/restart/provision)
    into a SILENT no-op the backend then reports as success (a stopped pod that
    keeps running, the confirmed "Stopped but still up" bug). The package
    ``__main__`` also performs the SSL-cert / UTF-8-console setup that must run
    before ``kiro_crew.cli`` is imported, so it is the only correct ``-m`` entry.

    The argv is the backend SDK's ``isolated_python_argv``, the one the gateway gives its
    own CLI children, so ``-s`` is added exactly where theirs get it.
    """
    return isolated_python_argv("-P", "-m", "kiro_crew")


# Git hardening injected as ENVIRONMENT (same precedence as `git -c`, which
# overrides every config file) so EVERY git invocation from this handler —
# foreground inspection, the unattended background fetch, rebase, sync pull,
# and any git a build step runs — is neutralized at one chokepoint instead of
# per-call-site flags. The config keys are attacker-configurable via an
# agent-writable ``.git/config`` and would otherwise execute code:
#   * protocol pin  — ``ext::``/custom remote helpers refused by git itself
#   * core.fsmonitor / core.hooksPath — repo-registered executables
#   * credential.helper (reset to empty list) — helper commands
#   * core.sshCommand (pinned to plain ``ssh``) — arbitrary command on fetch
#
# GIT_NO_REPLACE_OBJECTS is the odd one out: not a config key and not about code
# execution, but about WHICH OBJECT GRAPH git answers from. A
# ``refs/replace/<oid>`` ref substitutes one object for another in every read, so
# ``log``, ``rev-list --count``, ``merge-base`` and ``merge --ff-only`` all answer
# about the SUBSTITUTE graph — a history no checked-out commit names. Every git
# answer this handler acts on is a statement about the checkout on disk, so the
# real graph is the only one that answers the question asked. Grafting is a
# legitimate local operation (``git replace``), so this is a correctness pin
# first and a tamper pin second, and it is an env var rather than a config pair
# so no config precedence applies to it at all. ``update_governance`` and
# ``auto_improvement``'s clone setup already pin it for the same reason.
#
# GIT_OPTIONAL_LOCKS is the other non-config pin, and it is about WHAT GIT WRITES
# on a read. ``git status`` refreshes the index's stat cache and saves it back,
# taking ``index.lock`` to do so, which makes a command that is a read to its
# caller a WRITE to the repository. Every fleet render runs one per row, so the
# fleet contends with the operator's own git for the lock on the ordinary path.
# Set to ``0`` here rather than as a ``--no-optional-locks`` flag per call site so
# the argv this handler builds stays the subcommand it names, and so a read added
# later inherits it. Nothing this handler needs is lost: the porcelain answer is
# identical, and a real mutation still takes the locks it REQUIRES.
# Harmless for non-git commands (pip/npm ignore GIT_*).
_GIT_ENV_NEUTRALIZERS: dict[str, str] = {
    "GIT_ALLOW_PROTOCOL": "https:ssh",
    "GIT_PROTOCOL_FROM_USER": "0",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_CONFIG_COUNT": "9",
    "GIT_CONFIG_KEY_0": "core.fsmonitor",
    "GIT_CONFIG_VALUE_0": "false",
    "GIT_CONFIG_KEY_1": "core.hooksPath",
    # ``os.devnull``, not ``/dev/null``: on Windows git resolves ``/dev/null``
    # against the working drive as ``\dev\null\<hook>``, a folder another local
    # user can create and fill with a program git then runs as the hook.
    "GIT_CONFIG_VALUE_1": os.devnull,
    "GIT_CONFIG_KEY_2": "credential.helper",
    "GIT_CONFIG_VALUE_2": "",
    "GIT_CONFIG_KEY_3": "core.sshCommand",
    "GIT_CONFIG_VALUE_3": "ssh",
    # Signature VERIFICATION is a third code-execution vector beside the two above,
    # and it is reached by a READ: ``[log] showSignature=true`` in a repository's own
    # config makes git verify every signature it prints, and verification EXECS the
    # program these keys name. ``.git/config`` is agent-writable, which is the same
    # premise that makes ``core.fsmonitor`` and ``core.hooksPath`` worth pinning
    # here. ``update_governance`` pins the same key against the same vector.
    #
    # All four spellings, not just ``gpg.program``: ``gpg.<format>.program`` selects
    # the program per signature format, and ``gpg.openpgp.program`` is a synonym for
    # ``gpg.program`` that overrides it -- pinning only the bare key would leave the
    # synonym as an unpinned way to name the same exec.
    "GIT_CONFIG_KEY_4": "gpg.program",
    "GIT_CONFIG_VALUE_4": "true",
    "GIT_CONFIG_KEY_5": "gpg.openpgp.program",
    "GIT_CONFIG_VALUE_5": "true",
    "GIT_CONFIG_KEY_6": "gpg.ssh.program",
    "GIT_CONFIG_VALUE_6": "true",
    "GIT_CONFIG_KEY_7": "gpg.x509.program",
    "GIT_CONFIG_VALUE_7": "true",
    # The TRIGGER, pinned beside the four programs it would exec. ``showSignature``
    # is what turns a plain ``git log`` into a verifying one, so pinning only the
    # programs would leave every log read able to spawn a child -- ``true`` now, but
    # a program name is a value and this is a place not to depend on one.
    #
    # Pinned HERE rather than as ``--no-show-signature`` at each ``log`` call site,
    # for the reason GIT_OPTIONAL_LOCKS above is: the argv this handler builds keeps
    # naming just its subcommand, and a ``log`` read added later inherits the pin
    # instead of having to remember a flag. The flag form also has a measured cost --
    # a global flag in the argv breaks the shard tests whose stubs match the argv
    # they expect.
    "GIT_CONFIG_KEY_8": "log.showSignature",
    "GIT_CONFIG_VALUE_8": "false",
}

# The credential.helper reset above kills repo-injected helpers (the attack
# vector) but ALSO the operator's own GLOBAL helper (e.g. `gh auth
# git-credential`), breaking https pulls with "could not read Username".
# The global config file is operator-owned — outside the repo attack surface
# the neutralizer targets — so its helper entries are trusted and re-pinned
# AFTER the reset. Env precedence still guarantees a repo-level helper can
# never win. Loaded once at startup; None means "not loaded yet" (probe-safe).
_GIT_TRUSTED_HELPERS: dict[str, str] | None = None


# Non-persistent OS-keychain helpers: credentials go to the system keychain,
# never to an attacker-readable file. `store` and `cache` are deliberately
# EXCLUDED (they persist/relay secrets and accept file-path arguments).
_KEYCHAIN_HELPER_NAMES = frozenset(
    {"osxkeychain", "manager", "manager-core", "libsecret", "wincred"}
)


def _sanitize_helper_value(val: str) -> str | None:
    """Map a configured credential helper to a SYNTHESIZED trusted command.

    ``~/.gitconfig`` is same-user writable — strict-tier build code can edit
    it, and any helper loaded at the NEXT startup runs in the
    credential-bearing standard tier AND receives the acquired secret on
    stdin via git's ``store`` action. Provenance of the first executable is
    NOT sufficient: ``!/usr/bin/sh -c '...'`` has a trusted argv[0] but
    exfiltrates the token through its arguments. So the configured value is
    never executed as-is; it only SELECTS from a fixed allowlist:

    - a ``!<anything ending in gh> auth git-credential`` shape (exactly
      three argv tokens) selects the gh helper, re-synthesized from
      ``_trusted_bin("gh")`` (system dirs or the operator unit-file
      override) — the configured path itself is discarded;
    - a bare single-token OS-keychain helper name (osxkeychain, manager,
      manager-core, libsecret, wincred) passes through and resolves as
      ``git-credential-<name>`` via git's exec path under OUR pinned PATH;
    - persistent helpers (``store``, ``cache``), arbitrary ``!`` commands,
      absolute paths, and any helper carrying arguments are rejected.

    Returns the trusted helper value, or ``None`` to reject.
    """
    if not val:
        return None
    if val.startswith("!"):
        try:
            argv = shlex.split(val[1:])
        except ValueError:
            return None
        if len(argv) != 3 or argv[1:] != ["auth", "git-credential"]:
            return None
        gh_names = ("gh", "gh.exe") if IS_WINDOWS else ("gh",)
        if Path(argv[0]).name not in gh_names:
            return None
        trusted_gh = _trusted_bin("gh")
        if trusted_gh is None:
            return None
        # git runs a ``!`` helper through ``sh -c``; quote the path so one with a
        # space or backslashes (``C:\Program Files\GitHub CLI\gh.exe``) stays one word.
        return f"!{shlex.quote(trusted_gh)} auth git-credential"
    if len(val.split()) != 1:
        return None
    return val if val in _KEYCHAIN_HELPER_NAMES else None


if IS_WINDOWS:  # pragma: no cover - exercised on Windows hosts
    _TRUSTED_BIN_DIRS = tuple(
        str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / sub)
        for sub in (r"Git\cmd", r"Git\bin", "GitHub CLI", "nodejs")
    ) + (str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"),)
else:
    # Homebrew/Linuxbrew prefixes are included: they are where a `gh` (and often
    # `git`) the user installed themselves actually lives, and the resolved-target
    # checks below still reject anything writable by us or under $HOME. Without
    # them a stock `brew install gh` was invisible to Dev Fleet.
    _TRUSTED_BIN_DIRS = (
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/opt/homebrew/bin",
        "/home/linuxbrew/.linuxbrew/bin",
    )
_TRUSTED_PATH = os.pathsep.join(_TRUSTED_BIN_DIRS)
_TRUSTED_BIN_CACHE: dict[str, str | None] = {}
_BUILD_PATH_CACHE: str | None = None
#: Set by :func:`_invalidate_toolchain_cache`: the next :func:`_build_path` has the Node
#: search walk again (``node_bin_dirs(refresh=True)``) instead of answering from the
#: result the process kept.
_NODE_DIRS_STALE = False


def _build_path() -> str:
    """``_TRUSTED_PATH`` with the node toolchain dirs prepended.

    BLOCKING: ``node_bin_dirs()`` walks the filesystem (globs + stats + one
    small read). On an NFS-backed ``$HOME`` those are not microseconds, so this
    must never be first-called on the event loop — it would stall every backend
    request and health check behind one directory scan.

    Callers on an async path therefore await :func:`_warm_build_path` first,
    which resolves it on the app's thread pool. After that the underlying
    resolver is ``lru_cache``d and this is a pure in-memory read, which is why
    :func:`_build_env` can stay synchronous.
    """
    global _BUILD_PATH_CACHE, _NODE_DIRS_STALE
    if _BUILD_PATH_CACHE is None:
        refresh = _NODE_DIRS_STALE
        dirs = node_bin_dirs(refresh=True) if refresh else node_bin_dirs()
        if refresh:
            _NODE_DIRS_STALE = False
        _BUILD_PATH_CACHE = os.pathsep.join([*dirs, _TRUSTED_PATH])
    return _BUILD_PATH_CACHE


async def _warm_build_path() -> None:
    """Resolve the node toolchain off the event loop, once per process.

    Idempotent and cheap after the first call (a ``None`` check). Called from
    ``dev_fleet_startup`` so the common case is warm before any request, and
    again at the top of every async handler that constructs a build env — a
    handler must not depend on startup having run (tests, and any future entry
    point that skips it).
    """
    if _BUILD_PATH_CACHE is not None:
        return
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(blocking_executor(), _build_path)


def _invalidate_toolchain_cache() -> None:
    """Forget the memoized node-toolchain resolution.

    Both layers are memoized for the process lifetime: ``node_bin_dirs()`` is
    ``lru_cache``d and ``_BUILD_PATH_CACHE`` is filled once. That is right for a
    hot path but wrong for a REMEDY: the "npm not found" banner tells the user to
    run ``ensure-node.sh``, which writes the marker file this resolver reads — so
    without dropping both caches a long-lived gateway would keep serving the same
    error after the user had already fixed the host. Called only from the
    not-found path, so a working resolution is never discarded.

    The walk itself waits for the next :func:`_build_path`, which the retry resolves
    off the event loop: walking here would search before the user ran the remedy, keep
    that answer, and fail the retry the banner promises.
    """
    global _BUILD_PATH_CACHE, _NODE_DIRS_STALE
    _BUILD_PATH_CACHE = None
    _NODE_DIRS_STALE = True


# Upper bound on a propagated "sandbox unavailable" message. Wide enough to
# carry the sandbox layer's remedy sentence (the actionable half, appended after
# a ~180-char preamble) into the Discovery Error banner, while still bounding an
# arbitrarily long stderr.
_SANDBOX_ERR_MAX = 900

# Upper bound on a propagated generic git-discovery error. Git's own failure
# messages are short ("fatal: not a git repository", "cannot change to ..."),
# so a tight cap keeps the Discovery Error banner readable while still bounding
# an arbitrarily long stderr from a broken repo.
_GIT_ERR_MAX = 300

# Identity for the "no trusted executable" failure, so callers can branch on
# the CLASS of failure instead of re-matching prose: `_run_cmd` puts this
# prefix on the stderr it synthesizes when `_trusted_bin` resolves nothing,
# and error paths that want to name the remedy (set the per-tool override in
# the service environment) test `startswith` on it. Deliberately a constant,
# not an exception type: `_run_cmd` reports every failure through its
# (rc, stdout, stderr) tuple and callers already handle it that way.
_UNRESOLVED_TOOL_PREFIX = "no trusted executable for "


def _bin_override_var(name: str) -> str:
    """Env var that overrides trusted-bin resolution for *name*.

    Single source of truth shared by `_trusted_bin` (which reads it) and the
    user-facing remedy messages (which name it) — deriving it twice is how the
    advertised remedy drifts from the one that works.
    """
    return f"KIROCREW_DEVFLEET_BIN_{name.upper().replace('-', '_')}"


def _unresolved_tool_message(name: str) -> str:
    """User-facing message for an unresolved trusted tool.

    Blames the HOST toolchain, not the checkout (folding this failure into
    "git worktree discovery failed in <repo>" sends users to debug a healthy
    repository), and names the operator remedy in the same voice as the
    missing-checkout branch. The
    trusted-PATH detail stays in the log line, not here: it is unactionable
    noise in a UI banner.
    """
    return (
        f"no trusted {name!r} executable found on this host — the checkout "
        f"itself is not the problem. Set {_bin_override_var(name)} to an "
        f"absolute path in the gateway's service environment (it needs a "
        "restart to be seen)."
    )


def _trusted_bin(name: str) -> str | None:
    """Resolve *name* to a canonical executable in a system or Homebrew bin dir.

    The service PATH starts with agent-writable directories (worktree venv,
    ~/.local/bin) — resolving through it would let a planted `git`/`gh`
    shim run inside the credential-bearing standard tier. Only executables
    physically inside the trusted dirs whose resolved target is unwritable by
    us and outside $HOME qualify; fail closed otherwise.
    """
    if name in _TRUSTED_BIN_CACHE:
        return _TRUSTED_BIN_CACHE[name]
    resolved: str | None = None
    # Operator escape hatch for hosts where the tool lives outside the
    # system dirs (e.g. gh in ~/.local/bin): an explicit absolute path set
    # in the SERVICE environment (operator-owned unit file), never derived
    # from the inherited PATH.
    override = os.environ.get(_bin_override_var(name))
    if (
        override
        and Path(override).is_absolute()
        and Path(override).is_file()
        and os.access(override, os.X_OK)
    ):
        _TRUSTED_BIN_CACHE[name] = override
        return override
    suffixes = ("", ".exe", ".cmd") if IS_WINDOWS else ("",)
    for d in _TRUSTED_BIN_DIRS:
        for suffix in suffixes:
            cand = Path(d) / (name + suffix)
            try:
                if not (cand.is_file() and os.access(cand, os.X_OK)):
                    continue
                # System binaries legitimately symlink outside the bin dirs
                # (e.g. /usr/bin/npm -> /usr/lib/node_modules/...). Require
                # the RESOLVED target to be system-owned: root uid, not
                # writable by others, and never under the user's HOME.
                real = cand.resolve()
                st = real.stat()
                if str(real).startswith(str(Path.home().resolve()) + os.sep):
                    continue
                # System-owned invariant that survives userns uid mapping:
                # the resolved target must not be writable by US and must
                # carry no group/other write bits. A user-planted shim is
                # writable by its planter; real system binaries are not.
                if IS_POSIX and (os.access(real, os.W_OK) or st.st_mode & 0o022):
                    continue
                # Pin the RESOLVED target, not the entry we searched: a bin-dir
                # entry can itself be a user-writable symlink (Homebrew's
                # `bin/gh -> ../Cellar/...`), so caching the link path would let
                # it be repointed between validation and execution. The real
                # path we just vetted is what gets spawned.
                resolved = str(real)
                break
            except OSError:
                continue
        if resolved:
            break
    _TRUSTED_BIN_CACHE[name] = resolved
    return resolved


def _toolchain_bin(name: str) -> str | None:
    """Resolve a NODE-TOOLCHAIN executable (``npm``/``node``/``npx``).

    Deliberately NOT ``_trusted_bin``. That function fails closed on anything
    under ``$HOME`` or writable by us, because it resolves ``git``/``gh`` -- the
    binaries that run in the CREDENTIAL-BEARING standard tier, where a planted
    shim would exfiltrate the operator's token. npm is a different case in both
    directions:

    * It is only ever spawned in the ``strict`` tier under
      :func:`_build_env` (no credential helpers), and it already executes
      worktree-controlled ``package.json`` scripts -- arbitrary code, by design.
      Requiring a system-owned npm buys nothing there.
    * Kiro Crew's own supported installer (``install.sh --mise`` /
      ``ensure-node.sh``) puts node under ``$HOME``, so ``_trusted_bin`` returned
      ``None`` for npm on exactly the hosts Kiro Crew set up itself, and Pull+Build
      failed with "no trusted executable for 'npm'".

    Managed toolchain first, system npm second: a distribution's node can be
    older than ``website/package.json``'s ``engines`` (Amazon Linux 2023 ships
    node 18 against ``>=22.12.0``), while ``ensure-node.sh`` installs a version
    chosen to satisfy the build.
    """
    return find_node_tool(name, _TRUSTED_PATH) or _trusted_bin(name)


def _hook_scan_target(cmd: list[str], cwd: str | None) -> str | None:
    """The repository a git ``cmd`` reads (its ``-C`` path, else *cwd*), or ``None``
    when ``cmd`` does not run git."""
    if not cmd or os.path.splitext(os.path.basename(cmd[0]))[0].lower() != "git":
        return None
    base = cwd if cwd is not None else os.getcwd()
    target = cmd[2] if len(cmd) > 2 and cmd[1] == "-C" else base
    return os.path.join(base, target)


def _with_config_hooks_off(
    cmd: list[str], cwd: str | None, env: dict | None = None, mode: str = "standard"
) -> list[str]:
    """``cmd`` with every config-defined git hook disabled, when ``cmd`` runs git.

    A hook defined in config (``hook.<name>.command``, git 2.54+) is not reached by the
    ``core.hooksPath`` pin in :data:`_GIT_ENV_NEUTRALIZERS`, and its name is the
    repository's choice, so each one git can see is disabled by name. The names come
    from the backend SDK's ``git_hook_disable_args``, which lists them with the git the
    call runs, ``cmd[0]``, inside the OS sandbox at *mode* with *env*: pass the mode and
    env the real call runs with. Any other command is returned unchanged. BLOCKING: call
    it on a worker thread. Raises :class:`GitHookScanError` when the names cannot be
    listed safely, :class:`SandboxUnavailableError` when the host cannot sandbox the
    listing, and ``ValueError`` when ``cmd[0]`` is not the absolute path of an
    executable file.
    """
    target = _hook_scan_target(cmd, cwd)
    if target is None:
        return cmd
    return [cmd[0], *git_hook_disable_args(target, mode=mode, env=env, git=cmd[0]), *cmd[1:]]


async def _with_config_hooks_off_sandboxed(
    cmd: list[str], cwd: str | None, env: dict, mode: str
) -> list[str]:
    """:func:`_with_config_hooks_off` for a caller on the event loop.

    The backend SDK's ``git_hook_disable_args_async``: the same listing with the same
    git, sandboxed at *mode* with *env*, run on a worker pool, for a caller whose real
    git call reaches an agent-selected remote from the gateway process. *mode* may be
    ``INSTALL_SANDBOX_MODE``, which the gateway resolves to the install's own tier for
    the listing as it does for the real call, so the scan is confined like the call it
    protects (the backend SDK's ``run_git_isolated`` does the same). Non-git
    ``cmd`` is returned unchanged. Raises as :func:`_with_config_hooks_off` does.
    """
    target = _hook_scan_target(cmd, cwd)
    if target is None:
        return cmd
    disable = await git_hook_disable_args_async(target, mode=mode, env=env, git=cmd[0])
    return [cmd[0], *disable, *cmd[1:]]


#: Per-read chunk for the capped drain. One kernel pipe buffer's worth, so a flooding
#: child is noticed within a chunk of crossing the cap rather than after a large read.
_READ_CHUNK = 65536


async def _communicate_capped(
    proc: "asyncio.subprocess.Process", limit: int
) -> tuple[bytes, bytes, bool]:
    """Drain ``proc``'s stdout and stderr concurrently with a hard byte cap on each.

    stdout is the remote's payload (an ``ls-remote`` ref list): once more than ``limit``
    bytes arrive the child is killed and ``exceeded`` is returned ``True`` so the caller
    refuses with a worded reason. Killing is required, not optional -- a half-drained
    stdout pipe would wedge a flooding child on a full write buffer until the timeout,
    which is the very stall this guards against. stderr (fetch sideband/progress) is kept
    as a rolling TAIL of at most ``limit`` bytes, so a flood cannot grow the gateway
    process while git's final ``fatal:`` line still survives for the error message; a
    stderr flood past ``limit`` also kills the child. Time is still bounded by the
    caller's ``wait_for`` timeout. Returns ``(stdout, stderr, exceeded)``.
    """
    stdout_reader = proc.stdout
    stderr_reader = proc.stderr
    assert stdout_reader is not None and stderr_reader is not None  # PIPE at both, by caller
    killed = False

    async def _kill_once() -> None:
        # Kill, never read. Both drains are already awaiting the two pipes and read them
        # to EOF, so `kill_and_reap` -- whose reap is a `communicate()` --
        # would read the streams they hold, which asyncio refuses with a RuntimeError.
        # The exit status is collected by the `wait()` after the drains finish.
        nonlocal killed
        if not killed:
            killed = True
            if proc.returncode is None:
                # Not reaped yet, so the pid is still this child's: the tree kill
                # cannot reach a process that has since reused it.
                await _kill_tree(proc.pid)
            try:
                proc.kill()
            except ProcessLookupError:
                pass

    async def _drain_head(reader: asyncio.StreamReader) -> tuple[bytes, bool]:
        buf = bytearray()
        over = False
        while True:
            chunk = await reader.read(_READ_CHUNK)
            if not chunk:
                break
            if not over:
                buf.extend(chunk)
                if len(buf) > limit:
                    del buf[limit:]
                    over = True
                    await _kill_once()
            # Past the cap keep reading to EOF (discarding) so the dying child's
            # pipe drains and ``wait`` below cannot block on a full buffer.
        return bytes(buf), over

    async def _drain_tail(reader: asyncio.StreamReader) -> bytes:
        buf = bytearray()
        seen = 0
        while True:
            chunk = await reader.read(_READ_CHUNK)
            if not chunk:
                break
            seen += len(chunk)
            buf.extend(chunk)
            if len(buf) > limit:
                del buf[: len(buf) - limit]
            if seen > limit:
                await _kill_once()
        return bytes(buf)

    (out, exceeded), err = await asyncio.gather(
        _drain_head(stdout_reader), _drain_tail(stderr_reader)
    )
    # Both pipes are at EOF, so this cannot block on a full buffer, killed or not.
    await proc.wait()
    return out, err, exceeded


async def _run_cmd(
    cmd: list[str],
    *,
    cwd: str | None = None,
    env: dict | None = None,
    timeout: int = 30,
    mode: str = "standard",
    pre_spawn: Callable[[], Awaitable[str | None]] | None = None,
    sandboxed_hook_scan: bool = False,
    max_output_bytes: int | None = None,
    at_install_tier: bool = False,
    keep_session_services: bool = False,
) -> tuple[int, str, str]:
    """Run a subprocess asynchronously, return (returncode, stdout, stderr).

    ``keep_session_services`` is for the pod CLI calls that start, stop or read pod
    units only. On a gateway whose sandboxed spawn takes that keyword it asks the SDK to
    leave the user service manager reachable for that one child, which Kiro Crew's
    sandbox keeps from every other sandboxed child; a gateway without it reaches the
    manager anyway.

    *mode* is ``standard`` or ``strict``: the tier the hook-name scan and the child are
    prepared at, and the one the credential helpers follow (added at ``standard`` only).

    ``sandboxed_hook_scan``, ``max_output_bytes`` and ``at_install_tier`` are opt-in and
    each defaults to the behavior every other caller gets, so the shared path is
    unchanged for them. They exist for two callers. The first reaches an agent-selected
    REMOTE from the gateway process (``release_worktree``'s network steps, through
    ``_run_network_git``) and passes all three. ``sandboxed_hook_scan=True`` runs the hook-name
    scan through the SDK's async form (``_with_config_hooks_off_sandboxed``) and refuses on any
    error it raises; ``max_output_bytes`` caps and incrementally drains stdout/stderr, killing
    the child and refusing past the cap (``_communicate_capped``) so a hostile
    advertisement cannot fill the gateway; and ``at_install_tier=True`` prepares the
    scan and the child at ``INSTALL_SANDBOX_MODE``, the install's own tier, which the
    gateway resolves and floor-clamps itself and which can be ``cc``. *mode* is then
    the tier the caller read from the same install (``release_worktree._network_tier``),
    and it decides only the credential helpers. The second, ``release_worktree._local_git``
    (the local steps, where the SDK's strict git runner refuses), passes ``sandboxed_hook_scan``
    alone, because the route runner's scan it stands in for answered any error as a refusal.
    With the defaults the scan is ``_with_config_hooks_off`` on the app's thread pool and the
    read is ``proc.communicate()``. Both scans list the names through the SDK's sandbox.

    ``pre_spawn`` is a last gate evaluated AFTER sandbox preparation and IMMEDIATELY
    before the child is spawned — the spawn is the only await that follows it. It
    returns ``None`` to proceed or a reason to refuse (``(-1, "", reason)``). The
    worktree removal passes its lease renewal here, so "the gateway still excludes
    a cutover from this worktree" is proven with nothing of unbounded duration —
    the preparation hop included — left between the proof and the mutation.

    Every spawn is prepared by the backend SDK's ``sandboxed_argv_async`` (OS
    isolation + credential-scrubbed env): these commands run against agent-influenced
    repositories whose config can execute code, so the gateway's
    credential-bearing environment must never reach them.

    ``_GIT_ENV_NEUTRALIZERS`` pins transports AND neutralizes every
    repo-controlled execution vector (fsmonitor/hooks/credential
    helper/sshCommand) for every git this handler ever runs.
    """
    base_env = dict(env) if env is not None else dict(os.environ)
    # Pin executable + PATH to trusted system dirs: the inherited service
    # PATH begins with agent-writable dirs, where a planted git/gh shim
    # would otherwise run with workflow credentials on every auto-refresh.
    # Only a bare name is resolved; an absolute path (``C:\...`` on Windows too)
    # was chosen by the caller and runs as given.
    if cmd and "/" not in cmd[0] and not os.path.isabs(cmd[0]):
        # A cache miss stats and resolves candidates under _TRUSTED_PATH: filesystem
        # work, so it hops off the loop like the preparation step below.
        trusted = await asyncio.get_running_loop().run_in_executor(
            blocking_executor(), _trusted_bin, cmd[0]
        )
        if trusted is None:
            return -1, "", (f"{_UNRESOLVED_TOOL_PREFIX}{cmd[0]!r} in {_TRUSTED_PATH}")
        cmd = [trusted, *cmd[1:]]
    base_env["PATH"] = _TRUSTED_PATH
    base_env.update(_GIT_ENV_NEUTRALIZERS)
    spawn_mode = INSTALL_SANDBOX_MODE if at_install_tier else mode
    try:
        if sandboxed_hook_scan:
            cmd = await _with_config_hooks_off_sandboxed(cmd, cwd, dict(base_env), spawn_mode)
        else:
            cmd = await asyncio.get_running_loop().run_in_executor(
                blocking_executor(), _with_config_hooks_off, cmd, cwd, dict(base_env), spawn_mode
            )
    except GitHookScanError as exc:
        return -1, "", f"git hook config refused: {exc}"
    except ValueError as exc:
        # The SDK checks the git it lists with before it starts one; a git it cannot
        # vouch for is one the call does not run.
        return -1, "", f"git hook config refused: {exc}"
    except SandboxUnavailableError as exc:
        # Either scan fails closed where the real call's preparation below would.
        return -1, "", f"sandbox unavailable: {exc}"
    except RuntimeError as exc:
        # Scoped to the opt-in scan, so any other error on the default path stays loud.
        if not sandboxed_hook_scan:
            raise
        return -1, "", f"sandbox unavailable: {exc}"
    # Credential helpers only for gateway-controlled commands at "standard"
    # (background fetch, PR queries). "strict" invocations run in the
    # repo-controlled tier (rebase applying worktree commits) and get none.
    if mode == "standard" and _GIT_TRUSTED_HELPERS:
        base_env.update(_GIT_TRUSTED_HELPERS)
    cleanup: str | None = None
    try:
        # Off the loop and shielded from cancellation: the preparation can cold-probe
        # the sandbox backend with a blocking subprocess.
        keep = (
            {"keep_session_services": True}
            if keep_session_services and _spawn_takes_keep_session_services()
            else {}
        )
        cmd, env, cleanup = await sandboxed_argv_async(cmd, mode=spawn_mode, env=base_env, **keep)
    except RuntimeError as exc:
        # Fail closed: no sandbox backend and unsandboxed exec not opted in.
        return -1, "", f"sandbox unavailable: {exc}"
    if pre_spawn is not None:
        refusal = await pre_spawn()
        if refusal is not None:
            if cleanup:
                try:
                    os.unlink(cleanup)
                except OSError:
                    pass
            return -1, "", refusal
    try:
        proc = await create_subprocess_limited(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            # Kernel RLIMIT ceilings for the sandboxed child (fork bomb / FD /
            # mem / CPU) — required for every chokepoint-routed spawn.
            # Own process group so a timeout kill reaps descendants (e.g.
            # `pod up` spawning pip), matching _start_run.
            start_new_session=IS_POSIX,
            creationflags=(
                subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
                if IS_WINDOWS
                else 0
            ),
        )
    except OSError as exc:
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass
        return -1, "", f"spawn failed: {exc}"
    try:
        try:
            if max_output_bytes is not None:
                stdout, stderr, exceeded = await asyncio.wait_for(
                    _communicate_capped(proc, max_output_bytes), timeout=timeout
                )
                if exceeded:
                    # _communicate_capped already killed the child on overflow, so a
                    # flooding remote cannot wedge a half-drained pipe until the timeout.
                    return (
                        -1,
                        "",
                        (
                            f"the remote sent more than {max_output_bytes} bytes; "
                            "the command was stopped"
                        ),
                    )
            else:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            await _kill_tree(proc.pid)
            await kill_and_reap(proc)
            return -1, "", f"timeout ({timeout}s)"
        except asyncio.CancelledError:
            # Backend shutdown/restart cancels in-flight handlers: the child
            # runs in its own process group and would outlive us (a canceled
            # rebase never reaches its --abort path, wedging the worktree).
            # kill_and_reap is best-effort throughout, so an already-reaped
            # child cannot REPLACE the in-flight CancelledError with
            # ProcessLookupError and swallow the cancellation.
            await _kill_tree(proc.pid)
            await kill_and_reap(proc)
            raise
        return (
            # An unknown status is a FAILURE, not a success. ``or 0`` mapped None to
            # 0, and 0 is what every caller here reads as "that worked": a row would
            # report a clean tree, and a mutation's caller would go on to the next
            # step, on the strength of an exit status nobody ever saw. None is
            # reachable after ``communicate`` returns on a child whose status the
            # event loop has not reaped yet, so it is not a theoretical branch.
            proc.returncode if proc.returncode is not None else -1,
            (stdout or b"").decode(errors="replace"),
            (stderr or b"").decode(errors="replace"),
        )
    finally:
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass


async def _run_uninterruptible(coro: Any) -> Any:
    """Await *coro* to completion even if THIS caller is cancelled.

    ``asyncio.shield`` alone is not enough for a destructive, lock-guarded git
    mutation: it stops the cancellation from reaching the inner command, but
    the outer ``await`` still raises ``CancelledError`` immediately, so the
    caller unwinds -- releasing _GIT_MUTATION_LOCK / _MAKE_LIVE_LOCK -- while
    the detached git child is still writing, and a new mutation could race it.

    Run the coroutine as a task and, if a cancellation lands on our await,
    keep re-awaiting (shielded) until the task is actually done before
    re-raising. Repeat cancellations (e.g. a shutdown hard-timeout after the
    first cancel) are absorbed only for the drain -- the same pattern the run
    worker uses to reap a mid-spawn subprocess. The inner git command is
    ``_run_cmd``, which is timeout-bounded, so the drain terminates.
    """
    task = asyncio.ensure_future(coro)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            if cancelled:
                raise asyncio.CancelledError
            return result
        except asyncio.CancelledError:
            cancelled = True
            if not task.done():
                continue
            # Task finished; propagate the cancellation the caller requested,
            # but only after the mutation is complete.
            raise


def _kill_tree_sync(pid: int) -> None:
    """Kill *pid*'s group, then any descendant that escaped it.

    The group kill alone is not sufficient: a descendant spawned with its own
    session (``start_new_session`` / ``CREATE_NEW_PROCESS_GROUP``) sits in a
    different process group, so POSIX ``killpg`` never reaches it. Sync/provision
    run worktree-controlled build tooling that does exactly this, and an escaped
    npm/vite keeps building and publishing into ``website/dist`` after the run
    is declared dead — a later sync then stages a bundle a live writer is still
    replacing.

    Descendants are enumerated FIRST: killing reparents survivors to init and
    erases the PPID links that identify them. Each survivor is killed via its
    own tree kill so a nested group (npm -> vite) goes down with it.
    """

    descendants = platform_compat.process_descendants(pid)
    try:
        platform_compat.kill_process_tree(pid)
    except (ProcessLookupError, OSError, ValueError):
        pass
    for child in descendants:
        try:
            platform_compat.kill_process_tree(child)
        except (ProcessLookupError, OSError, ValueError):
            # Already reaped by the group kill, or a pid we may not be able
            # to signal — the primary kill has happened either way.
            continue


async def _kill_tree(pid: int) -> None:
    """Kill a process tree without blocking the event loop (taskkill/killpg/ps
    are synchronous syscalls/subprocesses — run them on the executor)."""
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(blocking_executor(), _kill_tree_sync, pid)
    except (ProcessLookupError, OSError):
        pass


# Active background runs: rid -> (worker task, subprocess). Tracked so
# gateway cleanup can kill process trees instead of orphaning pip/npm.
_ACTIVE_RUNS: dict[str, tuple[asyncio.Task, Any]] = {}

# Shutdown admission control: once dev_fleet_cleanup starts, no new run may
# register in _ACTIVE_RUNS.  The lock is held only for the two fast dict
# operations that constitute the critical section (read flag + register, or
# set flag + snapshot) — it is never held across slow kill/await calls, so
# there is no risk of asyncio lock contention or done-callback deadlocks.
# LoopBoundLock (not a bare asyncio.Lock) because a module-global primitive
# binds to the import-time loop and raises RuntimeError from any other loop
# (Python 3.10+) — this module is imported once but serves
# whichever loop the gateway runs.
_SHUTDOWN_ADMISSION_LOCK = LoopBoundLock()
_SHUTDOWN_IN_PROGRESS = False


_RUNS_MAX_COMPLETED = 50


#: ``_start_run`` label of the sync. The diagnosis stamp is gated on it because
#: the sync runner is the only script that enforces the reserved-code
#: reservation; a `provision` run reaches the same stamp while executing an
#: agent-authored branch, and must not be able to assert a cause.
_SYNC_RUN_LABEL = "sync"


#: The preflight probe's source, captured ONCE at import.
#:
#: The snapshot has to be of the code THIS gateway is running, not of whatever is
#: on disk when a sync happens. Copying the file at sync time left a window from
#: gateway start until the button press in which the module could be rewritten,
#: and the copy is then executed as the one step trusted to assert a failure
#: cause. Reading at import closes that: these bytes are the same ones the
#: running process imported.
#:
#: ``None`` when the source cannot be read (a frozen or zipimported install has
#: no readable ``__file__``). The sync REFUSES in that case rather than falling
#: back to reading the file later -- the fallback is exactly the window this
#: exists to remove, and refusing is the safe direction.
try:
    _PREFLIGHT_SOURCE: bytes | None = Path(npm_preflight.__file__).read_bytes()
except OSError:  # pragma: no cover - frozen/zipimported install
    _PREFLIGHT_SOURCE = None

#: The sync runner's source, captured ONCE at import — same contract, same
#: reasons as :data:`_PREFLIGHT_SOURCE` above: the snapshot must be of the code
#: THIS gateway is running, and ``None`` (unreadable ``__file__``) makes the
#: sync REFUSE rather than fall back to reading the file later.
try:
    _SYNC_RUNNER_SOURCE: bytes | None = Path(sync_runner.__file__).read_bytes()
except OSError:  # pragma: no cover - frozen/zipimported install
    _SYNC_RUNNER_SOURCE = None

#: Label of the ONE sync step whose binary is ours, so its exit code can be
#: trusted to mean what :mod:`npm_preflight` says it means. Every other step runs
#: worktree-controlled code and can exit any number it likes, so a reserved code
#: coming from one of those is remapped rather than believed.
#:
#: Named for the OUTCOME rather than the mechanism: this step runs a real install
#: against the incoming lockfile, which on a cold cache is minutes of apparent
#: silence under a 900s timeout. "Preflight" is a term the product does not use
#: anywhere else, and an invented word next to a spinner reads as a hang; "Verify
#: dependencies" reads as work. The runner's trust gate compares against this
#: constant, so the display name and the gate cannot drift apart.
_PREFLIGHT_LABEL = "Verify dependencies"


def _parse_step_marker(text: str) -> tuple[int | None, str | None]:
    """Parse a ``::step::<idx>::<label>`` progress marker into (index, label).

    The sync/build script emits one marker per step (see _sync_start_locked).
    The run worker records the parsed index AND label into the run entry so the
    dashboard can name the CURRENT step ("npm ci") instead of showing a bare
    percentage -- both survive the 60-line output tail window a chatty build
    step would otherwise flush the marker out of. Either element is ``None``
    when absent/malformed; a non-``::step::`` line yields ``(None, None)``.
    """
    if not text.startswith("::step::"):
        return None, None
    parts = text.split("::", 4)  # ['', 'step', '<idx>', '<label>', <rest>]
    idx = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else None
    label = parts[3] if len(parts) >= 4 and parts[3] else None
    return idx, label


async def _start_run(
    label: str,
    cmd: list[str],
    *,
    cwd: str | None = None,
    env: dict | None = None,
    cleanup_paths: list[str] | None = None,
    on_finish: Callable[[], None] | None = None,
) -> str:
    """Start a background subprocess with output streaming and watchdog.

    ``cleanup_paths``: sandbox launcher/profile temp files from
    ``sandboxed_argv_async`` — deleted when the run finishes.

    ``on_finish``: invoked once when the run reaches ANY terminal state
    (done, timeout, spawn failure, shutdown abort, cancellation) — a killed
    run may still have mutated disk, so terminal means finished, not
    succeeded. Must be a cheap synchronous callable; exceptions are logged
    and never propagate into the worker's own cleanup.
    """
    rid = uuid.uuid4().hex[:12]
    # The run KIND, captured before the output loop can touch it. `label` is
    # rebound inside that loop by the `::step::` handler, so by completion it
    # holds the last STEP's label on a run that emits markers and is UNBOUND on
    # one that does not -- reading it at the diagnosis stamp would suppress
    # every real cause on the sync path and raise NameError on a provision.
    run_kind = label
    async with _RUNS_LOCK:
        # Bound memory: evict the oldest COMPLETED runs beyond the cap
        # (running entries are never evicted — reattach depends on them).
        done = sorted(
            (k for k, v in _RUNS.items() if v.get("status") != "running"),
            key=lambda k: _RUNS[k].get("started", 0.0),
        )
        for k in done[: max(0, len(done) - _RUNS_MAX_COMPLETED + 1)]:
            _RUNS.pop(k, None)
        _RUNS[rid] = {
            "status": "running",
            "exit_code": None,
            "label": label,
            "output": [],
            "started": time.time(),
        }

    async def worker() -> None:
        proc: Any = None
        spawn_task: asyncio.Task | None = None
        try:
            try:
                # Spawn on a child task and shield the await. A CancelledError
                # (gateway shutdown cancels in-flight run tasks) that arrives
                # WHILE asyncio is mid-exec would otherwise abandon the child:
                # the OS process is already forked+exec'd but the Process handle
                # is never returned, so nothing can reap it and it outlives the
                # gateway, still mutating the shared checkout. The spawn runs to
                # completion on its own task regardless of our cancellation; the
                # handler below retrieves the handle from ``spawn_task`` and
                # reaps it even when the shielded await itself raised.
                spawn_task = asyncio.ensure_future(
                    create_subprocess_limited(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.STDOUT,
                        cwd=cwd,
                        env=env,
                        # Kernel RLIMIT ceilings: sync/provision execute
                        # worktree-controlled pip/npm code; on hosts without
                        # delegated cgroup v2 the scope limiter is a no-op, so
                        # the per-process rlimit backstop must be present. Build
                        # variant: vite/npm need thousands of descriptors — the
                        # default 1024 NOFILE hard cap EMFILEs the SPA build.
                        profile=RLIMIT_PROFILE_BUILD,
                        # Own process group so a timeout kill reaps descendants
                        # (pip/npm children), not just the immediate CLI process.
                        start_new_session=IS_POSIX,
                        creationflags=(
                            subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
                            if IS_WINDOWS
                            else 0
                        ),
                    )
                )
                proc = await asyncio.shield(spawn_task)
            except OSError as exc:
                async with _RUNS_LOCK:
                    _RUNS[rid]["status"] = "done"
                    _RUNS[rid]["exit_code"] = -1
                    _RUNS[rid]["output"].append(f"[error] spawn failed: {exc}")
                return
            # Stamp the live process handle under the admission lock and
            # re-check the shutdown flag in the SAME critical section. The
            # parent registered this run as ``(task, None)`` before the child
            # existed; cleanup snapshots ``(task, proc)`` tuples and only kills
            # a proc it can SEE. Without this guard a child spawned in the
            # window between registration and this stamp is invisible to a
            # cleanup that already snapshotted -- it skips _kill_tree (proc was
            # None) and only cancels the task, orphaning the child to keep
            # mutating the shared checkout after the gateway exits. If shutdown
            # already snapshotted, reap the just-spawned child ourselves and
            # abort, since our cancellation may not have arrived yet.
            async with _SHUTDOWN_ADMISSION_LOCK:
                if _SHUTDOWN_IN_PROGRESS:
                    await _kill_tree(proc.pid)
                    await kill_and_reap(proc)
                    async with _RUNS_LOCK:
                        _RUNS[rid]["status"] = "done"
                        _RUNS[rid]["exit_code"] = -1
                        _RUNS[rid]["output"].append("[shutdown] run aborted: gateway stopping")
                    return
                if rid in _ACTIVE_RUNS:
                    _ACTIVE_RUNS[rid] = (_ACTIVE_RUNS[rid][0], proc)
            assert proc.stdout is not None
            timed_out = False
            deadline = asyncio.get_event_loop().time() + _RUN_DEADLINE_S

            while True:
                if asyncio.get_event_loop().time() > deadline:
                    timed_out = True
                    await _kill_tree(proc.pid)
                    proc.kill()
                    break
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), timeout=5.0)
                except asyncio.TimeoutError:
                    continue
                if not line:
                    break
                async with _RUNS_LOCK:
                    out = _RUNS[rid]["output"]
                    text = line.decode(errors="replace").rstrip("\n")
                    if text.startswith("::step::"):
                        # Authoritative step index AND label survive the
                        # output-window cap (a chatty build step floods markers
                        # out of the last-60-lines snapshot the API returns).
                        idx, label = _parse_step_marker(text)
                        if idx is not None:
                            _RUNS[rid]["step"] = idx
                        if label is not None:
                            _RUNS[rid]["step_label"] = label
                    out.append(text)
                    if len(out) > 500:
                        del out[: len(out) - 500]

            rc = await proc.wait()
            async with _RUNS_LOCK:
                if timed_out:
                    _RUNS[rid]["status"] = "timeout"
                    _RUNS[rid]["exit_code"] = -1
                    _RUNS[rid]["output"].append(
                        f"[timeout] process killed after {_RUN_DEADLINE_S}s deadline"
                    )
                else:
                    _RUNS[rid]["status"] = "done"
                    _RUNS[rid]["exit_code"] = rc
                    # The failure DIAGNOSIS is derived here, from the exit code,
                    # and never read out of the child's stdout. That stream also
                    # carries worktree-controlled build output, so a marker in it
                    # could be forged by an install script printing the marker
                    # and then failing -- and the dashboard would present the
                    # forgery as authoritative, remedy included.
                    #
                    # An exit code is not self-authenticating either: worktree
                    # code can exit 41 as easily as it can print a marker. What
                    # makes the code trustworthy is the SCRIPT that produced it,
                    # and only the sync runner enforces the reservation (a
                    # reserved code from any step but the probe is demoted to a
                    # plain failure). So only that kind may be stamped. A
                    # `provision` run reaches this same line while executing an
                    # agent-authored branch with no such remapping, and stamping
                    # it would hand back exactly the forged-diagnosis-plus-remedy
                    # this boundary exists to refuse -- latent only for as long as
                    # no consumer reads `cause` off a non-sync run.
                    if run_kind == _SYNC_RUN_LABEL:
                        cause = npm_preflight.explain_exit(rc)
                        if cause:
                            _RUNS[rid]["cause"] = cause
        except asyncio.CancelledError:
            # Gateway shutdown cancels in-flight run tasks. The child runs in
            # its own process group and would outlive us, continuing to mutate
            # the shared checkout after the gateway exits. ``asyncio.shield``
            # re-raises the cancellation immediately while the inner spawn keeps
            # running detached, so ``proc`` may still be None here with the
            # child forked-or-forking. Drain ``spawn_task`` to COMPLETION before
            # reaping: a single ``await asyncio.shield(spawn_task)`` is not
            # enough because a SECOND cancellation (e.g. a shutdown hard-timeout
            # following the first cancel) lands on that await too, and swallowing
            # it into ``proc = None`` would abandon the very child this handler
            # exists to reap. So re-await the shield until the spawn task is
            # actually done, absorbing repeat cancellations only for the drain,
            # then recover the handle, kill/reap the tree, and re-raise so the
            # task still reports cancelled. An OSError result means the spawn
            # itself failed and there is no child to reap.
            if proc is None and spawn_task is not None:
                while not spawn_task.done():
                    try:
                        await asyncio.shield(spawn_task)
                    except asyncio.CancelledError:
                        continue
                    except OSError:
                        break
                if spawn_task.done():
                    try:
                        proc = spawn_task.result()
                    except (OSError, asyncio.CancelledError):
                        proc = None
            if proc is not None and proc.returncode is None:
                await _kill_tree(proc.pid)
                await kill_and_reap(proc)
            raise
        except Exception as exc:  # noqa: BLE001
            # readline() raising (e.g. a single output line exceeding the
            # 64 KiB stream limit -> ValueError/LimitOverrunError) lands
            # here with the subprocess still running — reap the whole tree
            # so a worktree-controlled build can't outlive its run record.
            if proc is not None and proc.returncode is None:
                await _kill_tree(proc.pid)
                await kill_and_reap(proc)
            async with _RUNS_LOCK:
                _RUNS[rid]["status"] = "done"
                _RUNS[rid]["exit_code"] = -1
                _RUNS[rid]["output"].append("[error] " + str(exc))
        finally:
            if on_finish is not None:
                try:
                    on_finish()
                except Exception:  # noqa: BLE001
                    logger.exception("run %s on_finish callback failed", rid)
            for cp in cleanup_paths or []:
                # A caller may register a temp FILE, or a temp directory it
                # created for one (the dependency-only sync stages a snapshot
                # that way). unlink refuses a directory, so fall back to rmdir
                # rather than leaking one temp dir per run.
                try:
                    os.unlink(cp)
                except IsADirectoryError:
                    try:
                        os.rmdir(cp)
                    except OSError:
                        pass
                except PermissionError:
                    # Windows raises PermissionError, not IsADirectoryError,
                    # when unlink is handed a directory.
                    try:
                        os.rmdir(cp)
                    except OSError:
                        pass
                except OSError:
                    pass

    task = asyncio.create_task(worker())
    # Register under the admission lock so this insertion is atomic with
    # respect to dev_fleet_cleanup's flag-set + snapshot.  The lock is held
    # only for these two dict writes (< 1 µs) — never across slow I/O — so
    # it cannot stall cleanup or introduce done-callback deadlocks.
    async with _SHUTDOWN_ADMISSION_LOCK:
        if _SHUTDOWN_IN_PROGRESS:
            # Cleanup has already snapshotted _ACTIVE_RUNS; cancelling the
            # task here keeps the worker from running to completion after the
            # gateway exits and mutating shared checkout state.
            task.cancel()
            raise RuntimeError("dev-fleet shutdown in progress: run refused")
        _ACTIVE_RUNS[rid] = (task, None)
    task.add_done_callback(lambda _t: _ACTIVE_RUNS.pop(rid, None))
    return rid


# --- pod helpers ---
def _load_cfg() -> PodEnvFiles | None:
    """Where the pod CLI keeps each pod's env file, or ``None`` where pods cannot run.

    The part of the pod config the pin guard reads (``_vendored.pod_env_files``, the
    pod CLI's own ``PodConfig``). ``None`` also when that location cannot be worked
    out, which the guard reads as "cannot verify" and refuses.
    """
    if not _POD_AVAILABLE:
        return None
    try:
        return pod_env_files()
    except Exception:  # noqa: BLE001
        return None


# Minimal allowlisted environment for subprocesses that execute
# worktree-controlled code (pip/npm builds, pod CLI). The gateway's full
# environment carries credentials (Slack/cloud tokens) that build scripts
# must never be able to read.
_POSIX_SAFE_ENV_KEYS = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    # A registry URL, not a credential: it is how an operator points every
    # Dev Fleet npm step (the preflight rehearsal AND the real `npm ci` /
    # `npm run build`) at a public registry or a private mirror when the
    # host's ~/.npmrc default registry is unreachable or its token has
    # expired. npm_preflight's own docstring insists its flags MIRROR the
    # real install step, so this must reach both or they resolve
    # differently. Do NOT add any `NPM_CONFIG_*_AUTHTOKEN`, `NPM_TOKEN`,
    # `_auth`-suffixed key, `NPM_CONFIG_USERCONFIG` (points at a file that
    # may hold a token), or a wildcard `NPM_CONFIG_*` — those are
    # credentials or can carry them, and this allowlist exists so
    # worktree-controlled build scripts cannot read gateway credentials.
    # `_build_env` additionally validates the VALUE of this key before
    # forwarding it — see `_sanitized_npm_registry_env` — since URL syntax
    # itself permits a userinfo-embedded credential, a query, or a fragment
    # that "not a credential" does not rule out.
    "NPM_CONFIG_REGISTRY",
)

# Windows counterparts of the POSIX set above, written in the spelling Microsoft
# documents. Matching is case-folded on Windows (see :func:`_is_safe_env_key`),
# so these do not have to be upper-cased to survive ``os.environ``.
#
# SystemRoot is load-bearing, not cosmetic: Winsock locates its socket catalog
# through it, so a child without it cannot resolve names at all. libcurl's
# threaded resolver reports that as ``getaddrinfo() thread failed to start``,
# which is what a credential-bearing ``git fetch`` fails with here. The rest
# keep git and the node/pip toolchains functional: git reads its global config
# through USERPROFILE, npm and pip need APPDATA/LOCALAPPDATA plus a writable
# TEMP, PATHEXT is required to resolve ``.exe``/``.cmd`` at all, and
# NUMBER_OF_PROCESSORS sizes build parallelism.
#
# This is platform parity, not a wider boundary: USERPROFILE/APPDATA are the
# Windows equivalents of the POSIX HOME already allowlisted above, and every
# name here is a platform path rather than a secret. No credential-bearing
# variable is added, so build steps still cannot read Slack/cloud tokens.
_WINDOWS_SAFE_ENV_KEYS = (
    "SystemRoot",
    "SystemDrive",
    "windir",
    "ComSpec",
    "PATHEXT",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "ProgramData",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramW6432",
    "TEMP",
    "TMP",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
)

_SAFE_ENV_KEYS = _POSIX_SAFE_ENV_KEYS + (_WINDOWS_SAFE_ENV_KEYS if IS_WINDOWS else ())


def _is_safe_env_key(key: str) -> bool:
    """Whether *key* is allowlisted, honoring Windows' case-insensitive env.

    Thin wrapper binding this module's allowlist to the shared matching
    convention — exact on POSIX, case-folded on Windows. The rationale (why a
    literal membership test silently drops ``SystemRoot`` on Windows, so a
    spawned ``git`` cannot initialize Winsock and a fetch dies with
    ``getaddrinfo() thread failed to start``, and why POSIX must stay exact)
    lives on :func:`._vendored.env_key_allowed`.
    """
    return env_key_allowed(key, _SAFE_ENV_KEYS)


def _sanitized_npm_registry_env(value: str) -> "str | None":
    """Validate an operator-set npm registry URL before it reaches a
    worktree-controlled build subprocess.

    The allowlist comment above the ``NPM_CONFIG_REGISTRY`` entry asserts it
    is "a registry URL, not a credential", but URL syntax itself permits
    userinfo (``https://user:token@host/``), a query string, or a fragment —
    any of which can carry a secret through exactly the boundary that
    allowlist exists to hold. A value can also carry embedded whitespace
    (e.g. a control character or a second smuggled value) that survives
    ``urlsplit`` inside the netloc/path rather than being rejected by it.
    Returns *value* unchanged only when it is a bare ``http``/``https``
    origin plus path with none of those, and ``None`` otherwise so the
    caller drops the key outright (fail closed) rather than forward a
    value that is not purely a location.
    """
    if not value or any(ch.isspace() for ch in value):
        return None
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    if not parsed.netloc or "@" in parsed.netloc:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    return value


def _build_env(*, with_credentials: bool = False) -> dict:
    """Allowlisted base environment for build/CLI subprocesses.

    ``_GIT_ENV_NEUTRALIZERS`` pins git transports to https/ssh and
    neutralizes repo-controlled execution config (fsmonitor/hooks/credential
    helper/sshCommand) for the sync ``git pull`` and any git a build step
    runs. Harmless for pip/npm.

    Operator credential helpers are injected ONLY when ``with_credentials`` is
    set — reserved for the network fetch step. Build steps (pip/npm) run
    worktree-controlled code and must never see a configured helper: a
    malicious install script could otherwise mint the operator's token via
    ``git credential fill``.

    ``with_credentials`` ALSO selects the PATH, and that is a security boundary,
    not a convenience:

    * credential-free (default) — the node toolchain dirs are PREPENDED to the
      trusted path. npm's own run-scripts (``tsc``, ``vite``) are
      ``#!/usr/bin/env node``, so ``node`` has to resolve by NAME inside the
      child; resolving only the ``npm`` argv would still fail at the first
      script. Those dirs live under ``$HOME`` because that is where
      ``ensure-node.sh`` installs node.
    * with credentials — the pinned ``_TRUSTED_PATH`` only. The fetch step's
      argv is an already-vetted absolute ``git``, but git looks its OWN helpers
      up (``git-remote-https``, credential helpers) on PATH, so a
      same-user-writable directory there would be a path to intercepting a
      credential-bearing fetch. Never widen this side.

    Scope of that guarantee, precisely: this ternary is what enforces it for the
    callers that spawn DIRECTLY (the ``raw_steps`` list, ``_pod_provision``,
    ``_start_run``). Callers that route through :func:`_run_cmd` are covered by
    a second, independent mechanism — ``_run_cmd`` overwrites PATH with
    ``_TRUSTED_PATH`` unconditionally, BEFORE it injects any credential helper —
    so on that path a node-augmented PATH from :func:`_pod_env` is discarded and
    never coexists with credentials. Both mechanisms must keep holding; do not
    remove one on the assumption that the other covers it.
    """
    out = {k: v for k, v in os.environ.items() if _is_safe_env_key(k)}
    _registry_value = out.get("NPM_CONFIG_REGISTRY")
    if _registry_value is not None and _sanitized_npm_registry_env(_registry_value) is None:
        del out["NPM_CONFIG_REGISTRY"]
    out["PATH"] = _TRUSTED_PATH if with_credentials else _build_path()
    out.update(_GIT_ENV_NEUTRALIZERS)
    if with_credentials and _GIT_TRUSTED_HELPERS:
        out.update(_GIT_TRUSTED_HELPERS)
    return out


def _audit():
    """This app's writer to the gateway's security event log (the backend SDK's ``audit_log``).

    ``record(operation, outcome, *, resources="", error="")`` appends one row attributed
    ``app:dev-fleet``, with the operation prefixed ``dev-fleet.``, and never raises. The
    name is passed rather than read from ``KIROCREW_APP_NAME`` because the hook routes and
    agent tools also write rows, from inside the gateway, where that variable is unset.
    """
    return audit_log(APP_NAME)


__all__ = (
    "_ACTIVE_RUNS",
    "_BUILD_PATH_CACHE",
    "_GIT_ENV_NEUTRALIZERS",
    "_GIT_ERR_MAX",
    "_GIT_TRUSTED_HELPERS",
    "_KEYCHAIN_HELPER_NAMES",
    "_POD_AVAILABLE",
    "_POD_ERROR",
    "_POD_IMPORTED",
    "_POSIX_SAFE_ENV_KEYS",
    "_PREFLIGHT_LABEL",
    "_PREFLIGHT_SOURCE",
    "_RUNS",
    "_RUNS_LOCK",
    "_RUNS_MAX_COMPLETED",
    "_RUN_DEADLINE_S",
    "_SAFE_ENV_KEYS",
    "_SANDBOX_ERR_MAX",
    "_SHUTDOWN_ADMISSION_LOCK",
    "_SHUTDOWN_IN_PROGRESS",
    "_SYNC_LOCK",
    "_SYNC_RUNNER_SOURCE",
    "_SYNC_RUN_LABEL",
    "_TRUSTED_BIN_CACHE",
    "_TRUSTED_BIN_DIRS",
    "_TRUSTED_PATH",
    "_UNRESOLVED_TOOL_PREFIX",
    "_WINDOWS_SAFE_ENV_KEYS",
    "_audit",
    "_bin_override_var",
    "_build_env",
    "_build_path",
    "_find_cli",
    "_invalidate_toolchain_cache",
    "_is_safe_env_key",
    "_kill_tree",
    "_kill_tree_sync",
    "_load_cfg",
    "_parse_step_marker",
    "_redact",
    "_redact_pr",
    "_run_cmd",
    "_run_uninterruptible",
    "_sanitize_helper_value",
    "_sanitized_npm_registry_env",
    "_start_run",
    "_toolchain_bin",
    "_trusted_bin",
    "_unresolved_tool_message",
    "_warm_build_path",
    "logger",
    "prov",
    "remote_url_locator",
)
