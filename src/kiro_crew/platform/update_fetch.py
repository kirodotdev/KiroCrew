"""The isolated fetch the update check and the unattended apply share.

Split out of :mod:`kiro_crew.platform.update_governance`, which owns the guards
(the exec-vector pins, the config refusals and the source pin). This module owns
the one git operation of the update seam that WRITES a ref: the fetch, run
against a throwaway git dir so the checkout's own config can name no hook that
fires on it. Every git read it makes goes through that module's guarded probe.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath

from kiro_crew import platform_compat
from kiro_crew.git_tmp_packs import reap_stale_tmp_packs
from kiro_crew.platform.update_governance import (
    _OID_RE,
    _git,
    _git_probe,
    _local_fetch_url,
    git_command_env,
    loggable_path,
    resolve_remote_url,
)

logger = logging.getLogger(__name__)


#: A git config key under ``http`` that carries an auth header, bare or
#: URL-scoped (``http.extraHeader``, ``http.https://host/.extraHeader``). The
#: URL-scoped form is what ``actions/checkout`` writes, so an exact-key lookup
#: for the bare name alone breaks an authenticating checkout's update fetch.
_HTTP_EXTRA_HEADER_RE = re.compile(r"^http\.(?:.+\.)?extraheader$", re.IGNORECASE)


def _scratch_http_auth_pairs(proj: str) -> list[tuple[str, str]]:
    """``(key, value)`` pairs re-applying the checkout's ``http.*.extraHeader`` auth.

    A checkout that authenticates only through a repo-local ``http.extraHeader``
    or ``http.<url>.extraHeader`` (the form ``actions/checkout`` writes) must
    still fetch through the isolated git dir, whose own config carries none of
    it. Every such key is forwarded, in config order. The caller applies them
    through ``GIT_CONFIG_COUNT``/``GIT_CONFIG_KEY_n``/``GIT_CONFIG_VALUE_n``,
    which git takes verbatim and NEVER re-splits -- unlike a ``-c key=value``
    argument, which git splits at the first ``=`` so a subsection URL containing
    ``=`` could smuggle a ``proxy``/``sslcainfo`` setting past the key filter and
    redirect the transport. A value with a newline or NUL is dropped. A header is
    DATA, never a program, so forwarding it is not an exec vector the isolation
    exists to close, and the transport-trust keys (``http.sslVerify`` and the
    CA/cert/proxy family) are refused upstream by :func:`repo_exec_config_reason`
    before any fetch, so none reach here.
    """
    listing = _git_probe(proj, "config", "--get-regexp", r"^http\.")
    if not listing:
        return []
    pairs: list[tuple[str, str]] = []
    for line in listing.splitlines():
        key, _, value = line.partition(" ")
        if _HTTP_EXTRA_HEADER_RE.match(key) and "\n" not in value and "\0" not in value:
            pairs.append((key, value))
    return pairs


#: The scopes whose ``credential.*`` entries reach the scratch fetch: never the repository's own.
_FORWARDED_CREDENTIAL_SCOPES = frozenset({"system", "global"})


def _env_pins_credential_helper(env: Mapping[str, str]) -> bool:
    """Whether *env*'s ``GIT_CONFIG_*`` entries set ``credential.helper``."""
    count = int(env.get("GIT_CONFIG_COUNT") or 0)
    return any(
        env.get(f"GIT_CONFIG_KEY_{index}", "").lower() == "credential.helper"
        for index in range(count)
    )


