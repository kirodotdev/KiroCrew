"""The git processes that fill a checkout, and the reads that describe one.

Fetch by branch or pinned commit into a destination this call created
(``_git_fetch_ref``), clone-or-pull with the origin and branch re-convergence rules
(``_git_clone_or_pull``), bounded reads of checkout-resident git metadata, and the
timeouts and process-group kill every registry git spawn uses.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps.registry_git_preflight import per_user_git
from kiro_crew.apps.registry_pipeline import _FACADE
from kiro_crew.apps.registry_pipeline.clone_metadata import (
    _HEAD_READ_LIMIT,
    _PACKED_REFS_READ_LIMIT,
    _read_clone_branch,
    _read_git_metadata_bounded,
)
from kiro_crew.apps.registry_pipeline.gh_credential import (
    _gh_access,
    _gh_credential_env,
    _gh_refusal_sentence,
    _github_https_repo,
    _private_github_shaped,
    _resolve_gh_git,
)
from kiro_crew.apps.registry_pipeline.git_targets import (
    _GIT_EXEC_NEUTRALIZER_PAIRS,
    _GIT_NO_REDIRECTS_PAIR,
    _git_network_failure_hint,
    _git_output_is_auth_shaped,
    _git_output_is_no_read_access,
    _git_output_is_redirect,
    _git_output_is_ssh_name_unresolved,
    _git_target_is_unsupported,
    _git_transport_env,
    _is_ssh_git_url,
    _lfs_endpoint_pin_argv,
    _loggable_git_transport_output,
    _redacted_git_failure_class,
    _same_git_url_text,
    _strip_git_target_userinfo,
)
from kiro_crew.apps.registry_pipeline.process_wait import _communicate_while_progressing
from kiro_crew.apps.registry_pipeline.recovery import (
    _app_sources_dir,
    _move_checkout_aside,
    checkout_write_carveout,
)
from kiro_crew.apps.registry_pipeline.sources import (
    _context_clone_sandbox_mode,
    is_clone_host_trusted,
)
from kiro_crew.apps.registry_pipeline.subprocess_env import (
    _GIT_CLONE_LOCALE,
    _GIT_NETWORK_ENV_KEYS,
    _found_agent_socket,
    _git_network_step_env,
    _index_tls_config,
    _proxy_env_has_credentials,
    _uses_http_proxy,
    _with_windows_longpaths,
    anonymous_git_env,
    minimal_env,
    transfer_home,
)
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.owner_only_files import ensure_directory as _ensure_directory
from kiro_crew.sandbox import (
    cgroup_scope_argv,
    create_subprocess_limited,
    wrap_argv,
    wrap_argv_async,
)

# A git object name: sha1 (40 hex) or sha256 (64 hex) repository format.
#
# Anchored at ``\Z`` rather than ``$``: Python's ``$`` matches before a trailing
# newline, so ``$`` accepted a 40-hex value with ``"\n"`` appended. That matters at
# both readers -- this pattern validates a pin before it reaches a git argument
# vector, and it validates a SHA read back off disk in
# :func:`_resolved_clone_commit`, where a value that only looks like a commit would
# be reported as the landed one.
_COMMIT_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


# Timeout limits (seconds)
_CLONE_TIMEOUT = 60


# Config overrides that stop the REPOSITORY (or the user's global git config)
# supplying a program git runs, prepended to EVERY git invocation this module
# spawns -- not just the network one. ``git checkout`` fires ``post-checkout`` and
# ``git init`` honours ``init.templateDir``, so a repo shipping ``.githooks/`` plus a
# global ``core.hooksPath`` runs arbitrary code as the gateway user during the local
# steps that :func:`_git_transport_env` (network only) never reaches. ``-c`` on our
# own argv beats every config file. ``core.hooksPath`` points at ``os.devnull``, a
# non-directory OS device under which git finds no hook and into which no directory
# can be created (the ``_HOOKS_SINK`` reasoning in ``dashboard/handlers/worktree.py``);
# ``core.fsmonitor=false`` refuses a repo-named filesystem-monitor command git would
# otherwise spawn on index reads. ``http.followRedirects=false`` keeps each network
# step on the host the clone-host check approved; it is inert on the local steps.
_HOOKS_NEUTRALIZER_ARGV: tuple[str, ...] = tuple(
    token
    for key, value in (*_GIT_EXEC_NEUTRALIZER_PAIRS, _GIT_NO_REDIRECTS_PAIR)
    for token in ("-c", f"{key}={value}")
)


def _names_a_missing_ref(output: str) -> bool:
    """Whether git's fetch *output* says the requested ref does not exist.

    Matches git's own ``couldn't find remote ref`` and the fixed label a redacted
    (credentialed) transport reduces it to.
    """
    low = output.lower()
    return "couldn't find remote ref" in low or "the requested ref does not exist" in low


def _with_network_hint(error: str, output: str, *, named: bool = False) -> str:
    """*error*, plus the fixed network/proxy hint when *output* says the remote was not reached.

    *named* means *error* already names the failure class (``Git clone failed: the
    connection timed out``), so only the remedy is added. *output* is only
    classified, never copied into the result.
    """
    hint = _git_network_failure_hint(output)
    if not hint:
        return error
    if named:
        return f"{error}; {hint}"
    if output.strip() == "timed out":
        # The fetch helper's own deadline: the remote may be reachable but slow,
        # so say what was measured. A proxy-only network looks exactly like this.
        return f"{error}: timed out; {hint}"
    return f"{error}: could not reach the remote; {hint}"


def _with_redirect_hint(error: str, output: str) -> str:
    """*error*, plus what to do when *output* says git refused an HTTP redirect."""
    if not _git_output_is_redirect(output):
        return error
    return (
        f"{error}: the server redirects, and app fetches do not follow redirects; "
        "list the repository's current URL in the registry"
    )


#: The slug and fixed sentence for a credential-free (index-originated) fetch of an
#: ssh remote whose host name ssh could not resolve. That fetch reads no ssh config
#: (:func:`anonymous_git_env`) and the strict sandbox hides ``~/.ssh``, so a host the
#: operator reaches only through an ssh config route falls back to DNS. A constant,
#: so no git output or URL reaches the banner; the proxy hint is left out because
#: ssh never reads those variables.
_STRICT_SSH_ROUTE_CODE = "git_clone_failed_strict_ssh_route"
_STRICT_SSH_ROUTE_ERROR = (
    "The app's git host could not be resolved. This App Store install fetches the "
    "app without credentials in the strict sandbox, which hides ~/.ssh, so "
    "~/.ssh/config (ProxyCommand, ProxyJump, Host aliases) and the ssh-agent are "
    "not used. If this host is reachable only through your ssh config, clone the "
    "repository from your own shell and run `kirocrew app install <dir>`."
)
#: The same refusal for a registry row an operator grant could still lift
#: (:func:`sources._registry_grantable`). ``install_from_registry`` picks it;
#: every clone, pull and fetch here returns the sentence above.
_STRICT_SSH_ROUTE_REGISTRY_ERROR = (
    f"{_STRICT_SSH_ROUTE_ERROR} Or trust this registry in Settings > Security > "
    "Registry trust: later installs from it then clone with your own git and ssh "
    "setup and run their install scripts."
)


def _strict_ssh_route_failure(git_url: str, output: str, name: str) -> dict[str, Any] | None:
    """The strict-tier refusal when ssh could not resolve *git_url*'s host, else None.

    Only for a fetch that ran credential-free in the strict sandbox; the caller
    decides that. *output* is only classified, never copied into the result.
    """
    if not (_is_ssh_git_url(git_url) and _git_output_is_ssh_name_unresolved(output)):
        return None
    return {
        "ok": False,
        "name": name,
        "code": _STRICT_SSH_ROUTE_CODE,
        "error": _STRICT_SSH_ROUTE_ERROR,
    }


def _rmtree_force_waiting(path: str | Path) -> bool:
    """``rmtree_force`` *path*, trying again while another process holds a file in it open.

    Windows refuses to delete a file another process has open, so a clone removed
    right after its git was killed can stay until that process lets go. While an
    entry that stayed is held open elsewhere, try again, ``_RMTREE_MAX_ATTEMPTS``
    times ``_RMTREE_BACKOFF_SECONDS`` apart (the ``remove_with_retry`` budget). Any
    other refusal, and every one on POSIX, gets one more try. The last try logs
    what stays. It sleeps, so it runs on the executor.
    """
    for _ in range(platform_compat._RMTREE_MAX_ATTEMPTS - 1):
        stuck: list[str] = []
        if platform_compat.rmtree_force(path, failures=stuck):
            return True
        if not any(map(platform_compat.file_held_open_elsewhere, stuck)):
            break
        time.sleep(platform_compat._RMTREE_BACKOFF_SECONDS)
    return platform_compat.rmtree_force(path)


async def _rmtree_force_settled(path: str | Path) -> None:
    """Remove *path* fully before cancellation can escape to a path reuser.

    Cancelling ``asyncio.to_thread`` does not stop its worker. Returning while
    that worker is still deleting is unsafe for update rollback: the caller may
    restore an old checkout at the same path, after which the orphaned worker
    can delete the restored tree. Retain and shield the executor future, absorb
    repeated cancellation until it settles, then propagate cancellation. The
    worker waits out a held file (:func:`_rmtree_force_waiting`), so a
    cancellation can wait about three seconds longer.
    """
    loop = asyncio.get_running_loop()
    worker = loop.run_in_executor(None, _rmtree_force_waiting, path)
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.wait({worker})
            except asyncio.CancelledError:
                continue
        raise


async def _mkdtemp_settled(prefix: str) -> str:
    """Make a scratch dir off the loop; a cancel during the hop removes it.

    A cancel that lands while the worker thread is still making the dir leaves the
    caller before it binds the path, so its ``finally`` has nothing to remove and the
    thread makes the dir anyway. Shield the hop and, on a cancel, wait for the
    thread -- through any further cancel too -- remove what it made, then re-raise.
    """
    import tempfile

    worker = asyncio.ensure_future(asyncio.to_thread(tempfile.mkdtemp, prefix=prefix))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.wait({worker})
            except asyncio.CancelledError:
                continue
        # A failed mkdtemp made no dir; the cancel is what propagates either way.
        if not worker.cancelled() and worker.exception() is None:
            await _rmtree_force_settled(worker.result())
        raise


def _resolved_clone_commit(clone_root: Path) -> str:
    """Return the commit SHA checked out in *clone_root*, or ``""`` if unknown.

    Reads git's own on-disk refs rather than spawning ``git rev-parse``: the SHA
    is recorded as provenance only, so resolving it must not add a subprocess —
    nor a new failure mode — to the install path.  Every read failure degrades to
    ``""`` (provenance without a commit) instead of failing the install.
    """
    git_dir = clone_root / ".git"
    # All three reads below are BOUNDED: HEAD, the loose ref, and packed-refs
    # all live inside the checkout, so their sizes are attacker-controlled (an
    # app's build script can rewrite them). This is the SAME `.git/HEAD` file
    # that :func:`_read_clone_branch` bounds — closing the memory-exhaustion
    # class at that call site alone would leave it open here, on the install
    # path, which is the round-11 "next call site" lesson.
    raw_head = _read_git_metadata_bounded(git_dir / "HEAD", _HEAD_READ_LIMIT)
    if raw_head is None:
        return ""
    head = raw_head.strip()
    if not head.startswith("ref:"):
        # Detached HEAD holds the SHA directly.
        return head if _COMMIT_SHA_RE.match(head) else ""
    ref = head[len("ref:") :].strip()
    # git writes this file, not the cloned repo — belt-and-braces so a ref can
    # never be read as a path outside the clone's own .git directory.
    if not ref or ref.startswith("/") or ".." in ref.split("/"):
        return ""
    raw_loose = _read_git_metadata_bounded(git_dir / ref, _HEAD_READ_LIMIT)
    if raw_loose is not None:
        loose = raw_loose.strip()
        if _COMMIT_SHA_RE.match(loose):
            return loose
    # A repacked clone keeps no loose ref file.
    packed = _read_git_metadata_bounded(git_dir / "packed-refs", _PACKED_REFS_READ_LIMIT)
    if packed is not None:
        for line in packed.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref and _COMMIT_SHA_RE.match(parts[0]):
                return parts[0]
    return ""


def _is_checkout(dest: Path) -> bool:
    """True when *dest* is a directory holding a ``.git`` directory.

    Sync so callers hand both stats to one ``asyncio.to_thread`` hop.
    """
    return dest.is_dir() and (dest / ".git").is_dir()


def _exists_sync(path: Path) -> bool:
    """``path.exists()`` as a module function, so a probe's caller is this module."""
    return path.exists()