def _scratch_credential_pairs(proj: str, env: Mapping[str, str] | None) -> list[tuple[str, str]]:
    """``(key, value)`` pairs giving the scratch fetch the checkout's credential view.

    An *env* that leaves ``credential.helper`` unpinned reads the operator's own
    global and system config, but the scratch git dir sits outside the checkout,
    has a synthetic HEAD and names no remote, so no ``includeIf`` (``gitdir:``,
    ``onbranch:``, ``hasconfig:remote.*.url:``) that selects a helper for this
    checkout matches there. So the ``credential.*`` entries of those scopes are
    resolved against *proj* itself, under the same *env*, and returned in git's
    order behind an empty ``credential.helper`` reset, which clears the list the
    scratch read on its own before the resolved one replaces it. ``git config``
    only reads files, so resolving runs no helper. An *env* that pins
    ``credential.helper`` (the isolated default) forwards nothing: its pin clears
    every helper, and on Windows that env still reads the system config, whose
    helper must stay off.
    """
    if env is None or _env_pins_credential_helper(env):
        return []
    listing = _git_probe(
        proj, "config", "--show-scope", "-z", "--get-regexp", r"^credential\.", env=dict(env)
    )
    if not listing:
        return []
    fields = listing.split("\0")
    pairs: list[tuple[str, str]] = []
    # `-z` prints `<scope>\0<key>\n<value>\0` per entry; a key with no `=` has no value.
    # A value keeps its own newlines (a multi-line helper snippet): GIT_CONFIG_VALUE_<n>
    # is never re-split.
    for scope, entry in zip(fields[0::2], fields[1::2]):
        key, sep, value = entry.partition("\n")
        if scope not in _FORWARDED_CREDENTIAL_SCOPES:
            continue
        pairs.append((key, value if sep else "true"))
    return [("credential.helper", ""), *pairs] if pairs else []