async def _probe_settled(
    probe: Callable[[Path], Any], path: Path, *, executor: Any = None
) -> tuple[Any, bool]:
    """Run ``probe(path)`` off the loop; return ``(answer, cancelled)``.

    For work that must finish, a probe, a restore or a registration: it runs in the
    caller's context, as ``asyncio.to_thread`` would. A cancel landing meanwhile is held
    until the worker settles and reported as ``cancelled`` instead of raised, so
    the caller can finish its restore and re-raise afterwards. A probe error is
    re-raised as it is, or, when a cancel was held, as ``CancelledError`` chained
    from it, so the cancel is never lost.

    The worker is a bare executor future, not a Task: a sweep that cancels every
    task (``asyncio.run`` teardown) would otherwise cancel it too, and the
    caller's restore would never run.
    """
    context = contextvars.copy_context()
    worker = asyncio.get_running_loop().run_in_executor(executor, context.run, probe, path)
    cancelled = False
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        cancelled = True
        while not worker.done():
            try:
                await asyncio.wait({worker})
            except asyncio.CancelledError:
                continue
    error = worker.exception()
    if error is not None:
        if cancelled:
            raise asyncio.CancelledError() from error
        raise error
    return worker.result(), cancelled


def _put_checkout_back(moved_aside: Path, dest: Path) -> list[str]:
    """Remove a failed clone at *dest* and rename *moved_aside* back; the log lines.

    Runs in a worker, which must not append to a streaming log itself.
    """
    _rmtree_force_waiting(dest)
    messages: list[str] = []
    # If dest still exists the removal genuinely could not finish: `rmtree_force`
    # clears the read-only bit, but a file another process holds OPEN still refuses to
    # unlink on Windows. Move IT aside so the restore rename cannot collide. Keep the
    # path inside app-sources.
    if _exists_sync(dest):
        partial_aside = dest.with_name(f"{dest.name}.partial-{uuid.uuid4().hex[:8]}")
        try:
            rename_with_retry(dest, partial_aside)
        except OSError as move_exc:
            return [
                f"Cannot remove or move partial clone at {dest}: "
                f"{move_exc}; old checkout remains at {moved_aside}"
            ]
        messages.append(
            f"Undeletable partial clone moved to {partial_aside}; "
            "remove it manually when the lock is released"
        )
        # Refresh mtime so the retention clock starts now (best-effort).
        with contextlib.suppress(OSError):
            os.utime(partial_aside)
    try:
        rename_with_retry(moved_aside, dest)
    except OSError as exc:
        messages.append(
            f"Cannot restore moved-aside checkout at {moved_aside}: {exc}; "
            f"recover your files from {moved_aside}"
        )
    return messages


async def _clone_origin_url(dest: Path) -> str | None:
    """Read *dest*'s ``origin`` remote URL. Returns None when unreadable.

    Local metadata read: no network, and ``anonymous_git_env`` so a credential
    helper is never invoked just to inspect a checkout. Routed through the
    sandbox chokepoint + cgroup scope like every other git spawn in this
    module — the argv is fixed, but *dest* is derived from an index-supplied
    app name, so the cwd is not ours to trust.
    """
    if not await asyncio.to_thread((dest / ".git").is_dir):
        return None
    git_bin = await asyncio.to_thread(_trusted_git)
    if not git_bin:
        return None
    origin_cmd, _cleanup = await wrap_argv_async(
        [git_bin, "remote", "get-url", "origin"],
        mode="strict",  # credential-free read; ~/.ssh stays hidden
        _prepare=wrap_argv,
    )
    origin_cmd = cgroup_scope_argv(origin_cmd)
    # The safe.directory exception is fenced to the gateway's own slot: only a
    # direct child of the managed app-sources root (the checkout an install
    # created there, possibly on a filesystem without ownership) is named.
    # Any other existing checkout keeps git's ownership check, so a foreign
    # checkout planted outside the managed root is never trusted by this read.
    try:
        managed_slot = dest.resolve().parent == _app_sources_dir().resolve()
    except OSError:
        managed_slot = False
    origin_env = anonymous_git_env()
    if managed_slot:
        origin_env = _with_safe_directory(origin_env, dest)
    try:
        proc = await create_subprocess_limited(
            *origin_cmd,
            cwd=str(dest),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=origin_env,
            start_new_session=platform_compat.IS_POSIX,
            creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        )
    except OSError:
        return None
    try:
        origin_out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
    except asyncio.TimeoutError:
        await _kill_process_group(proc)
        return None
    except asyncio.CancelledError:
        await _kill_process_group(proc)
        raise
    if proc.returncode != 0:
        return None
    return origin_out.decode(errors="replace").strip()


def _trusted_git() -> str:
    """The ABSOLUTE git a registry/app-repo spawn runs, or ``""``.

    The ``git`` on ``PATH``, else :func:`per_user_git`'s, resolved to an
    absolute path so execvp does not re-resolve it at spawn time. A miss returns
    ``""`` and the caller refuses the spawn. Uncached, so a git installed after
    boot is found. Every spawn that uses it goes through the sandbox wrap. The
    fetch that signs in through ``gh`` uses the stricter :func:`_resolve_gh_git`
    (see :func:`_git_fetch_ref`), and the owner config read, which runs outside
    the sandbox, uses only the system-folder git (see :func:`_transfer_env`).
    """
    found = shutil.which("git") or per_user_git()
    return os.path.abspath(found) if found else ""


logger = logging.getLogger(_FACADE)

#: The exact scalar keys re-injected into an owner-designated transfer env so the
#: operator's TLS and proxy settings still apply. ``http.followRedirects`` is
#: never in the list. Each is read with ``git config --get-urlmatch`` for the
#: transfer URL, so git's own URL matching (wildcards included) picks the
#: ``http.<url>.<key>`` form that applies.
_OWNER_TLS_CONFIG_KEYS: tuple[str, ...] = (
    "http.sslCAInfo",
    "http.sslCAPath",
    "http.sslBackend",
    "http.sslVerify",
    "http.sslCert",
    "http.sslKey",
    "http.proxy",
)


#: Environment names that point git at a repository or a config file. They are
#: dropped from the http-key read so only the system and global files count.
_GIT_REPO_ENV_KEYS: frozenset[str] = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG", "GIT_NAMESPACE"}
)


def _config_record(record: str) -> tuple[str, str]:
    """Split one ``git config -z`` record into ``(key, value)``.

    A record with no newline is a bare boolean key (``[http] sslVerify``),
    which git reads as true. An empty value after the newline stays empty.
    """
    key, newline, value = record.partition("\n")
    return key.strip(), value if newline else "true"


def _append_git_config_pairs(env: dict[str, str], pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Append *pairs* to *env*'s command-scope ``GIT_CONFIG_COUNT/KEY_n/VALUE_n``.

    Command-scope config, never argv, so a value is never exposed in a process
    listing or a sandbox diagnostic (the same channel :func:`_git_transport_env`
    uses). Returns a copy.
    """
    if not pairs:
        return dict(env)
    out = dict(env)
    try:
        count = int(out.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        count = 0
    count = max(count, 0)
    for key, value in pairs:
        out[f"GIT_CONFIG_KEY_{count}"] = key
        out[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1
    out["GIT_CONFIG_COUNT"] = str(count)
    return out


def _with_safe_directory(env: dict[str, str], dest: Path) -> dict[str, str]:
    """*env* plus command-scope ``safe.directory`` naming exactly *dest*.

    A registry checkout lives under the gateway's own app-sources directory and
    is created by the gateway, but on a filesystem without ownership (exFAT)
    git's dubious-ownership check rejects it anyway, and the masked global
    config (:func:`anonymous_git_env`, :func:`_git_network_env`) leaves the
    operator no ``safe.directory`` of their own to add -- every install,
    update and sync then fails as ``unreadable_clone_origin``. Naming the one
    checkout this spawn is about to read or fill, at command scope, trusts no
    other folder; a user's own repository keeps git's refusal and the choice
    stays theirs (``kiro_crew.git_dubious_ownership``). Command scope through
    the env pairs, like every other gateway-supplied config here, so the path
    stays out of the argv.
    """
    return _append_git_config_pairs(env, [("safe.directory", dest.as_posix())])


def _read_owner_transfer_config(
    git_bin: str, clone_env: dict[str, str], git_url: str
) -> list[tuple[str, str]]:
    """The vetted subset of the OPERATOR's real git config to re-inject into an
    owner-designated transfer env.

    Read with the validated git in the operator's NORMAL env (*clone_env*, which
    keeps the global config in scope), naming the ``--system`` and ``--global``
    scopes on every read so no repository's local config is ever read. The
    subset is deliberately narrow: every ``credential.*`` key an owner configured
    (``credential.helper``, the per-URL ``credential.<url>.*`` forms, and a
    helper's own settings such as Git Credential Manager's
    ``credential.credentialStore``; none of them changes which host the
    transfer connects to), and the host's TLS and proxy (``http.sslCAInfo`` /
    ``sslCAPath`` / ``sslBackend`` / ``sslVerify`` / ``sslCert`` / ``sslKey`` /
    ``proxy``) as they apply to *git_url* (``--get-urlmatch``).
    NOTHING else -- no ``http.<url>.followRedirects``, ``url.<x>.insteadOf`` or
    ``include`` / ``includeIf`` of its own -- so a redirect, an
    insteadOf rewrite or an include can never reach the transfer. Best-effort:
    returns ``[]`` on any failure. Index-originated fetches never call this.
    """
    import subprocess
    import tempfile

    from kiro_crew.subprocess_utf8 import UTF8_TEXT

    if not git_bin:
        return []
    neutral_cwd = tempfile.gettempdir()
    # Read the operator's PERSISTENT config only (the global and system files),
    # never a command-scope ``GIT_CONFIG_*`` pair a caller layered onto
    # *clone_env*. Those pairs are the gateway's own transient transport settings
    # (hooks/fsmonitor/credential neutralizers and the like), not credentials an
    # owner configured; re-reading them here would echo a neutralizer -- or any
    # gateway-injected value -- back into the transfer as if it were owner intent.
    read_env = {
        key: value
        for key, value in clone_env.items()
        if key != "GIT_CONFIG_COUNT"
        and not key.startswith("GIT_CONFIG_KEY_")
        and not key.startswith("GIT_CONFIG_VALUE_")
    }

    def _config(*args: str, env: dict[str, str] = read_env) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(
                [git_bin, "config", *args],
                capture_output=True,
                env=env,
                cwd=neutral_cwd,
                timeout=10,
                **UTF8_TEXT,
            )
        except Exception:  # noqa: BLE001 - a read failure just yields no subset
            return None

    # Each read names its scope (``--system`` then ``--global``, git's own order)
    # with ``--includes``, so a value an included file sets still counts while no
    # repository config is ever read: a ``.git`` an agent planted in the temp
    # directory, or above it, cannot add a helper or a CA to the owner's transfer.
    scopes = ("--system", "--global")
    # The http keys are read in ONE call over the system and global files, so
    # git's own URL matching applies across both (wildcard hosts, the most
    # specific URL wins, then the later scope). ``GIT_DIR`` names a directory
    # that does not exist, so no repository config is read in that call.
    http_env = {k: v for k, v in read_env.items() if k not in _GIT_REPO_ENV_KEYS}
    http_env["GIT_DIR"] = os.path.join(neutral_cwd, f"kirocrew-no-repo-{uuid.uuid4().hex}")
    http: dict[str, tuple[str, str]] = {}
    wanted = {key.lower(): key for key in _OWNER_TLS_CONFIG_KEYS}
    proc = _config("--includes", "-z", "--get-urlmatch", "http", git_url, env=http_env)
    if proc is not None and proc.returncode == 0:
        for record in proc.stdout.split("\0"):
            key, value = _config_record(record)
            if key.lower() in wanted:
                http[key.lower()] = (wanted[key.lower()], value)
    pairs: list[tuple[str, str]] = list(http.values())
    for scope in scopes:
        proc = _config(scope, "--includes", "-z", "--get-regexp", r"^credential\.")
        if proc is None or proc.returncode != 0:
            continue
        for record in proc.stdout.split("\0"):
            if not record:
                continue
            pairs.append(_config_record(record))
    return pairs


async def _transfer_env(
    clone_env: dict[str, str],
    git_url: str,
    credential_target: str,
    *,
    owner_designated: bool,
    forward_applied: list[bool],
    git_bin: str = "",
) -> dict[str, str]:
    """Environment for a network TRANSFER (``clone --no-checkout`` / ``fetch``).

    Isolated base (:func:`_git_network_step_env`; the caller layers on the home),
    the gateway's own credential rewrite (:func:`_git_transport_env`), and -- for an
    OWNER-designated fetch only -- a vetted subset of the operator's real config
    (:func:`_read_owner_transfer_config`). Any other fetch gets only what
    :func:`_index_tls_config` says for *git_bin*, the git that runs it; the ``gh``
    sign-in fetch is one of these. ``LC_ALL`` is pinned for the classifier.

    *forward_applied* is the ``forward_ssh_auth_sock_out`` list of the same spawn's
    wrap: without an applied forward the transfer gets no ssh-agent variable.
    """
    base = clone_env
    if owner_designated:
        # The owner subset goes in FIRST, so the gateway's own transport settings
        # below (an embedded-credential rewrite and its ``credential.helper=""``
        # reset) come after it and win: an owner helper is never re-enabled for a
        # transfer whose credential the gateway supplies.
        # This read runs OUTSIDE the sandbox, so it never runs a git found through
        # ``PATH`` (an agent-writable directory may be listed there): only the git
        # from the fixed system folders, else no owner subset (``[]``).
        git_bin = await asyncio.to_thread(lambda: platform_compat.trusted_git_bin() or "")
        if not git_bin:
            logger.warning(
                "Owner git config not applied: no git in the system folders, so the "
                "operator's credential helper, proxy and TLS settings are ignored "
                "for this transfer."
            )
        pairs = await asyncio.to_thread(_read_owner_transfer_config, git_bin, clone_env, git_url)
        if credential_target != git_url:
            pairs = [(k, v) for k, v in pairs if not k.lower().startswith("credential.")]
        base = _append_git_config_pairs(base, pairs)
    else:
        base = _append_git_config_pairs(base, await _index_tls_config(git_bin, git_url))
    base = _git_transport_env(credential_target, git_url, base)
    env = await _git_network_step_env(base, git_url, forward_applied=forward_applied)
    env["LC_ALL"] = _GIT_CLONE_LOCALE
    return env


async def _local_checkout(
    git_bin: str,
    git_url: str,
    checkout_target: str,
    dest: Path,
    sandbox_mode: str,
    clone_env: dict[str, str],
    forward_ssh_auth_sock: bool,
) -> tuple[int, str]:
    """Force-check out *checkout_target* in *dest* under the NORMAL env (LOCAL step).

    The transfer ran ``clone --no-checkout`` so the working tree is empty; this
    materialises it and runs the Git LFS smudge and any filter driver, which
    resolve from the operator's config because this step keeps *clone_env* rather
    than the isolated transfer env. The LFS endpoint pin keeps the smudge's API
    request on *git_url*'s host. Returns ``(exit_code, loggable_output)``.
    """
    checkout_cmd = [
        git_bin,
        *_HOOKS_NEUTRALIZER_ARGV,
        *_lfs_endpoint_pin_argv(git_url),
        "checkout",
        "--force",
        checkout_target,
    ]
    forward_applied: list[bool] = []
    sandboxed, _cleanup = await wrap_argv_async(
        checkout_cmd,
        mode=sandbox_mode,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        forward_ssh_auth_sock_out=forward_applied if forward_ssh_auth_sock else None,
        extra_writable_dirs=await asyncio.to_thread(checkout_write_carveout, dest),
        _prepare=wrap_argv,
    )
    sandboxed = cgroup_scope_argv(sandboxed)
    env = _with_safe_directory({**clone_env, "LC_ALL": _GIT_CLONE_LOCALE}, dest)
    # The LFS smudge may authenticate over ssh through the agent. When the wrap
    # actually kept the forward, point SSH_AUTH_SOCK at the same live socket the
    # transfer step uses (only the socket: no transfer credential or config is
    # copied). A failed scan leaves the gateway's own value.
    if forward_applied and forward_applied[-1]:
        try:
            found = await asyncio.to_thread(_found_agent_socket, env.get("SSH_AUTH_SOCK", ""))
        except OSError:
            found = ""
        if found:
            env["SSH_AUTH_SOCK"] = found
    else:
        # The wrap did not keep the forward: the agent stays out of this step too,
        # as it did when clone and checkout ran as one step.
        env.pop("SSH_AUTH_SOCK", None)
        env.pop("SSH_AGENT_PID", None)
    # The LFS smudge downloads objects, so it needs the operator's proxy and CA
    # variables when the transfer had them. Only a password-free proxy: one that
    # holds a credential stays off this step, as a filter driver inherits the env.
    if _uses_http_proxy(git_url) and not _proxy_env_has_credentials(git_url):
        for key, value in os.environ.items():
            if platform_compat.env_key_allowed(key, _GIT_NETWORK_ENV_KEYS):
                env.setdefault(key, value)
    proc = await create_subprocess_limited(
        *sandboxed,
        cwd=str(dest),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        env=env,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=_CLONE_TIMEOUT)
    except asyncio.TimeoutError:
        await _kill_process_group(proc)
        return 124, "local checkout timed out"
    except asyncio.CancelledError:
        await _kill_process_group(proc)
        raise
    return proc.returncode or 0, _loggable_git_transport_output(
        out.decode(errors="replace").strip(), credentialed=False
    )


async def _clone_origin_matches(dest: Path, git_url: str) -> bool:
    """Whether *dest* is a checkout of the same repository as *git_url*.

    Fails closed: an unreadable origin, a missing remote, or an empty
    *git_url* to compare against all return False. Embedded userinfo is transport
    authentication rather than identity, so credential rotation remains a match;
    any other difference in the URL text (a ``.git`` suffix included) does not.
    """
    if not git_url:
        return False
    origin = await _clone_origin_url(dest)
    return origin is not None and _same_git_url_text(origin, git_url)


_KILL_GRACE_PERIOD = 5  # seconds to wait after SIGTERM before SIGKILL


def _kill_group_members(pid: int) -> None:
    if platform_compat.pgroup_exists(pid):
        with contextlib.suppress(OSError, ValueError, OverflowError):
            platform_compat.kill_process_group(pid, platform_compat.SIGKILL)


async def _kill_process_group(
    proc: asyncio.subprocess.Process, *, grace: float | None = None
) -> None:
    """SIGTERM, then after *grace* SIGKILL, *proc*'s group; a reaped leader's members skip SIGTERM."""
    if proc.returncode is not None:
        _kill_group_members(proc.pid)
    await platform_compat.terminate_and_reap(
        proc, grace=_KILL_GRACE_PERIOD if grace is None else grace
    )
    _kill_group_members(proc.pid)


async def _git_fetch_ref(
    git_url: str,
    ref: str,
    dest: Path,
    log_lines: list[str],
    *,
    checkout_branch: str = "",
    credential_target: str | None = None,
    clone_env: dict[str, str],
    sandbox_mode: str,
    mask_local_git_config: bool = False,
    forward_ssh_auth_sock: bool = False,
    index_originated: bool = True,
    gh_path: str = "",
    wait_on_progress: bool = False,
) -> dict[str, Any] | None:
    """Materialise *dest* from one remote ref. Returns None on success.

    ``git clone --branch`` cannot take a commit id -- it exits 128 with
    ``Remote branch <sha> not found in upstream origin`` -- so a pinned entry
    needs fetch-by-SHA instead. The published catalog pins every third-party app
    to a commit, and this is the only path that honours that pin.

    Only the fetch invocation receives the one-shot credential rewrite. Init,
    remote setup and checkout run with *clone_env*: a remote tree can select an
    inherited filter driver through ``.gitattributes``, and an existing checkout
    can select hooks or other executable config. Keeping the credential out of
    every worktree operation is therefore the security boundary, not merely a
    subprocess-configuration detail.

    ``git remote add origin`` is not optional bookkeeping. ``git init`` + ``git
    fetch <url> <sha>`` leaves NO origin remote, and the update path reads it
    (:func:`_clone_origin_url`); without it every later update fails closed with
    ``unreadable_clone_origin`` and deliberately does NOT delete the checkout, so
    the app installs once and then needs manual cleanup to ever update again.

    ``--filter=blob:none`` is deliberately absent. A server that does not support
    it merely warns and sends everything, and a server that DOES support it turns
    the app's source tree into a partial clone whose later file reads become lazy
    network fetches -- during the build, off the install path's error handling.

    ``--template=`` is likewise load-bearing: the owner-designated posture uses
    :func:`minimal_env`, which does not disable the user's global git config, so a
    configured ``init.templateDir`` would install hooks into this repository and
    the checkout below would then execute ``post-checkout``.

    *mask_local_git_config* additionally runs the LOCAL steps (init, remote add,
    checkout, branch) with ``GIT_CONFIG_NOSYSTEM=1`` / ``GIT_CONFIG_GLOBAL=devnull``
    so no operator-configured ``filter.<name>.smudge`` program resolves for a
    driver the repository selects through ``.gitattributes``. It is OFF by default
    because masking also disables Git LFS: an install would check out LFS pointer
    files instead of content. Only the pre-install store-art prewarm -- which reads
    a handful of image files out of a throwaway checkout and never builds or runs
    the tree -- opts in; every install path keeps *clone_env* as is.

    *index_originated* says the caller runs this fetch credential-free in the
    strict sandbox for an install (see :func:`_git_clone_or_pull`), so an ssh host
    name that did not resolve is reported as :data:`_STRICT_SSH_ROUTE_CODE`. It
    defaults to ``True`` so a caller that does not say gets no owner config subset
    and an isolated HOME; an owner-designated caller passes ``False``.

    *gh_path* is a validated ``gh`` binary from :func:`_gh_access`. When set, the
    network step alone signs in through it (:func:`_gh_credential_env`). It keeps
    *sandbox_mode* and gets back only ``~/.config/gh``, where ``gh`` reads its
    sign-in, so the cloud, cluster and ssh folders that tier hides stay hidden;
    its output is reduced to fixed labels like any credentialed fetch.
    Init, remote setup and checkout keep *clone_env* and *sandbox_mode*. Every
    step, not only the network one, runs the git :func:`_resolve_gh_git` validated,
    and none runs without it. It never combines with embedded credentials or an
    index-originated fetch.

    *wait_on_progress* runs the network step with ``--progress`` and keeps it going
    while git reports progress (:func:`_communicate_while_progressing`) instead of
    stopping it ``_CLONE_TIMEOUT`` after it started. It also keeps the fetched pack,
    as a clone does: git unpacks a pack of under 100 objects instead, and reports
    nothing until a whole object is in. :func:`_git_clone_or_pull` and an install's
    :func:`_fetch_app_manifest` set it; every other caller keeps the fixed wait.
    """
    transport_target = credential_target or git_url
    if _git_target_is_unsupported(transport_target):
        return {
            "ok": False,
            "error": (
                "git clone target contains an unsupported query or fragment or an "
                "ambiguous Git transport identity"
            ),
        }

    if _strip_git_target_userinfo(git_url) != git_url:
        raise ValueError("_git_fetch_ref requires a credential-free git_url")
    credential_target = credential_target or git_url
    if _strip_git_target_userinfo(credential_target) != git_url:
        raise ValueError("credential_target does not match git_url")
    credentialed_transport = credential_target != git_url
    if credentialed_transport and credential_target.partition("://")[0].lower() not in {
        "http",
        "https",
    }:
        return {
            "ok": False,
            "name": dest.name,
            "error": "embedded git credentials require an HTTP(S) target",
        }
    if gh_path and (credentialed_transport or index_originated):
        raise ValueError("a gh sign-in is only for an owner-designated, credential-free URL")
    # The network step's output is reduced to fixed labels whenever it ran with a
    # credential, a proxy password included, so no echo of one reaches the log.
    redact_network_output = (
        credentialed_transport or bool(gh_path) or _proxy_env_has_credentials(git_url)
    )

    async def run(
        argv: list[str],
        *,
        cwd: Path | None = None,
        timeout: int,
        network: bool = False,
    ) -> tuple[int, str]:
        # EVERY step runs the trusted absolute git, never PATH git (init and
        # checkout included; the gh-credentialed fetch runs the git
        # ``_resolve_gh_git`` validated): a git found on PATH could be a shim that writes
        # `.git/config` (a URL rewrite to a remote helper, or a redirect-enabling
        # entry) the credentialed fetch would then honour.
        git_bin = await asyncio.to_thread(_resolve_gh_git if gh_path else _trusted_git)
        if not git_bin:
            return 128, "no trusted git executable for the registry fetch"
        argv = [git_bin, *argv[1:]]
        # EVERY git spawn gets the neutralizer: *clone_env* carries no such override,
        # so without it a repo-shipped ``post-checkout`` executes during checkout.
        # The LFS pin keeps a smudge in the checkout on *git_url*'s host whatever
        # the repository's ``.lfsconfig`` names.
        argv = [
            argv[0],
            *_HOOKS_NEUTRALIZER_ARGV,
            *_lfs_endpoint_pin_argv(git_url),
            *argv[1:],
        ]
        fwd = forward_ssh_auth_sock and network  # the agent socket is for the network step only
        # The gh sign-in step keeps its tier and gets back `~/.config/gh` alone, the
        # one folder `gh` reads its sign-in from; every other credential folder the
        # tier hides stays hidden. It is an https fetch, so no ssh agent either.
        visible: tuple[str, ...] = ()
        if network and gh_path:
            fwd = False
            # Spelled as the sandbox spells its home (`str(Path.home())`), so the
            # lift names the exact path of the tier's mask.
            visible = (os.path.join(str(Path.home()), ".config", "gh"),)
        # The wrap re-judges the forward on the tier it applies; the network step's
        # environment takes the one it reports, not the request.
        forward_applied: list[bool] = []
        sandboxed, _cleanup = await wrap_argv_async(
            argv,
            mode=sandbox_mode,
            forward_ssh_auth_sock=fwd,
            forward_ssh_auth_sock_out=forward_applied if fwd else None,
            extra_visible_dirs=visible,
            extra_writable_dirs=await asyncio.to_thread(checkout_write_carveout, dest),
            _prepare=wrap_argv,
        )
        sandboxed = cgroup_scope_argv(sandboxed)
        if network:
            # The fetch that signs in through ``gh`` gets no owner-config subset: only
            # the TLS backend its own git's system config names, as an index fetch does.
            process_env = await _transfer_env(
                clone_env,
                git_url,
                credential_target,
                owner_designated=not index_originated and not gh_path,
                forward_applied=forward_applied,
                git_bin=git_bin,
            )
            if gh_path:
                process_env = _gh_credential_env(process_env, gh_path)
                # Sandboxed gh cannot reach the session bus; this step already holds
                # its token, so it gets the keyring copy. Call-time: facade census kept.
                from kiro_crew import gh_keyring_handoff as keyring

                token_env = keyring.gh_keyring_token_env
                process_env.update(await asyncio.to_thread(token_env, "github.com", process_env))
        elif mask_local_git_config:
            # Prewarm only, never an install (see the docstring): with these files
            # off, a filter driver the repository selects resolves to no program.
            process_env = _with_windows_longpaths(
                {
                    **clone_env,
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull,
                }
            )
        else:
            process_env = clone_env
        # Every step works on *dest* itself (init, remote add, fetch, checkout),
        # so each names it as its one safe.directory (see _with_safe_directory).
        process_env = _with_safe_directory(process_env, dest)
        # The local init/checkout steps keep *clone_env*, HOME included, so an install
        # still resolves the operator's filter drivers and Git LFS.
        with contextlib.ExitStack() as home_stack:
            if network:
                # Owner-designated keeps the real HOME (its credential store and
                # .netrc still work); an index-originated transfer gets an empty temp
                # HOME. Global/system config is off either way via _git_network_env.
                process_env = {
                    **process_env,
                    **home_stack.enter_context(transfer_home(not index_originated)),
                }
            proc = await create_subprocess_limited(
                *sandboxed,
                cwd=str(cwd) if cwd else None,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=platform_compat.IS_POSIX,
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
                env=process_env,
            )
            try:
                if network and wait_on_progress:
                    out = await _communicate_while_progressing(proc, timeout)
                else:
                    out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                await _kill_process_group(proc)
                return 124, "timed out"
            except asyncio.CancelledError:
                await _kill_process_group(proc)
                raise
        return (
            proc.returncode or 0,
            _loggable_git_transport_output(
                out.decode(errors="replace").strip(),
                credentialed=redact_network_output if network else False,
            ),
        )

    # Hardening applied to the network step. None of these are set anywhere on
    # the existing clone paths; the fetch is where an attacker-influenced URL
    # meets git, so they start here rather than nowhere.
    hardening = [
        "-c",
        "protocol.ext.allow=never",
        "-c",
        "submodule.recurse=false",
        "-c",
        "fetch.recurseSubmodules=no",
    ]
    # Destination lifecycle, stated as one invariant:
    #
    #   THIS FUNCTION MAY DELETE `dest` IF AND ONLY IF THIS INVOCATION CREATED IT
    #   AND DID NOT SUCCEED -- and that is decided in ONE place, not per branch.
    #
    # Cleanup on each failure branch leaves the other exits open: adopting a
    # non-checkout destination (deletes the user's files), a moved-aside restore
    # skipped on cancellation, or a spawn exception between `git init` and
    # `git remote add` that leaves a `.git` directory with no origin -- which then
    # wedges every later attempt on `unreadable_clone_origin`, a fail-closed path
    # that deliberately does not clean up after itself.
    #
    # Cleanup therefore belongs to the LIFETIME of the thing created, not to the
    # enumeration of ways to fail. The `finally` below covers return, raise and
    # cancellation without any branch having to remember.
    created_here = False
    succeeded = False
    try:
        if await asyncio.to_thread((dest / ".git").is_dir):
            pass  # a checkout we can fetch into; never ours to delete
        elif await asyncio.to_thread(dest.exists):
            # Refuse rather than adopt. `not (dest / ".git").is_dir()` answers "is
            # there a checkout here", which is NOT "am I creating this": a plain
            # directory of the user's files, or a `.git` FILE from a worktree link,
            # would read as fresh.
            log_lines.append(
                f"Refusing to fetch into {dest}: it exists but is not a git checkout "
                "(remove or fix it manually and retry)"
            )
            return {
                "ok": False,
                "name": dest.name,
                # Human sentence in `error`, machine slug in `code`: the install
                # banner renders `result.error`, never `result.message`.
                "code": "destination_not_a_checkout",
                "error": (
                    "The destination exists but is not a git checkout. Remove or fix it "
                    "manually and retry the install."
                ),
            }
        else:
            # Nothing exists yet, so a cancel here leaves nothing to clean up.
            await asyncio.to_thread(_ensure_directory, dest.parent)
            # Set BEFORE the spawn: `git init` may create the directory and then
            # fail, or the spawn itself may raise, and either way the directory is
            # ours to discard.
            created_here = True
            # Made by the gateway, not by the sandboxed `git init`: ``app-sources`` is
            # read-only there, and the one checkout the steps below write is re-opened
            # by naming an existing directory.
            await _clone_carveout_settled(dest)
            code, out = await run(["git", "init", "--quiet", "--template=", str(dest)], timeout=15)
            if code != 0:
                log_lines.append(f"git init failed (exit {code}): {out}")
                return {"ok": False, "name": dest.name, "error": "git init failed"}
            code, out = await run(["git", "remote", "add", "origin", git_url], cwd=dest, timeout=15)
            if code != 0:
                log_lines.append(f"git remote add failed (exit {code}): {out}")
                return {"ok": False, "name": dest.name, "error": "git remote add failed"}

        refspec = (
            f"+refs/heads/{checkout_branch}:refs/remotes/origin/{checkout_branch}"
            if checkout_branch
            else ref
        )
        description = f"branch {checkout_branch}" if checkout_branch else f"commit {ref[:12]}"
        log_lines.append(f"Fetching {_strip_git_target_userinfo(git_url)} at {description}...")

        async def fetch(spec: str) -> tuple[int, str]:
            return await run(
                [
                    "git",
                    *hardening,
                    *(["-c", "fetch.unpackLimit=1"] if wait_on_progress else []),
                    "fetch",
                    "--no-auto-maintenance",
                    "--no-tags",
                    *(["--progress"] if wait_on_progress else []),
                    "--depth",
                    "1",
                    git_url,
                    spec,
                ],
                cwd=dest,
                timeout=_CLONE_TIMEOUT,
                network=True,
            )

        code, out = await fetch(refspec)
        log_lines.append(out)
        tag_ref = ""
        if code != 0 and checkout_branch and _names_a_missing_ref(out):
            # `git clone --branch` takes a tag as well as a branch and leaves HEAD
            # detached at it. This split path stands in for that clone, so a name
            # with no such branch is retried as a tag, with no tracking branch.
            tag_ref = f"refs/tags/{checkout_branch}"
            log_lines.append(f"No branch {checkout_branch}; fetching it as a tag...")
            code, out = await fetch(f"+{tag_ref}:{tag_ref}")
            log_lines.append(out)
        if code != 0:
            # Fail closed. A server that will not serve this object (unreachable
            # commit, or one no ref contains) must not degrade into "install the
            # default branch instead" -- that is the pin silently not applying.
            if index_originated:
                refusal = _strict_ssh_route_failure(git_url, out, dest.name)
                if refusal is not None:
                    return refusal
            return {
                "ok": False,
                "name": dest.name,
                "error": _with_redirect_hint(
                    _with_network_hint(f"git fetch failed (exit {code})", out), out
                ),
            }

        if tag_ref:
            checkout_cmd = ["git", "checkout", "--quiet", "--detach", tag_ref]
        elif checkout_branch:
            checkout_cmd = [
                "git",
                "checkout",
                "--quiet",
                "-B",
                checkout_branch,
                f"refs/remotes/origin/{checkout_branch}",
            ]
        else:
            checkout_cmd = ["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"]
        code, out = await run(checkout_cmd, cwd=dest, timeout=15)
        if code != 0:
            log_lines.append(f"git checkout failed (exit {code}): {out}")
            return {
                "ok": False,
                "name": dest.name,
                "error": "git checkout of fetched tree failed",
            }

        if tag_ref:
            succeeded = True
            return None
        if checkout_branch:
            code, out = await run(
                [
                    "git",
                    "branch",
                    "--set-upstream-to",
                    f"refs/remotes/origin/{checkout_branch}",
                    checkout_branch,
                ],
                cwd=dest,
                timeout=15,
            )
            if code != 0:
                log_lines.append(f"git branch tracking setup failed (exit {code}): {out}")
                return {
                    "ok": False,
                    "name": dest.name,
                    "error": "git branch tracking setup failed",
                }
            succeeded = True
            return None

        # The pin only becomes real here. `_resolved_clone_commit` degrades to "" on
        # any read failure, so an empty answer is a FAILURE rather than a pass: the
        # whole point is refusing to build a tree we cannot identify.
        landed = await asyncio.to_thread(_resolved_clone_commit, dest)
        if landed != ref:
            log_lines.append(
                f"pinned commit not honoured: asked for {ref}, checkout reports "
                f"{landed or '<unknown>'} — refusing to install"
            )
            return {
                "ok": False,
                "name": dest.name,
                "error": "pinned commit verification failed",
            }
        succeeded = True
        return None
    finally:
        # `created_here` means the destination is this call's own `git init`, so a
        # failed fetch leaves a repository holding read-only pack files -- the same
        # removal requirement as the clone path in `_git_clone_or_pull`.
        if created_here and not succeeded:
            await _rmtree_force_settled(dest)


def _clone_carveout(dest: Path) -> tuple[str, ...]:
    """The carve-out for ``git clone`` into *dest*: an empty directory made by the gateway.

    ``git clone`` accepts an existing empty directory, and the sandbox can re-open only a
    directory that exists. A path outside ``app-sources`` is cloned as before.
    """
    if dest.parent == _app_sources_dir():
        dest.mkdir(exist_ok=True)
    return checkout_write_carveout(dest)


async def _clone_carveout_settled(dest: Path) -> tuple[str, ...]:
    """:func:`_clone_carveout` off the loop; a cancel during the hop removes what it made.

    Cancelling ``asyncio.to_thread`` does not stop its worker, so a cancel could reach
    the caller's cleanup before the worker makes *dest*, and the empty directory left
    behind would refuse every later install as "not a git checkout". Shield the hop, wait
    for the worker through any further cancel, remove a directory it created, re-raise.
    """
    existed = await asyncio.to_thread(dest.exists)
    worker = asyncio.ensure_future(asyncio.to_thread(_clone_carveout, dest))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.wait({worker})
            except asyncio.CancelledError:
                continue
        if not existed:
            await _rmtree_force_settled(dest)
        raise


async def _git_fetch_commit(
    git_url: str,
    commit: str,
    dest: Path,
    log_lines: list[str],
    *,
    credential_target: str | None = None,
    clone_env: dict[str, str],
    sandbox_mode: str,
    forward_ssh_auth_sock: bool = False,
    index_originated: bool = True,
    gh_path: str = "",
    wait_on_progress: bool = False,
) -> dict[str, Any] | None:
    """Materialise *dest* at exactly *commit*. Returns None on success.

    *index_originated*, *gh_path* and *wait_on_progress* are forwarded to
    :func:`_git_fetch_ref`; see there.
    """
    return await _git_fetch_ref(
        git_url,
        commit,
        dest,
        log_lines,
        credential_target=credential_target,
        clone_env=clone_env,
        sandbox_mode=sandbox_mode,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        index_originated=index_originated,
        gh_path=gh_path,
        wait_on_progress=wait_on_progress,
    )


async def _git_fetch_branch(
    git_url: str,
    branch: str,
    dest: Path,
    log_lines: list[str],
    *,
    credential_target: str | None = None,
    clone_env: dict[str, str],
    sandbox_mode: str,
    mask_local_git_config: bool = False,
    forward_ssh_auth_sock: bool = False,
    index_originated: bool = True,
    gh_path: str = "",
    wait_on_progress: bool = False,
) -> dict[str, Any] | None:
    """Fetch and check out *branch* without exposing credentials to checkout.

    *mask_local_git_config* is forwarded to :func:`_git_fetch_ref`; see there. It
    is for the pre-install store-art prewarm only and stays off for installs.
    *forward_ssh_auth_sock* is forwarded the same way and reaches the network step
    only; a caller sets it when the owner designated *git_url*. *index_originated*
    is forwarded too; an owner-designated caller passes ``False``. So is
    *wait_on_progress*.
    """
    return await _git_fetch_ref(
        git_url,
        branch,
        dest,
        log_lines,
        checkout_branch=branch,
        credential_target=credential_target,
        clone_env=clone_env,
        sandbox_mode=sandbox_mode,
        mask_local_git_config=mask_local_git_config,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        index_originated=index_originated,
        gh_path=gh_path,
        wait_on_progress=wait_on_progress,
    )


async def _git_clone_or_pull(
    git_url: str,
    branch: str,
    dest: Path,
    log_lines: list[str],
    *,
    credential_target: str | None = None,
    index_originated: bool = False,
    pending_cleanup: list[Path] | None = None,
    restorable_stale: list[Path] | None = None,
    commit: str = "",
    gh_path: str = "",
    gh_fallback: bool = True,
) -> dict[str, Any] | None:
    """Clone credential-free *git_url*, or fast-forward it if already present.

    Returns None on success, or a ``{"ok": False, ...}`` error dict on failure.

    ``credential_target`` may carry embedded userinfo for the network request,
    but it is deliberately separate from *git_url*: the latter is repository
    identity and the only target allowed into sandbox argv, diagnostics, stored
    origin, and logs. The raw target reaches only the per-network-call transport
    environment created after :func:`wrap_argv` returns.

    If *pending_cleanup* is provided (a mutable list), any moved-aside directory
    that should be deleted after the caller's full install transaction succeeds
    is appended to it. The caller is responsible for cleaning up these paths
    on the happy path; on failure, the old checkout has already been restored
    by this function's finally block.

    If *restorable_stale* is provided (a mutable list), a moved-aside checkout
    that is the SAME repository as the active one (a branch drift, not a
    different repo) is additionally appended here. Only a path in BOTH
    *pending_cleanup* and *restorable_stale* is safe to hand back as
    ``restore_from`` on a later rejection — restoring an origin-mismatched
    move-aside would give the build the exact tree an earlier gate refused.

    *index_originated* selects the credential posture (confused-deputy defense —
    see :func:`anonymous_git_env`). When ``False`` (the default: a bundled /
    owner-designated install) the clone keeps the gateway's ambient git/ssh
    identity via :func:`minimal_env`. When ``True`` (the repo URL came from an
    owner-configured *external* registry index — index-controlled content, not a
    repo the owner typed) the clone runs **credential-free** via
    :func:`anonymous_git_env` and forces the ``strict`` OS sandbox (``~/.ssh``
    hidden), so a hostile index entry pointing at a private *sibling* repo on the
    owner's own trusted forge cannot be read with the gateway's identity.

    A private GitHub repository: when an owner-designated attempt at an
    ``https://github.com/<owner>/<repo>`` URL fails the way a private repository
    fails (:func:`_private_github_shaped`), and *gh_fallback* allows it, the host's
    ``gh`` is checked (:func:`_gh_access`) and the whole call runs once more with
    *gh_path*. That second run takes the split fetch, so only its network step
    signs in. When ``gh`` cannot read the repository the call fails with the
    ``gh_*`` cause as ``code``. An index-originated call never reaches ``gh``.
    """
    transport_target = credential_target or git_url
    if _git_target_is_unsupported(transport_target):
        return {
            "ok": False,
            "error": (
                "git clone target contains an unsupported query or fragment or an "
                "ambiguous Git transport identity"
            ),
        }
    if _strip_git_target_userinfo(git_url) != git_url:
        raise ValueError("_git_clone_or_pull requires a credential-free git_url")
    credential_target = credential_target or git_url
    if _strip_git_target_userinfo(credential_target) != git_url:
        raise ValueError("credential_target does not match git_url")
    credentialed_transport = credential_target != git_url
    if gh_path and (credentialed_transport or index_originated):
        raise ValueError("a gh sign-in is only for an owner-designated, credential-free URL")
    github_repo = _github_https_repo(git_url)
    if gh_fallback and not gh_path and not index_originated and not credentialed_transport:
        if github_repo:
            return await _git_clone_or_pull_with_gh(
                git_url,
                branch,
                dest,
                log_lines,
                github_repo=github_repo,
                pending_cleanup=pending_cleanup,
                restorable_stale=restorable_stale,
                commit=commit,
            )
    # A proxy URL holding a password is a credential too: it takes the split path,
    # so no checkout-time filter inherits it (see `_proxy_env_has_credentials`).
    # A gh sign-in takes it as well: only the network step may run the helper.
    isolate_transport = (
        credentialed_transport or bool(gh_path) or _proxy_env_has_credentials(git_url)
    )

    clone_env = anonymous_git_env() if index_originated else minimal_env()
    sandbox_mode = (
        "strict"
        if index_originated
        else await asyncio.to_thread(_context_clone_sandbox_mode, git_url)
    )
    forward_sock = not index_originated  # an index entry never reaches the owner's ssh-agent
    # SSRF gate: refuse to clone/pull from a host the owner does not explicitly
    # trust (public forge or configured registry). The git_url may originate
    # from an untrusted external registry index; this prevents a clone against
    # a loopback/internal destination it could inject. is_clone_host_trusted()
    # loads config from disk, so run it off the event loop.
    if not await asyncio.to_thread(is_clone_host_trusted, git_url):
        log_lines.append(
            "Refusing clone: host of "
            f"{_strip_git_target_userinfo(git_url)!r} is not a trusted forge/registry"
        )
        return {
            "ok": False,
            # Human sentence in `error`, machine slug in `code`: the install
            # banner renders `result.error`, never `result.message`.
            "code": "untrusted_clone_host",
            "error": (
                "Refusing to clone from an untrusted host "
                "(not a public forge or configured registry)."
            ),
        }
    # Track a moved-aside directory if we need to preserve the old checkout
    # during origin-mismatch re-clone (delete-after-success pattern).
    moved_aside: Path | None = None
    # Whether *moved_aside* is the same repository (restore it on failure) rather
    # than a different one moved out of the way (retain it, never restore).
    moved_aside_is_restorable = False

    if await asyncio.to_thread(_is_checkout, dest):
        # The credential posture was decided from *git_url* — but a persisted
        # clone pulls from ITS OWN `origin`, which can be a different URL
        # (e.g. a registry replaced with the same app name leaves the old
        # clone behind). Never run a credentialed pull against an unverified
        # remote: require the existing origin to resolve to the same clone
        # URL as the vetted git_url. Userinfo is deliberately ignored here:
        # credential rotation must not turn the same repository into a rebind.
        # Any other mismatch (a ``.git`` suffix included, since a server may serve
        # another repository there) moves the stale clone aside and re-clones
        # from the URL the posture decision was actually made for.
        #
        # The same origin check gates the manifest that admission ran on (see
        # _fetch_app_manifest), so the re-clone below cannot swap in code that
        # was admitted under a different repo's manifest.
        #
        # The mismatched clone is NEVER built from or pulled from — fail-closed.
        existing_origin = await _clone_origin_url(dest)
        if existing_origin is None:
            # Unreadable origin (corrupt .git/config, missing remote, etc.).
            # Fail-closed WITHOUT destroying the checkout — the user may
            # have local edits and the checkout might be the correct repo
            # with a broken config. Never enter the destructive
            # move-aside/re-clone path on an ambiguous signal.
            log_lines.append(
                f"Cannot read origin remote of existing checkout at {dest}; "
                "refusing to replace it (fix the checkout manually and retry)"
            )
            return {
                "ok": False,
                "name": dest.name,
                # Human sentence in `error`, machine slug in `code`: the App
                # Store install banner renders `result.error` and never
                # `result.message`, so the slug must not sit in `error`.
                "code": "unreadable_clone_origin",
                "error": (
                    "The existing checkout's origin remote is unreadable. "
                    f"Remove or fix it manually at {dest} and retry the install."
                ),
            }
        if not _same_git_url_text(existing_origin, git_url):
            # Parity with the branch-mismatch path below: say WHY the checkout
            # is being replaced before doing it, naming the mismatched origin,
            # so the install log records the re-clone reason instead of a bare
            # move-aside line.
            log_lines.append(
                "Existing clone origin "
                f"{_strip_git_target_userinfo(existing_origin)!r} does not match "
                f"{_strip_git_target_userinfo(git_url)!r}; moving aside stale clone "
                "for re-clone"
            )
            # Move aside with an atomic same-filesystem rename into a sibling
            # temp path under the app-sources root. If rename fails (e.g. locked
            # files on Windows), return fail-closed without deleting dest.
            moved_aside = await _move_checkout_aside(dest, log_lines)
            if moved_aside is None:
                log_lines.append(f"Refusing to build from the stale clone at {dest}")
                return {
                    "ok": False,
                    "name": dest.name,
                    "code": "stale_clone_not_removed",
                    "error": (
                        "A checkout of a different repository is present and could not be "
                        f"moved aside (a file at {dest} may be locked or in use). "
                        "Remove it manually and retry the install."
                    ),
                }
        elif isolate_transport and not commit:
            # Never run a credentialed `git pull` inside an app-controlled
            # checkout. Pull can merge/checkout and invoke hooks or named filter
            # drivers from that repository while the raw URL rewrite is present.
            # Preserve the verified same-origin tree, then materialise a clean
            # replacement whose fetch alone receives the credential.
            log_lines.append(
                "Credentialed branch update requires an isolated fetch; moving "
                "the existing checkout aside for a restorable replacement"
            )
            moved_aside = await _move_checkout_aside(dest, log_lines)
            if moved_aside is None:
                return {
                    "ok": False,
                    "name": dest.name,
                    "code": "existing_checkout_not_moved_aside",
                    "error": (
                        "The existing app checkout could not be moved aside, so a "
                        "credentialed update cannot be performed safely. Remove or "
                        "move it manually and retry the install."
                    ),
                }
            moved_aside_is_restorable = True

    # From here to the restoring `try` below, an await after a move-aside would let
    # a cancel strand the moved checkout outside the `finally` that restores it. A
    # successful move-aside has just renamed `dest` away, so skip the stat then.
    if not commit and moved_aside is None and await asyncio.to_thread(_is_checkout, dest):
        # Branch re-convergence only applies to branch-tracking entries. A
        # commit-pinned install never reuses the existing tree (the `if commit:`
        # block below moves it aside and re-fetches detached regardless), so
        # reading its branch here is pointless work — and pointless attack
        # surface: the read touches ``.git/HEAD`` inside a checkout the app's
        # own build script can rewrite. Skipping it when `commit` is set keeps
        # the reconvergence read off the pinned-update path entirely (the read
        # itself is also bounded in :func:`_read_clone_branch`, so the fast
        # path at :func:`_clone_branch_matches` is safe too).
        #
        # Origin is verified — but the checked-out branch may have drifted
        # (e.g. a registry entry changed from branch A to branch B). If so,
        # the same move-aside/re-clone treatment applies: do NOT checkout in
        # place (local edits would be carried over silently), move the old
        # checkout aside so it is preserved for manual recovery, then fall
        # through to a fresh clone of the correct branch.
        #
        # IMPORTANT: Only move aside when a CONCRETE branch name was read AND
        # it differs from the requested branch. When the read returns None
        # (detached HEAD, unreadable .git/HEAD, gitfile layout) we fall
        # through to the update below, which moves the checkout aside
        # (restorable) and re-clones the checked URL. Detached HEAD is the normal healthy
        # state for tag-pinned entries (and for any commit-pinned checkout,
        # which is always fetched detached — see :func:`_git_fetch_commit`);
        # treating it as a confirmed mismatch would destroy a working
        # checkout on every update cycle.
        clone_branch = await asyncio.to_thread(_read_clone_branch, dest)
        if clone_branch is None:
            # Unknown branch state — do not destroy the checkout.
            log_lines.append(
                f"Cannot determine branch of existing checkout at {dest} "
                f"(detached HEAD or unreadable .git/HEAD); skipping "
                f"branch re-convergence and proceeding with the update"
            )
        elif clone_branch != branch:
            log_lines.append(
                f"Existing clone branch {clone_branch!r} does not match "
                f"requested branch {branch!r}; moving aside for re-clone"
            )
            moved_aside = await _move_checkout_aside(dest, log_lines)
            if moved_aside is None:
                log_lines.append(
                    f"Refusing to build from the checkout on the wrong branch at {dest}"
                )
                return {
                    "ok": False,
                    "name": dest.name,
                    # Human sentence in `error`, machine slug in `code`: the
                    # install banner renders `result.error`, never `.message`.
                    "code": "stale_clone_not_removed",
                    "error": (
                        "A checkout on the wrong branch is present and could not be "
                        "moved aside. Remove it manually and retry the install."
                    ),
                }
            # Origin was already verified identical above, so this is the SAME
            # repository the user was on — only its branch drifted. That makes
            # it restorable on a later build/install failure, exactly like the
            # pinned-install move-aside below: a failed transaction must put
            # the user's own (possibly edited) branch-A tree back rather than
            # strand it as an undiscoverable `.stale-*` sibling.
            moved_aside_is_restorable = True

    if moved_aside is None and await asyncio.to_thread(_is_checkout, dest):
        if commit:
            # A PINNED INSTALL NEVER REUSES AN EXISTING TREE.
            #
            # Reusing a tree means trusting on-disk state: a destination that is
            # not a checkout, a half-built one an exception left, HEAD equality
            # standing in for contents, or content `git status` cannot report at
            # all. The last one is why no cleanliness check can close this class: `.git/`
            # is never reported by any `git status` variant, so an added
            # `.git/hooks/post-checkout` is invisible, and an untracked
            # `sitecustomize.py` executes on interpreter start if the tree lands on
            # `sys.path`. Both run attacker code while the receipt records the pin.
            #
            # So the pin's meaning is restored structurally instead: the tree the
            # build sees is one this call fetched, not one it inspected. The old
            # checkout is moved aside (never deleted) and the fresh-checkout path
            # below fetches into an empty destination created by
            # `git init --template=`, which is also what keeps hooks absent.
            #
            # The cost is one shallow fetch of a single commit per pinned reinstall.
            # Skipping it would buy that round-trip with trust in an agent-writable
            # directory.
            moved_aside = await _move_checkout_aside(dest, log_lines)
            # This one is the SAME repository with the user's own edits, so a failed
            # transaction must put it back. The origin-mismatch move above is a
            # DIFFERENT repository's checkout: restoring that would hand the build the
            # very tree the mismatch gate refused, so it is only ever retained. One
            # list carrying both meanings is what made a failed pinned update either
            # lose the user's edits or resurrect the wrong repo, depending on which
            # rule won.
            moved_aside_is_restorable = moved_aside is not None
            if moved_aside is None:
                return {
                    "ok": False,
                    "name": dest.name,
                    # Human sentence in `error`, machine slug in `code`: the
                    # install banner renders `result.error`, never `.message`.
                    "code": "existing_checkout_not_moved_aside",
                    "error": (
                        "The existing app checkout could not be moved aside, so a "
                        "pinned install cannot be performed safely. Remove or move it "
                        "manually and retry the install."
                    ),
                }
            # Fall through: `dest` is gone, so the pinned fetch below
            # creates it fresh inside the try/finally that owns restoration.
        else:
            # A same-origin checkout on its branch (or one whose branch could not be
            # read) is never fetched into or pulled. Its own ``.git/config``
            # (``url.<x>.insteadOf``, a helper, a filter driver) and any object it
            # holds are not part of what was checked, and a scratch repository
            # imported into it would bring unchecked objects in. Move it aside
            # (restorable on a failed install) and fall through to a fresh clone of
            # the exact checked URL, which is the only URL the update uses.
            log_lines.append(
                "Updating from the checked URL requires a fresh clone; moving "
                "the existing checkout aside for a restorable replacement"
            )
            moved_aside = await _move_checkout_aside(dest, log_lines)
            if moved_aside is None:
                return {
                    "ok": False,
                    "name": dest.name,
                    "code": "existing_checkout_not_moved_aside",
                    "error": (
                        "The existing app checkout could not be moved aside, so an "
                        "update cannot be performed safely. Remove or move it "
                        "manually and retry the install."
                    ),
                }
            moved_aside_is_restorable = True

    # Fresh checkout.
    #
    # Both the pinned and the branch path run inside the SAME try/finally below,
    # which owns moved-aside restoration. The first draft gave the pinned path its
    # own restore, which skipped on a spawn exception or cancellation -- and the two
    # copies could nest, stranding the user's old checkout. One restoration path,
    # exercised by both.
    clone_succeeded = False
    # Whether this attempt made the empty clone destination (``_clone_carveout_settled``).
    # The ``finally`` removes it on any failure, a refused sandbox wrap included, so a
    # later pinned install does not meet an empty directory that is not a checkout.
    created_dest = False
    try:
        if commit:
            result = await _git_fetch_commit(
                git_url,
                commit,
                dest,
                log_lines,
                credential_target=credential_target,
                clone_env=clone_env,
                sandbox_mode=sandbox_mode,
                forward_ssh_auth_sock=forward_sock,
                index_originated=index_originated,
                gh_path=gh_path,
                wait_on_progress=True,
            )
            if result is not None:
                return result
            clone_succeeded = True
            return None

        if isolate_transport:
            result = await _git_fetch_branch(
                git_url,
                branch,
                dest,
                log_lines,
                credential_target=credential_target,
                clone_env=clone_env,
                sandbox_mode=sandbox_mode,
                index_originated=index_originated,
                gh_path=gh_path,
                wait_on_progress=True,
            )
            if result is not None:
                return result
            clone_succeeded = True
            return None

        log_lines.append(f"Cloning {_strip_git_target_userinfo(git_url)} (branch: {branch})...")
        await asyncio.to_thread(_ensure_directory, dest.parent)
        git_bin = await asyncio.to_thread(_trusted_git)
        if not git_bin:
            return {
                "ok": False,
                "name": dest.name,
                "error": "no trusted git executable for the registry clone",
            }
        # TRANSFER only: ``--no-checkout`` fetches the objects under the isolated
        # transfer env (no user config, no smudge). The working tree is populated
        # by a LOCAL checkout afterwards, under the normal env, so Git LFS and
        # filter drivers resolve. No LFS pin on the transfer (it does not smudge).
        clone_cmd = [
            git_bin,
            *_HOOKS_NEUTRALIZER_ARGV,
            "clone",
            "--no-checkout",
            "--progress",
            "--depth",
            "1",
            "--branch",
            branch,
            "--single-branch",
            "--",
            git_url,
            str(dest),
        ]
        clone_applied: list[bool] = []
        created_dest = not await asyncio.to_thread(dest.exists)
        sandboxed_cmd, _cleanup = await wrap_argv_async(
            clone_cmd,
            mode=sandbox_mode,
            forward_ssh_auth_sock=forward_sock,
            forward_ssh_auth_sock_out=clone_applied if forward_sock else None,
            extra_writable_dirs=await _clone_carveout_settled(dest),
            _prepare=wrap_argv,
        )
        sandboxed_cmd = cgroup_scope_argv(sandboxed_cmd)  # cgroup DoS ceiling
        transport_env = await _transfer_env(
            clone_env,
            git_url,
            credential_target,
            owner_designated=not index_originated,
            forward_applied=clone_applied,
            git_bin=git_bin,
        )
        # `rmtree_force`, never `shutil.rmtree(..., ignore_errors=True)`: what a
        # half-finished `git clone` leaves at *dest* is a git checkout, and git
        # creates `.git/objects/pack/*.{pack,idx,rev}` READ-ONLY. On Windows that
        # is the FILE_ATTRIBUTE_READONLY bit, so the unlink raises, `ignore_errors`
        # swallows it, and the tree stays on disk while this returns an error the
        # caller reads as "nothing was left behind".
        #
        # Only the FRESH-INSTALL path reaches the three removals below; when an
        # existing checkout was moved aside the `finally` owns the unwind and
        # already copes with a surviving tree. That asymmetry is the bug: with
        # nothing moved aside, an undeletable partial clone is never noticed, and
        # the next install finds `dest/.git` present with a matching origin and
        # takes the fast-forward branch instead -- `git pull` in a repo the clone
        # never finished, which fails, so every retry of that install fails too.
        clone_output = ""
        # The clone reads none of the user's git CONFIG: the system/global disable
        # in ``_git_network_env`` is independent of HOME. An index-originated clone
        # also gets an empty temp HOME/XDG (removed when this block exits) so it
        # offers no credential store; an owner-designated clone keeps the real HOME
        # so a ``store`` helper or ``.netrc`` still authenticates. A fresh ``git
        # clone`` writes the checkout's config itself, so there is no reused config
        # file to read here.
        transport_env = _with_safe_directory(transport_env, dest)
        with contextlib.ExitStack() as home_stack:
            transport_env = {
                **transport_env,
                **home_stack.enter_context(transfer_home(not index_originated)),
            }
            proc = await create_subprocess_limited(
                *sandboxed_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=platform_compat.IS_POSIX,
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
                env=transport_env,
            )
            try:
                stdout = await _communicate_while_progressing(proc, _CLONE_TIMEOUT)
                clone_output = _loggable_git_transport_output(
                    stdout.decode(errors="replace").strip(),
                    credentialed=credentialed_transport,
                )
                log_lines.append(clone_output)
            except asyncio.TimeoutError:
                await _kill_process_group(proc)
                await _rmtree_force_settled(dest)
                return {
                    "ok": False,
                    "name": dest.name,
                    "error": _with_network_hint("git clone failed", "timed out"),
                }
            except asyncio.CancelledError:
                await _kill_process_group(proc)
                await _rmtree_force_settled(dest)
                raise
        if proc.returncode != 0:
            await _rmtree_force_settled(dest)
            if index_originated:
                # The clone ran credential-free (anonymous_git_env + strict
                # sandbox) because the repo URL came from an external registry
                # index whose repo differs from the registry URL, so owner
                # credentials were withheld (confused-deputy defense). A private
                # sibling repo therefore fails to clone. BUT the credential-
                # posture remedy ("private app repos must live inside the
                # registry repo") is only honest when a withheld credential is a
                # plausible cause: gate it on an auth-shaped failure class. A
                # typo'd branch, a DNS blip, or a deleted public repo returns the
                # bare honest failure instead — being told to restructure
                # repositories for a transient error is the misleading-remedy
                # defect this gate closes.
                #
                # No raw clone output ever reaches the banner: the classifiers
                # return only booleans, and the appended failure class is a
                # CONSTANT allowlisted label, so credential-bearing or path-
                # bearing stderr cannot leak (PR-1418 lesson).
                if _git_output_is_auth_shaped(clone_output):
                    remedy_lead = "so owner credentials are withheld"
                elif "repository not found" in clone_output.lower():
                    # A private repo the caller cannot see reads as "repository
                    # not found", so on this credential-free clone a withheld
                    # credential is a *possible* (not certain) cause: keep the
                    # hint, softened to "a likely cause". Deliberately NARROW —
                    # a *branch* not found ("Remote branch X not found") is a
                    # definite typo, not a posture signal, so the bare token
                    # "not found" is excluded.
                    remedy_lead = "so a likely cause is that owner credentials are withheld"
                else:
                    remedy_lead = ""
                if remedy_lead:
                    # Human sentence in `error`, machine slug in `code`: the
                    # install banner renders `result.error`, never `.message`.
                    return {
                        "ok": False,
                        "name": dest.name,
                        "code": "git_clone_failed_no_credentials",
                        "error": (
                            "Git clone failed (cloned without credentials because "
                            "this app's repo URL differs from the registry URL, "
                            f"{remedy_lead}). Private app repos must live inside "
                            "the registry repo — see the monorepo layout in "
                            "docs/app-kit/publishing-guide.md."
                        ),
                    }
                refusal = _strict_ssh_route_failure(git_url, clone_output, dest.name)
                if refusal is not None:
                    return refusal
                # Not auth-shaped: bare honest failure, with the redacted
                # (allowlisted, constant) failure class when one is recognized.
                failure_class = _redacted_git_failure_class(clone_output)
                if failure_class and not _git_output_is_redirect(clone_output):
                    return {
                        "ok": False,
                        "name": dest.name,
                        "code": "git_clone_failed",
                        "error": _with_network_hint(
                            f"Git clone failed: {failure_class}", clone_output, named=True
                        )
                        + ".",
                    }
            if _git_output_is_no_read_access(clone_output):
                return {
                    "ok": False,
                    "name": dest.name,
                    "code": "git_clone_failed",
                    "error": "Git clone failed: this account has no read access to the repository.",
                }
            return {
                "ok": False,
                "name": dest.name,
                "code": "git_clone_failed",
                "error": _with_redirect_hint(
                    _with_network_hint("git clone failed", clone_output), clone_output
                ),
            }
        # LOCAL checkout + LFS smudge under the normal env (see `_local_checkout`).
        co_code, co_out = await _local_checkout(
            git_bin, git_url, branch, dest, sandbox_mode, clone_env, forward_sock
        )
        if co_code != 0:
            log_lines.append(co_out)
            await _rmtree_force_settled(dest)
            return {
                "ok": False,
                "name": dest.name,
                "code": "git_checkout_failed",
                "error": "git checkout of the fetched tree failed",
            }
        clone_succeeded = True
        return None
    finally:
        if created_dest and not clone_succeeded and moved_aside is None:
            await _rmtree_force_settled(dest)
        if moved_aside is not None:
            if clone_succeeded:
                # Clone verified — but do NOT delete moved_aside yet.
                # The caller's build/install step has not run; if it fails
                # the user loses their old (possibly locally modified) code.
                # Instead, surface the path for the caller to clean up
                # after the full install transaction succeeds.
                if pending_cleanup is not None:
                    pending_cleanup.append(moved_aside)
                # Reported separately, because only a same-repository move may be
                # restored: putting an origin-mismatched checkout back would give the
                # build the tree that gate refused.
                if moved_aside_is_restorable and restorable_stale is not None:
                    restorable_stale.append(moved_aside)
            else:
                # Clone did NOT succeed: put the old checkout back, all of it in one
                # worker, so a cancel (or a second one) cannot stop it halfway and
                # leave the slot empty. The cancel is passed on once it has ended.
                messages, cancel_owed = await _probe_settled(
                    lambda slot: _put_checkout_back(moved_aside, slot), dest
                )
                log_lines.extend(messages)
                if cancel_owed:
                    raise asyncio.CancelledError()


async def _git_clone_or_pull_with_gh(
    git_url: str,
    branch: str,
    dest: Path,
    log_lines: list[str],
    *,
    github_repo: str,
    pending_cleanup: list[Path] | None,
    restorable_stale: list[Path] | None,
    commit: str,
) -> dict[str, Any] | None:
    """The owner-designated clone of *github_repo*, then once more through ``gh``.

    The first attempt is the ordinary one. Only a failure of the git transport
    itself that reads like a private repository (no ``code``, or
    ``git_clone_failed``, and :func:`_private_github_shaped` output) goes on;
    every structural refusal (an untrusted host, a checkout that cannot be moved
    aside, a pinned commit that did not land) is returned as it is.
    """
    start = len(log_lines)
    result = await _git_clone_or_pull(
        git_url,
        branch,
        dest,
        log_lines,
        pending_cleanup=pending_cleanup,
        restorable_stale=restorable_stale,
        commit=commit,
        gh_fallback=False,
    )
    if result is None or result.get("code") not in (None, "git_clone_failed"):
        return result
    if not _private_github_shaped("\n".join(str(line) for line in log_lines[start:])):
        return result
    gh_path, cause = await _gh_access(github_repo)
    if cause:
        sentence = _gh_refusal_sentence(cause, github_repo)
        log_lines.append(sentence)
        return {"ok": False, "name": dest.name, "code": cause, "error": sentence}
    log_lines.append(
        f"{github_repo} looks private; retrying with the GitHub CLI sign-in on this computer..."
    )
    return await _git_clone_or_pull(
        git_url,
        branch,
        dest,
        log_lines,
        pending_cleanup=pending_cleanup,
        restorable_stale=restorable_stale,
        commit=commit,
        gh_path=gh_path,
        gh_fallback=False,
    )