def _scratch_fetch_env(
    env: Mapping[str, str], scratch: str, objects_dir: str, auth_pairs: list[tuple[str, str]]
) -> dict[str, str]:
    """The environment the fetch into *scratch* runs with; see :func:`fetch_and_pin_upstream`."""
    fetch_env = dict(env)
    fetch_env["GIT_DIR"] = scratch
    fetch_env["GIT_OBJECT_DIRECTORY"] = objects_dir
    # PATH is pinned for this fetch only (callers pass a trusted absolute
    # git). git resolves a transport helper and `ssh` off PATH at exec time,
    # and a gateway PATH can lead with an agent-writable directory. Not in
    # git_command_env: callers there may spawn a bare `git` found on PATH.
    trusted_path = platform_compat.trusted_system_path()
    if trusted_path is not None:
        fetch_env["PATH"] = trusted_path
    # Forward the operator's credential config as resolved for the checkout and
    # the checkout's http auth headers at `-c` precedence via the GIT_CONFIG_*
    # env (git never re-splits these), appended after git_command_env's pins.
    count = int(fetch_env.get("GIT_CONFIG_COUNT", "0"))
    for key, value in auth_pairs:
        fetch_env[f"GIT_CONFIG_KEY_{count}"] = key
        fetch_env[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1
    fetch_env["GIT_CONFIG_COUNT"] = str(count)
    return fetch_env


class _ScratchHandoff:
    """Who removes the throwaway git dir when the fetch is cancelled mid-prepare.

    The prepare step runs on a worker thread that a cancel cannot stop, and the
    dir carries no scratch owner record and no allocator's name, so the scratch
    sweep never reclaims it.
    Under :attr:`lock`, the worker either sees :attr:`abandoned` and removes the
    dir itself, or records it in :attr:`scratch` for the cancelled caller to
    remove. Neither side waits on the other, so a cancel returns at once.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.abandoned = False
        self.scratch = ""


def _abandon(handoff: _ScratchHandoff) -> None:
    """Mark *handoff* abandoned; remove the dir off-loop if the worker already handed it over."""
    with handoff.lock:
        handoff.abandoned = True
        built = handoff.scratch
    if built:
        # Submitted now and never awaited: it runs to the end however often the
        # caller is cancelled after this.
        asyncio.get_running_loop().run_in_executor(None, shutil.rmtree, built, True)


def _prepare_isolated_fetch(
    proj: str,
    remote: str,
    branch: str,
    handoff: _ScratchHandoff | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str, str, list[tuple[str, str]]] | None:
    """Resolve the URL and build the throwaway git dir, off the event loop.

    Returns ``(url, objects_dir, scratch, auth_pairs)`` or ``None`` when the
    remote has no usable URL or the object store cannot be located, or when
    *handoff* was abandoned while the dir was built (the dir is then removed).
    *env* is the environment the fetch will run with; ``auth_pairs`` are the
    ``GIT_CONFIG_*`` entries it adds (credential config, then http auth headers).

    The object store is asked of git (``rev-parse --git-path objects``), not
    hard-coded to ``proj/.git``, so a linked worktree or a submodule -- whose
    ``.git`` is a pointer file -- resolves to its real common object store. The
    scratch dir is created under the sandbox-masked crew scratch root, NOT the
    shared system tempdir: a same-UID sandboxed agent can write ``/tmp`` and
    would race a hook into the scratch config, but the masked root it cannot
    reach. The scratch repo inherits the checkout's OBJECT FORMAT (a SHA-256
    checkout cannot be fetched through a SHA-1 scratch), but none of its
    executable config. The filesystem work and git probes are grouped here so
    the async caller runs them in one thread rather than touching disk on the
    loop.
    """
    from kiro_crew import agent_scratch

    # Isolated even for a fetch under the operator's config: that fetch applies its
    # `insteadOf` rewrites to this URL itself, so a pre-rewritten URL would get two.
    url = resolve_remote_url(proj, fetch_env=git_command_env(), remote=remote)
    if not url:
        logger.warning("Update fetch: no usable URL for remote %s", remote)
        return None
    url = _local_fetch_url(proj, url)
    objects_dir = _git(proj, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    if not objects_dir or not os.path.isdir(objects_dir):
        logger.warning("Update fetch: %s has no object store to fetch into", loggable_path(proj))
        return None
    object_format = _git(proj, "rev-parse", "--show-object-format") or "sha1"

    root = agent_scratch.scratch_root()
    os.makedirs(root, exist_ok=True)
    scratch = tempfile.mkdtemp(prefix="kirocrew-update-fetch-", dir=str(root))
    try:
        prepared = _fill_isolated_fetch(
            proj, remote, branch, url, objects_dir, object_format, scratch, env
        )
    except BaseException:
        # The scratch sweep leaves a directory with no owner record and no
        # allocator's name in place, and this one has neither, so a dir left
        # here would stay for good.
        shutil.rmtree(scratch, ignore_errors=True)
        raise
    if prepared is None or handoff is None:
        return prepared
    with handoff.lock:
        abandoned = handoff.abandoned
        if not abandoned:
            handoff.scratch = scratch
    if abandoned:
        shutil.rmtree(scratch, ignore_errors=True)
        return None
    return prepared


def _fill_isolated_fetch(
    proj: str,
    remote: str,
    branch: str,
    url: str,
    objects_dir: str,
    object_format: str,
    scratch: str,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str, str, list[tuple[str, str]]] | None:
    """Write the throwaway git dir's files into *scratch*; see :func:`_prepare_isolated_fetch`."""
    for sub in ("objects/info", "objects/pack", "refs/heads", "refs/tags", "refs/kirocrew-have"):
        os.makedirs(os.path.join(scratch, sub), exist_ok=True)
    with open(os.path.join(scratch, "HEAD"), "w", encoding="utf-8") as handle:
        handle.write("ref: refs/heads/_kirocrew_update\n")
    # SHA-256 needs repositoryformatversion=1 + the extensions entry; SHA-1 is
    # the version-0 default. Only this non-executable setting is carried over.
    if object_format == "sha256":
        config = "[core]\n\trepositoryformatversion = 1\n\tbare = true\n[extensions]\n\tobjectformat = sha256\n"
    else:
        config = "[core]\n\trepositoryformatversion = 0\n\tbare = true\n"
    with open(os.path.join(scratch, "config"), "w", encoding="utf-8") as handle:
        handle.write(config)
    # A shallow checkout's boundary commits live in its `shallow` file. The
    # scratch repo shares the object store but not that file, so without it the
    # negotiation walks past the boundary into missing parents and fails. Copied
    # line by line, each one checked to be an object id.
    shallow_src = _git(proj, "rev-parse", "--path-format=absolute", "--git-path", "shallow")
    if shallow_src and os.path.isfile(shallow_src):
        with open(shallow_src, encoding="utf-8", errors="replace") as handle:
            boundary = [line.strip() for line in handle if line.strip()]
        if not all(_OID_RE.match(oid) for oid in boundary):
            logger.warning("Update fetch: %s has an unreadable shallow file", loggable_path(proj))
            shutil.rmtree(scratch, ignore_errors=True)
            return None
        with open(os.path.join(scratch, "shallow"), "w", encoding="utf-8") as handle:
            handle.write("".join(oid + "\n" for oid in boundary))
    # Seed the commits the checkout already has as scratch refs, so the fetch
    # negotiation offers them as "have"s and the server sends only the delta.
    # Without any ref the scratch repo would re-download the whole history into
    # a fresh pack on every poll. The existing remote-tracking tip and HEAD both
    # live in the common object store the fetch writes to, so they are valid
    # haves. Written as loose refs in the scratch dir this owns (no proj write).
    haves = [
        _git(proj, "rev-parse", "--verify", "--quiet", "HEAD"),
        _git(proj, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}/{branch}"),
    ]
    for index, have in enumerate(haves):
        if _OID_RE.match(have):
            with open(os.path.join(scratch, "refs", "kirocrew-have", str(index)), "w") as handle:
                handle.write(have + "\n")
    auth_pairs = _scratch_credential_pairs(proj, env) + _scratch_http_auth_pairs(proj)
    return url, objects_dir, scratch, auth_pairs


def _read_fetched_commit(proj: str, scratch: str) -> str | None:
    """The fetched COMMIT id, read from *scratch*'s ``FETCH_HEAD`` and verified.

    The raw ``FETCH_HEAD`` id is peeled and checked to be a commit (``rev-parse
    --verify <oid>^{commit}``) against *proj*'s object store, where the fetch
    deposited it. Fetching ``refs/heads/<branch>`` already keeps a same-named
    upstream TAG out of the answer; this is the belt-and-suspenders that a
    non-commit id is never handed to ``reset --hard``. ``None`` when
    ``FETCH_HEAD`` is unreadable or the id is not a commit.
    """
    try:
        with open(os.path.join(scratch, "FETCH_HEAD"), encoding="utf-8", errors="replace") as fh:
            first = fh.readline().split()
    except OSError:
        return None
    oid = first[0].strip() if first else ""
    if not _OID_RE.match(oid):
        return None
    commit = _git(proj, "rev-parse", "--verify", "--quiet", f"{oid}^{{commit}}")
    return commit if _OID_RE.match(commit) else None


def _partial_clone_filter(proj: str) -> str:
    """The filter a fetch into *proj* must ask for: its own kind, ``""`` when complete.

    Any remote's filter counts, not only the fetched one's: a clone of a fork that
    follows ``upstream`` lacks files whichever remote a commit came from. The value is
    one of two constants, never the text the checkout's config holds.
    """
    configured = _git(proj, "config", "--get-regexp", r"^remote\..*\.partialclonefilter$")
    if not configured:
        return ""
    values = [line.rpartition(" ")[2] for line in configured.splitlines()]
    return "tree:0" if any(value.startswith("tree:") for value in values) else "blob:none"


def _missing_objects(proj: str, commit: str, paths: Sequence[str]) -> list[str]:
    """Object ids *proj* must fetch next so that *paths* of *commit* can be read.

    For each path, the first thing on the way to it that the object store lacks: a
    folder in a treeless clone (``--filter=tree:<depth>``), which cannot name what is
    below it, or the file itself. A path *commit* does not have adds nothing.
    """
    # Read off the commit: `<commit>^{tree}` does not resolve while the tree is missing.
    root = _git(proj, "cat-file", "commit", commit).partition("\n")[0].removeprefix("tree ")
    missing: list[str] = []
    for path in paths:
        # Outermost first; `parents` ends with the root folder, which *root* names.
        folders = [str(folder) for folder in PurePosixPath(path).parents][-2::-1]
        for name in ("", *folders, path):
            oid = root
            if name:
                oid = _git(proj, "rev-parse", "--verify", "--quiet", f"{commit}:{name}")
            if not _OID_RE.fullmatch(oid):
                break
            if not _git(proj, "cat-file", "-t", oid):
                missing.append(oid)
                break
    return list(dict.fromkeys(missing))


async def _run_fetch(
    git: str,
    proj: str,
    url: str,
    refspecs: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout: float,
    by_id: bool = False,
    object_filter: str = "",
) -> bool:
    """One ``git fetch`` of *refspecs* from *url*; whether it succeeded, logged when not.

    *env* names the scratch git dir (:func:`_scratch_fetch_env`). *by_id* says the
    refspecs are object ids: none of the commits already here is then offered, since
    the server leaves out every file it believes an offered commit came with.
    *object_filter* leaves out what a partial clone does not hold. The child is killed
    and reaped on a timeout and on a cancel.
    """
    proc = await asyncio.create_subprocess_exec(
        git,
        *(("-c", "fetch.negotiationAlgorithm=noop") if by_id else ()),
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-recurse-submodules",
        "--no-auto-gc",
        "--upload-pack=git-upload-pack",
        *((f"--filter={object_filter}",) if object_filter else ()),
        "--",
        url,
        *refspecs,
        cwd=proj,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.CancelledError:
        await platform_compat.kill_and_reap(proc)
        raise
    except asyncio.TimeoutError:
        await platform_compat.kill_and_reap(proc)
        logger.warning("Update fetch timed out")
        return False
    if proc.returncode != 0:
        logger.warning(
            "Update fetch failed (rc=%s): %s",
            proc.returncode,
            (err or b"").decode(errors="replace").strip(),
        )
        return False
    return True


async def fetch_and_pin_upstream(
    proj: str,
    remote: str,
    branch: str,
    *,
    git: str,
    env: Mapping[str, str],
    timeout: float = 30.0,
    paths: Sequence[str] = (),
) -> str | None:
    """Fetch ``<remote>/<branch>`` for *proj* and return the fetched commit id.

    The one git operation in the update seam that WRITES a ref -- the fetch --
    is the one the checkout's own config can hook: the ref update fires
    ``reference-transaction``, and a ``hook.<name>.command`` raced into
    ``.git/config`` after the exec-config preflight read it runs on the host.
    No ``-c`` pin or fetch flag closes that (verified: even a ``FETCH_HEAD``-only
    fetch opens a ref transaction).

    So the fetch runs against a THROWAWAY git dir this builds and owns, whose
    config carries only our pins and names no hook (an *env* built with
    ``git_command_env(human_transport=True)`` also reads the operator's global
    config, as ``kirocrew update``'s own fetch does; the hook pins still apply),
    while its objects are
    deposited straight into *proj*'s own object store (``GIT_OBJECT_DIRECTORY``)
    so the caller reads and resets against *proj*. The fetched tip is returned as
    an OID the caller uses directly; no ref in *proj* is written, so there is no
    ref transaction and no hook. (*proj*'s remote-tracking ref is left as the
    last ``git fetch`` / ``kirocrew update`` set it -- ``kirocrew doctor`` already
    says "as of last fetch". Refreshing it here from agent-controlled
    ``remote``/``branch`` was tried and drew repeated path-traversal findings for
    a cosmetic gain, so it is deliberately not done.) Returns the fetched COMMIT
    id, or ``None`` on any failure (a refused source URL, a fetch error or
    timeout, a tip that is not a commit).

    ``refs/heads/<branch>`` is fetched explicitly so a same-named upstream TAG
    cannot stand in for the branch tip, and the id is verified to be a commit.
    The fetch runs with ``cwd=proj`` so a relative local remote resolves against
    the checkout, while ``GIT_DIR`` keeps the fetch's own ref write in the
    scratch dir. A repo-local ``http.*.extraHeader`` is forwarded through
    ``GIT_CONFIG_*`` env (never a re-splittable ``-c``) so an authenticating
    checkout still fetches, and so, when *env* leaves ``credential.helper``
    unpinned, are the global and system ``credential.*`` entries as resolved in
    *proj* (:func:`_scratch_credential_pairs`), so a helper an ``includeIf``
    selects for the checkout signs the fetch in.

    A partial clone (``git clone --filter=blob:none``) holds commits without their
    files, so the fetch asks for its filter: without it the server sends new files as
    changes to files it believes the clone has, and git cannot rebuild them. *paths*
    are files of the fetched commit the caller reads next. The caller's own reads run
    with git's on-demand download off, so the ones missing are fetched by id from the
    same URL, in the same scratch dir.

    The scratch dir is assembled in Python with no ``git`` subprocess, so the
    only child this spawns is the network fetch itself -- the process a timeout
    or a shutdown cancellation must kill and reap. A killed fetch keeps none of
    its download, so *timeout* must cover the whole transfer; after every fetch
    the stale ``tmp_pack_*`` that earlier killed fetches left are reaped.
    """
    handoff = _ScratchHandoff()
    try:
        prepared = await asyncio.to_thread(
            _prepare_isolated_fetch, proj, remote, branch, handoff, env
        )
    except asyncio.CancelledError:
        _abandon(handoff)
        raise
    if prepared is None:
        return None
    url, objects_dir, scratch, auth_pairs = prepared
    try:
        fetch_env = _scratch_fetch_env(env, scratch, objects_dir, auth_pairs)
        object_filter = await asyncio.to_thread(_partial_clone_filter, proj)
        if not await _run_fetch(
            git,
            proj,
            url,
            [f"refs/heads/{branch}"],
            env=fetch_env,
            timeout=timeout,
            object_filter=object_filter,
        ):
            return None

        commit = await asyncio.to_thread(_read_fetched_commit, proj, scratch)
        if commit is None:
            logger.warning("Update fetch: FETCH_HEAD is not a commit")
            return None
        # Best effort: the commit is the answer, and a caller that cannot read one of
        # these files reports that itself. Two rounds: a treeless clone needs the
        # folders first, which come with everything below them but the files.
        for _ in range(2 if object_filter and paths else 0):
            missing = await asyncio.to_thread(_missing_objects, proj, commit, paths)
            if not missing or not await _run_fetch(
                git,
                proj,
                url,
                missing,
                env=fetch_env,
                timeout=timeout,
                by_id=True,
                object_filter="blob:none",
            ):
                break
        return commit
    finally:
        await asyncio.to_thread(_cleanup_after_fetch, proj, scratch)


def _cleanup_after_fetch(proj: str, scratch: str) -> None:
    """Drop the scratch git dir and reap stale ``tmp_pack_*`` in *proj*'s object store.

    A fetch killed by its deadline leaves its partial pack behind, and the update
    check runs periodically, so the orphans would pile up without bound. The reap
    runs after EVERY fetch, the timed-out ones included; its mtime threshold
    (``git_tmp_packs.TMP_PACK_MAX_AGE_S``) is what keeps it off a pack another
    fetch is still writing, including the one just killed, which the next check
    reaps once it is old enough.
    """
    shutil.rmtree(scratch, ignore_errors=True)
    reap_stale_tmp_packs(proj)


__all__ = ["fetch_and_pin_upstream"]
