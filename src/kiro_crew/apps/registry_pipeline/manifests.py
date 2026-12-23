"""An app's ``app.json`` for the store: where it is read from, fetched and merged.

Entry subdirectories are gated lexically and joined with a symlink-resolving
containment check. The manifest comes from the verified persistent checkout or a
throwaway clone, under the credential posture the entry earns. The merge projects
index rows through ``_REGISTRY_ROW_KEYS`` and rewrites store art through the blob
proxy.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps import official_catalog
from kiro_crew.apps.registry_pipeline import _FACADE
from kiro_crew.apps.registry_pipeline.caches import (
    _MANIFEST_NEGATIVE_CACHE_TTL,
    _read_installed_manifest_cache,
    _read_manifest_cache,
    _read_manifest_negative_cache,
    _write_installed_manifest_cache,
    _write_manifest_cache,
    _write_manifest_negative_cache,
)
from kiro_crew.apps.registry_pipeline.checkout import (
    _CLONE_TIMEOUT,
    _HOOKS_NEUTRALIZER_ARGV,
    _clone_origin_matches,
    _git_fetch_branch,
    _git_fetch_commit,
    _local_checkout,
    _mkdtemp_settled,
    _rmtree_force_settled,
    _transfer_env,
    _trusted_git,
)
from kiro_crew.apps.registry_pipeline.clone_metadata import _clone_branch_matches
from kiro_crew.apps.registry_pipeline.gh_credential import (
    _gh_access,
    _github_https_repo,
    _private_github_shaped,
)
from kiro_crew.apps.registry_pipeline.git_targets import (
    _SSH_REFUSAL_PREFIX,
    _entry_git_url,
    _git_target_is_unsupported,
    _git_url_host,
    _is_ssh_git_url,
    _loggable_git_transport_output,
    _looks_like_git_url,
    _ssh_method_list_closes,
    _strip_git_target_userinfo,
)
from kiro_crew.apps.registry_pipeline.process_wait import (
    _communicate_while_progressing,
    _communicate_with_timeout,
)
from kiro_crew.apps.registry_pipeline.recovery import app_source_dir
from kiro_crew.apps.registry_pipeline.sources import (
    _context_clone_sandbox_mode,
    _owner_designated_repo_target,
    _sel_credential_grant,
    is_clone_host_trusted,
)
from kiro_crew.apps.registry_pipeline.store_art import _contained_join, _store_asset_path
from kiro_crew.apps.registry_pipeline.subprocess_env import (
    _proxy_env_has_credentials,
    anonymous_git_env,
    minimal_env,
    transfer_home,
)
from kiro_crew.apps.store_links import sanitize_links
from kiro_crew.sandbox import (
    cgroup_scope_argv,
    create_subprocess_limited,
    wrap_argv,
    wrap_argv_async,
)
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(_FACADE)


async def _fetch_app_manifest(
    repo: str,
    branch: str,
    subdirectory: str = "",
    app_name: str = "",
    git_url: str = "",
    *,
    owner_designated: bool = False,
    commit: str = "",
    allow_remote: bool = True,
    provenance: dict[str, str] | None = None,
    gh_path: str = "",
    wait_on_progress: bool = False,
) -> dict[str, Any] | None:
    """Fetch app.json for an app from its source repo (lightweight).

    Tries, in order:
      1. The persistent clone under ``~/.kiro/crew/app-sources/{app_name}/``
         (if the app was already cloned by a previous install).
      2. A throwaway shallow clone of *git_url* into a temp directory, from
         which only ``app.json`` is read (the clone is then discarded).

    Returns the parsed app.json dict, or None on failure.  All failures are
    swallowed (returns None) so a missing/unreachable repo never crashes the
    listing path on a vanilla machine. *subdirectory* is an untrusted
    index-controlled value; it is joined via :func:`_contained_join` so an
    absolute/``..``/symlink value can never read outside the clone root.

    *owner_designated*: when True (same-repo credential carve-out), the
    clone uses ``minimal_env()`` + context sandbox mode instead of the
    default anonymous+strict posture, and asks to keep the ssh-agent socket
    (``wrap_argv`` re-judges that against the tier). Only set when the entry's
    effective clone URL is byte-identical to the owner-configured registry repo
    URL.

    *gh_path*: a private ``https://github.com/<owner>/<repo>`` source. An
    *owner_designated* fetch that fails the way a private repository fails asks
    :func:`_gh_access` and, when the host's ``gh`` can read the repository, runs
    once more with *gh_path* through the split fetch, whose network step alone
    signs in. A fetch that is not owner-designated never reaches ``gh``.

    *commit*: a pinned commit. When set, the manifest is read from THAT tree
    rather than a branch tip, and the local fast path compares commits instead of
    branch names. This matters on the install path specifically: this manifest is
    what the admission gate inspects, so reading it from a branch tip while the
    install fetches a pinned commit would gate one tree and install another --
    and a pinned row carries no branch at all, so the branch would silently be
    the ``"main"`` default.

    *allow_remote*: when False, only step 1 runs -- the local persistent clone
    is still read, and a miss returns None without cloning. The listing passes
    False while a failed-fetch marker is fresh, so an app that is already
    installed keeps its manifest while the remote stays off.

    *provenance*: when given, ``provenance["source"]`` is set to ``"installed"``
    if the answer came from step 1. That copy is the INSTALLED tree, not what the
    branch publishes now, so a caller that caches the answer as the source's
    manifest needs to know (``_resolve_manifest``). ``provenance["ssh_sign_in"]``
    is set to ``"refused"`` when the clone failed on ssh's own sign-in refusal
    (``_is_ssh_sign_in_refusal``), which holds for every repository at that ssh
    destination (``_resolve_manifest``).

    *wait_on_progress*: the clone or fetch keeps going while git reports progress,
    as the checkout an install or update downloads does (``_git_clone_or_pull``),
    instead of stopping ``_CLONE_TIMEOUT`` after it started. The install path sets
    it; the listing keeps the fixed wait.
    """

    def _read_manifest_text(path: Path) -> str | None:
        # Blocking: the ``is_file`` probe and the read are both filesystem calls,
        # so each caller below runs this in ONE ``asyncio.to_thread`` hop rather
        # than probing on the event loop. None means "not a regular file"; read
        # errors propagate to the caller's own handler.
        if not path.is_file():
            return None
        return path.read_text("utf-8")

    credential_target = git_url or repo
    if _git_target_is_unsupported(credential_target):
        logger.warning("registry manifest fetch refused an unsupported clone target")
        return None
    git_url = _strip_git_target_userinfo(credential_target)
    credentialed_transport = credential_target != git_url
    if gh_path and (credentialed_transport or not owner_designated):
        raise ValueError("a gh sign-in is only for an owner-designated, credential-free URL")
    # A proxy URL holding a password is a credential too: it takes the split path,
    # so no checkout-time filter inherits it (see `_proxy_env_has_credentials`).
    # A gh sign-in takes it as well: only the network step may run the helper.
    isolate_transport = (
        credentialed_transport or bool(gh_path) or _proxy_env_has_credentials(git_url)
    )
    # Where a private-looking failure may go on to the host's gh sign-in.
    gh_repo = (
        _github_https_repo(git_url)
        if owner_designated and not gh_path and not credentialed_transport
        else ""
    )

    async def _retry_with_gh(output: str) -> dict[str, Any] | None:
        """The manifest fetched through gh, or ``None`` when gh does not apply or fails."""
        if not gh_repo or not _private_github_shaped(output):
            return None
        found, cause = await _gh_access(gh_repo)
        if cause:
            logger.debug("manifest fetch through gh refused (%s)", cause)
            return None
        return await _fetch_app_manifest(
            repo,
            branch,
            subdirectory,
            app_name,
            credential_target,
            owner_designated=owner_designated,
            commit=commit,
            allow_remote=allow_remote,
            provenance=provenance,
            gh_path=found,
            wait_on_progress=wait_on_progress,
        )

    # Try persistent clone first (already installed).
    #
    # The persisted clone is keyed on app NAME only, so a registry replacement
    # can leave a checkout of a DIFFERENT repo sitting here under the same
    # name. Its app.json must not stand in for the manifest of the repo we are
    # about to clone: the caller feeds this manifest to the admission gate, and
    # the install that follows discards a stale checkout and re-clones from
    # *git_url* (see _git_clone_or_pull). Trusting the stale copy would admit
    # repo A's manifest and then run repo B's code. So the local copy is only
    # used when the clone's origin still is git_url; otherwise fall through to
    # the throwaway clone of git_url, which always describes what gets cloned.
    if app_name and not commit:
        # A PINNED entry gets no local fast path at all.
        #
        # The persistent checkout is agent-writable, and `app.json` there can be
        # edited without HEAD moving -- so a commit comparison attests where the tree
        # was placed, never what it now holds. This manifest is what the admission and
        # platform gates read, so a local edit bypasses `installMode`/`os`
        # restrictions and gets the tree built server-side. It is the same reason a
        # pinned install never reuses an existing checkout; the rule belongs here too.
        #
        # The cost is a shallow single-commit fetch per pinned listing, which the
        # pinned branch below already performs.
        clone_dir = app_source_dir(app_name)
        manifest_dir = _contained_join(clone_dir, subdirectory)
        local_manifest = manifest_dir / "app.json" if manifest_dir is not None else None
        fresh_enough = await _clone_branch_matches(clone_dir, branch)
        # The file probe and the read share one thread hop, and run before the
        # origin check so a missing manifest still skips that git subprocess.
        local_content: str | None = None
        if local_manifest is not None:
            try:
                local_content = await asyncio.to_thread(_read_manifest_text, local_manifest)
            except (OSError, UnicodeDecodeError):
                local_content = None
        if (
            local_content is not None
            and await _clone_origin_matches(clone_dir, git_url)
            and fresh_enough
        ):
            try:
                local_manifest_data = loads_user_json(local_content)
            except json.JSONDecodeError:
                pass
            else:
                # A local manifest that is not a JSON object is read like an
                # unparseable one: fall through to the fresh clone below.
                if isinstance(local_manifest_data, dict):
                    if provenance is not None:
                        provenance["source"] = "installed"
                    return local_manifest_data

    if not allow_remote:
        return None

    if not _looks_like_git_url(git_url):
        # Not a cloneable URL (e.g. empty or a bare name on a public machine).
        return None
    # SSRF gate: only clone from explicitly-trusted hosts. An untrusted external
    # registry index can list an app repo pointing at an internal address; this
    # listing path clones automatically, so it must not honor such a host.
    # is_clone_host_trusted() loads config from disk (KiroCrewConfig.load), so
    # run it off the event loop to avoid blocking all gateway tasks.
    if not await asyncio.to_thread(is_clone_host_trusted, git_url):
        logger.debug(
            "manifest clone refused for %r: host not in trusted forge/registry set (SSRF gate)",
            _strip_git_target_userinfo(git_url),
        )
        return None

    tmp_root: str | None = None
    try:
        tmp_root = await _mkdtemp_settled("kirocrew-manifest-")
        # Credential posture for the manifest fetch. Default: anonymous+strict
        # (confused-deputy defense — see anonymous_git_env). Same-repo
        # carve-out: when owner_designated is True the clone URL is the
        # owner-configured registry repo itself, so the confused-deputy
        # argument does not apply — use owner credentials + context sandbox.
        # The owner's ssh agent is one of those credentials: the pinned fetch and
        # the plain clone below pass owner_designated as the socket request, and
        # wrap_argv re-judges it against the tier. The credentialed branch is an
        # HTTP fetch and needs no agent. Git LFS downloads nothing before an
        # install: only app.json is read.
        if owner_designated:
            clone_env = minimal_env(GIT_LFS_SKIP_SMUDGE="1")
            sandbox_mode = await asyncio.to_thread(_context_clone_sandbox_mode, git_url)
            _sel_credential_grant("fetch_app_manifest", git_url)
        else:
            clone_env = anonymous_git_env()
            sandbox_mode = "strict"

        if commit:
            # Read the manifest from the pinned tree. `--branch` cannot take a
            # commit id, and on the install path this manifest is what the
            # admission gate inspects -- gating a branch tip while installing a
            # pinned commit would check one tree and install another.
            fetch_log: list[str] = []
            # A NONEXISTENT child, not `tmp_root` itself. `tmp_root` already exists
            # (TemporaryDirectory created it), and `_git_fetch_commit` refuses a
            # destination that exists but is not a checkout -- the guard that stops it
            # from adopting, and later deleting, a directory it did not create. Handing
            # it `tmp_root` made every pinned manifest fetch fail, which left the
            # admission and platform-compatibility gates with no manifest at all.
            fetch_dest = Path(tmp_root) / "pinned"
            checkout_root = fetch_dest
            err = await _git_fetch_commit(
                git_url,
                commit,
                fetch_dest,
                fetch_log,
                credential_target=credential_target,
                clone_env=clone_env,
                sandbox_mode=sandbox_mode,
                forward_ssh_auth_sock=owner_designated,
                gh_path=gh_path,
                index_originated=not owner_designated,
                wait_on_progress=wait_on_progress,
            )
            if err is not None:
                logger.debug(
                    "manifest fetch of pinned commit failed for %s: %s",
                    _strip_git_target_userinfo(git_url),
                    str(err),
                )
                return await _retry_with_gh("\n".join(fetch_log))
        elif isolate_transport:
            # A credentialed `git clone` performs both the network fetch and the
            # checkout in one process. The checkout may launch an inherited filter
            # selected by the fetched `.gitattributes`, which would inherit the
            # one-shot URL rewrite. Split the operations and give only fetch the
            # credential-bearing environment.
            fetch_log = []
            fetch_dest = Path(tmp_root) / "branch"
            checkout_root = fetch_dest
            err = await _git_fetch_branch(
                git_url,
                branch,
                fetch_dest,
                fetch_log,
                credential_target=credential_target,
                clone_env=clone_env,
                sandbox_mode=sandbox_mode,
                gh_path=gh_path,
                index_originated=not owner_designated,
                wait_on_progress=wait_on_progress,
            )
            if err is not None:
                logger.debug(
                    "manifest fetch of branch failed for %s: %s",
                    _strip_git_target_userinfo(git_url),
                    str(err),
                )
                return await _retry_with_gh("\n".join(fetch_log))
        else:
            git_bin = await asyncio.to_thread(_trusted_git)
            if not git_bin:
                return None
            # TRANSFER only (``--no-checkout``): fetch the objects under the
            # isolated transfer env (plus the owner subset when owner-designated);
            # the working tree is populated by a LOCAL checkout under the normal env
            # so filter drivers resolve. No LFS pin on the transfer.
            clone_cmd = [
                git_bin,
                *_HOOKS_NEUTRALIZER_ARGV,
                "clone",
                "--no-checkout",
                *(["--progress"] if wait_on_progress else []),
                "--depth",
                "1",
                "--branch",
                branch,
                "--single-branch",
                git_url,
                tmp_root,
            ]
            forward_applied: list[bool] = []
            sandboxed_cmd, _cleanup = await wrap_argv_async(
                clone_cmd,
                mode=sandbox_mode,
                forward_ssh_auth_sock=owner_designated,
                forward_ssh_auth_sock_out=forward_applied if owner_designated else None,
                _prepare=wrap_argv,
            )
            sandboxed_cmd = cgroup_scope_argv(sandboxed_cmd)  # cgroup DoS ceiling
            # The ssh agent socket is kept and repaired only when the wrap applied
            # the forward (``forward_applied``); an owner-designated fetch also gets
            # the vetted owner-config subset.
            transport_env = await _transfer_env(
                clone_env,
                git_url,
                credential_target,
                owner_designated=owner_designated,
                forward_applied=forward_applied,
            )
            # Owner-designated keeps the real HOME (credential store / .netrc);
            # an index-chosen sibling gets the empty HOME. Config is off either way.
            with transfer_home(owner_designated) as _home_env:
                transport_env = {**transport_env, **_home_env}
                proc = await create_subprocess_limited(
                    *sandboxed_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=(
                        asyncio.subprocess.STDOUT if wait_on_progress else asyncio.subprocess.PIPE
                    ),
                    env=transport_env,
                    start_new_session=platform_compat.IS_POSIX,
                    creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
                )
                if wait_on_progress:
                    try:
                        output = await _communicate_while_progressing(proc, _CLONE_TIMEOUT)
                    except (asyncio.TimeoutError, asyncio.CancelledError):
                        await platform_compat.kill_and_reap(proc)
                        raise
                else:
                    _, output = await _communicate_with_timeout(proc, timeout=_CLONE_TIMEOUT)
            if proc.returncode != 0:
                clone_output = output.decode(errors="replace").strip()
                if provenance is not None and _is_ssh_sign_in_refusal(clone_output):
                    provenance["ssh_sign_in"] = "refused"
                logger.debug(
                    "manifest clone failed for %s: %s",
                    _strip_git_target_userinfo(git_url),
                    _loggable_git_transport_output(
                        clone_output,
                        credentialed=credentialed_transport,
                    ),
                )
                return await _retry_with_gh(clone_output)
            # LOCAL checkout under the normal env so the manifest (and any
            # filter-driven content) materialises.
            co_code, _co_out = await _local_checkout(
                git_bin, git_url, branch, Path(tmp_root), sandbox_mode, clone_env, owner_designated
            )
            if co_code != 0:
                logger.debug("manifest checkout failed for %s", _strip_git_target_userinfo(git_url))
                return None
            checkout_root = Path(tmp_root)
        # Containment is measured from the root the tree actually landed in, which
        # differs by branch: the pinned fetch uses a child of `tmp_root` so it gets a
        # destination it created, the branch clone uses `tmp_root` itself.
        manifest_dir = _contained_join(checkout_root, subdirectory)
        if manifest_dir is None:
            # Untrusted index subdirectory escaped the clone root (absolute,
            # ``..``, or a symlink resolving outside tmp_root) — refuse.
            return None
        content = await asyncio.to_thread(_read_manifest_text, manifest_dir / "app.json")
        if content is None:
            return None
        data = loads_user_json(content)
        return data if isinstance(data, dict) else None
    except (asyncio.TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.debug(
            "Failed to fetch app.json from %s: %s",
            _strip_git_target_userinfo(git_url),
            _loggable_git_transport_output(str(exc), credentialed=credentialed_transport),
        )
        return None
    finally:
        if tmp_root:
            await _rmtree_force_settled(tmp_root)


#: When an anonymous ssh sign-in was last refused, keyed by the destination
#: (``_anonymous_ssh_destination``). Process memory, never the agent-writable data
#: home, so nothing written to disk can hold fetches back. ``refresh_registries``
#: forgets it, and an index naming more destinations than the cap clears it.
_SSH_SIGN_IN_REFUSED: dict[str, float] = {}
_SSH_SIGN_IN_REFUSED_MAX = 1024
_SSH_DESTINATION_MAX_CHARS = 320


def _is_ssh_sign_in_refusal(stderr_text: str) -> bool:
    """Whether *stderr_text* holds ssh's own sign-in refusal as a whole line.

    OpenSSH writes ``<user>@<host>: Permission denied (<methods>).`` on a line of
    its own (an old client leaves out ``<user>@<host>: ``). The phrase anywhere
    else does not count: git echoes the repository path, which an index chooses,
    in its own errors. A line ends at a newline only, as git and ssh end theirs,
    never at another separator ``str.splitlines`` honours.
    """
    for line in stderr_text.lower().split("\n"):
        line = line.strip()
        who, sep, rest = line.partition(": ")
        if sep and "@" in who and not any(ch.isspace() or ch in "'\"()" for ch in who):
            line = rest
        if not line.startswith(_SSH_REFUSAL_PREFIX):
            continue
        methods = line[len(_SSH_REFUSAL_PREFIX) :]
        close = methods.find(")")
        if methods[close + 1 :] in ("", ".") and _ssh_method_list_closes(methods, 0):
            return True
    return False


def _anonymous_ssh_destination(git_url: str) -> str:
    """The ``user@host[:port]`` an ssh fetch of *git_url* signs in to, or ``""``.

    ssh refuses a sign-in before it names a repository, so one refusal holds for
    every app at the destination; an https fetch is refused per repository and
    answers ``""``. So does a URL holding a ``%`` escape, which git decodes into
    the path it echoes and could make read as ssh's own line, and a destination
    too long to keep. A URL holding whitespace, a newline included, is no ssh URL
    (``_git_url_host``).
    """
    target = _strip_git_target_userinfo(git_url).strip()
    if "%" in target or not _is_ssh_git_url(target):
        return ""
    _scheme, sep, rest = target.partition("://")
    if sep:
        destination = rest.split("/", 1)[0]
    else:
        destination = f"{target.rpartition('@')[0]}@{_git_url_host(target)}"
    return destination if len(destination) <= _SSH_DESTINATION_MAX_CHARS else ""


async def _resolve_manifest(entry: dict[str, Any]) -> dict[str, Any]:
    """Merge registry entry with its remote app.json manifest.

    Returns the entry enriched with display fields from app.json.
    Registry fields (name, repo, branch, managed, detectInstalled) take
    precedence; everything else comes from app.json.
    """
    name = entry.get("name", "")
    repo = entry.get("repo", "")
    branch = entry.get("branch", "main")
    subdirectory = entry.get("subdirectory", "")
    git_url = _entry_git_url(entry)

    if not git_url:
        return entry

    # Try cache first — keyed on the entry's full source coordinates, so a
    # row configured for another branch/repo/subdirectory can never answer.
    cached = await asyncio.to_thread(_read_manifest_cache, entry)
    if cached:
        return _merge_manifest(entry, cached)
    # Then the installed checkout's copy, cached apart (see the write below).
    installed = await asyncio.to_thread(_read_installed_manifest_cache, entry)
    if installed:
        return _merge_manifest(entry, installed)

    # The same switch that keeps the catalog documents off the network keeps
    # the listing's clone off it too: a seed row with no cached manifest
    # renders its minimal info, which is exactly the failed-fetch degradation
    # below. The install path (``install.py``) calls ``_fetch_app_manifest``
    # directly and is not gated here -- an install needs the network anyway.
    if official_catalog.store_fetch_skipped():
        logger.info("%s=1 — not fetching app.json for %s", official_catalog.SKIP_FETCH_ENV, name)
        return entry

    # A fetch for these exact source coordinates failed within
    # ``_MANIFEST_NEGATIVE_CACHE_TTL``: skip the remote clone. The local
    # installed clone is still read first, so an app installed since the
    # failure keeps its manifest. The marker shares the success cache's key,
    # so another branch, repository or subdirectory still fetches. Only the
    # listing consults it; the install path calls ``_fetch_app_manifest``
    # directly.
    negative_cached = await asyncio.to_thread(_read_manifest_negative_cache, entry)

    # Fetch from repo
    # Same-repo credential carve-out: if the entry's clone URL matches the
    # owner-configured registry repo, use owner credentials for the manifest
    # fetch (the confused-deputy defense does not apply to the owner's own URL).
    owner_target = await asyncio.to_thread(_owner_designated_repo_target, entry)
    fetch_kwargs: dict[str, Any] = {"allow_remote": False} if negative_cached else {}
    # An anonymous ssh fetch whose destination refused the sign-in within the
    # marker's window cannot succeed: the posture offers no key, and ssh refuses
    # before it names a repository. Skip the remote, still read the installed copy,
    # and write the marker a refused clone writes. Owner-designated fetches carry
    # credentials and never take part, nor does a branch spanning lines: git echoes
    # it in its own errors, where it could spell ssh's line.
    spans_lines = isinstance(branch, str) and "\n" in branch
    destination = "" if owner_target or spans_lines else _anonymous_ssh_destination(git_url)
    refused_at = _SSH_SIGN_IN_REFUSED.get(destination)
    if refused_at is not None and time.monotonic() - refused_at <= _MANIFEST_NEGATIVE_CACHE_TTL:
        fetch_kwargs["allow_remote"] = False
    provenance: dict[str, str] = {}
    manifest = await _fetch_app_manifest(
        repo,
        branch,
        subdirectory,
        app_name=name,
        git_url=owner_target or git_url,
        owner_designated=bool(owner_target),
        provenance=provenance,
        **fetch_kwargs,
    )
    if destination and provenance.get("ssh_sign_in") == "refused":
        if len(_SSH_SIGN_IN_REFUSED) >= _SSH_SIGN_IN_REFUSED_MAX:
            logger.info(
                "store listing forgot %d refused ssh destinations at its cap; "
                "their apps are fetched again",
                len(_SSH_SIGN_IN_REFUSED),
            )
            _SSH_SIGN_IN_REFUSED.clear()
        _SSH_SIGN_IN_REFUSED[destination] = time.monotonic()
    if manifest:
        # The installed checkout's app.json is cached APART from this source's
        # manifest. It names the INSTALLED version, while the source cache is what
        # the listing's ``version``, the update status and the prewarm's warm check
        # read as what the source publishes: stored there, it made an installed app
        # read as current for the cache's life, and kept the owner-tier prewarm, the
        # only credentialed reader of the branch tip, from renewing it. The source
        # cache is read first above, so a tip the prewarm fetched wins.
        writer = (
            _write_installed_manifest_cache
            if provenance.get("source") == "installed"
            else _write_manifest_cache
        )
        await asyncio.to_thread(writer, entry, manifest)
        return _merge_manifest(entry, manifest)

    if negative_cached:
        # The remote was skipped, so nothing new failed: leave the marker's
        # age alone so it still lapses on time.
        return entry

    # No manifest available — return entry as-is (minimal info). The failed
    # fetch attaches NOTHING: the source-scoped cache read above already
    # missed, and there is deliberately no name-only fallback that could
    # attach a manifest cached for another branch or repository.
    # The negative-cache marker stops the next listings from cloning again.
    await asyncio.to_thread(_write_manifest_negative_cache, entry)
    logger.info("Could not fetch app.json for %s — showing minimal info", name)
    return entry


#: Keys a registry index row may contribute to a merged app-store row.
#
# An index row is UNTRUSTED content — an external registry's index is
# user-supplied JSON — so the merge projects these names explicitly instead of
# spreading the row. Spreading shipped every key an index chose to invent
# straight to the browser, which both grew the payload with fields no consumer
# reads and gave an index a channel for keys the client never validated.
#
# Each name here has a reader: ``name`` is identity; ``gitUrl`` / ``repo`` /
# ``branch`` / ``subdirectory`` are the clone coordinates
# (``_entry_git_url``, ``install_from_registry``); ``resources`` selects the
# self-managed install path; ``detectInstalled`` is the pre-install probe;
# ``managed`` is the legacy registry-only flag; ``featured`` is the Discover
# spotlight flag (kept only on non-external rows by ``_apply_trust_fields``);
# ``_registry`` is the server-attached source tag; ``_index_author`` is the
# author snapshot ``_apply_trust_fields`` consumes for the verified mark.
#
# Display fields are deliberately ABSENT: they come from the fetched
# ``app.json`` below, so an index cannot publish display copy for an app whose
# manifest says otherwise. The one exception is ``version`` on an external row,
# which the index may RAISE after this merge (``_append_external_registry_apps``)
# because an installed app's manifest is read from its own installed checkout.
# Install-status and trust fields are also absent —
# ``_enrich_with_install_status`` and ``_apply_trust_fields`` run after this
# and stamp them server-side.

_REGISTRY_ROW_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "gitUrl",
        "repo",
        "branch",
        # `_catalog` must survive the merge or the row goes back through the
        # per-app manifest clone it exists to make unnecessary.
        #
        # `commit` survives for data fidelity only, NOT as an authorization: this
        # projection also builds rows from an external registry's index, so the
        # value here is index-controlled. `install_from_registry` reads the pin only
        # for `_is_catalog_row`, which no index row can satisfy.
        "commit",
        "_catalog",
        "subdirectory",
        "resources",
        "detectInstalled",
        "managed",
        "featured",
        # GitHub star count baked into the row by the publisher (git-type
        # third-party apps only). Reader: the frontend App Store list/detail
        # display. Display-only — ``_apply_trust_fields`` sanitizes it to a
        # non-negative int on EVERY row (the allowlist is not the only exit:
        # a failed manifest fetch passes the row through unchanged).
        "stargazersCount",
        # Publisher-baked last-update time (git-type catalog rows), display
        # ordering only. ``_apply_trust_fields`` shape-checks it on every row.
        "updatedAt",
        "_registry",
        "_index_author",
    }
)


def _merge_manifest(entry: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    """Merge app.json fields into a registry entry.

    Registry-only fields (``_REGISTRY_ROW_KEYS``) are preserved from the entry.
    Everything else comes from app.json, with the blob proxy URL pattern
    applied to image paths -- each joined under the entry's ``subdirectory``
    first (:func:`_store_asset_path`), the directory the manifest was read from.
    """
    raw_repo = entry.get("repo", "")
    repo = _strip_git_target_userinfo(raw_repo) if isinstance(raw_repo, str) else ""
    result = {k: v for k, v in entry.items() if k in _REGISTRY_ROW_KEYS}
    if isinstance(result.get("repo"), str):
        result["repo"] = _strip_git_target_userinfo(result["repo"])
    subdirectory = entry.get("subdirectory", "")
    # Imported here so the registry facade's star import gains no name.
    from urllib.parse import urlencode

    def _blob_url(asset_path: str) -> str:
        # Encoded, so an art name holding `&`, `#`, `+` or `%` reaches the route as
        # written. `/` and `:` stay bare: both are legal in a query and keep a path
        # or a repository URL readable. A name that is not valid text (a lone
        # surrogate) is replaced rather than raised, so the rest of the row lists.
        query = {"repo": repo, "path": _store_asset_path(subdirectory, asset_path)}
        return "/api/apps/blob?" + urlencode(query, safe="/:", errors="replace")

    # Top-level display fields from app.json
    for key in (
        "displayName",
        "description",
        "version",
        "author",
        "tags",
        "highlights",
        "useCases",
        "configuration",
        "license",
        "minKiroCrewVersion",
    ):
        if key in manifest:
            result[key] = manifest[key]

    # Runtime fields go under "manifest" — matches the installed app
    # data structure so the frontend can always read app.manifest.*
    manifest_fields: dict[str, Any] = {}
    for key in (
        "agents",
        "skills",
        "crons",
        "mcpServers",
        "permissions",
        "setup",
        "ui",
        "openCommand",
        # The trust prompt lists the desktop windows an app declares before the
        # user installs it, so a registry row must carry the declaration.
        "desktop",
    ):
        if key in manifest:
            manifest_fields[key] = manifest[key]
    # Listing copy per locale, parsed exactly as an install parses it: the block
    # is untrusted, so a malformed locale is dropped here too. Imported here so
    # the registry facade's star import gains no name.
    from kiro_crew.apps.manifest_sections import L10nConfig

    l10n = L10nConfig.from_value(manifest.get("l10n")).to_dict()
    if l10n:
        manifest_fields["l10n"] = l10n
    if manifest_fields:
        result["manifest"] = manifest_fields
    # Whether the listing shows its release notes after it updates, for the
    # Permissions card a listing draws before install. A host field, so the
    # untrusted ``contributes`` block itself is never copied onto the row.
    from kiro_crew.apps.release_notes import registry_release_notes_row

    result.update(registry_release_notes_row(manifest))

    # Platform config from app.json
    if "platform" in manifest:
        result["platform"] = manifest["platform"]

    # Store-page links, checked here because this manifest is untrusted content.
    if "links" in manifest:
        links = sanitize_links(manifest["links"], app_name=str(entry.get("name", "")))
        if links:
            result["links"] = links

    # Icon — convert a manifest-relative path to a blob proxy URL, joined under
    # the entry's ``subdirectory`` (the directory app.json was read from) so the
    # blob path names the file where it actually lives in the repo.
    #
    # Only ``iconPath`` (repo-relative) is honoured, never a manifest-declared
    # ``iconUrl``: an index-fetched manifest is untrusted content, and copying an
    # absolute URL out of it would let a third party point the store's <img> at
    # any host it likes. Rewriting a repo-relative path keeps every icon fetch
    # on our own proxy, which enforces the extension allowlist and the
    # trusted-host gate.
    icon_path = manifest.get("iconPath", "")
    if icon_path and repo:
        result["iconUrl"] = _blob_url(icon_path)
    # Dark-appearance variant. Raster icons have fixed bytes, so an app that
    # must read well on both backgrounds ships two files; first-party
    # ``/app-assets/`` SVGs are inlined and repaint from theme tokens instead.
    icon_path_dark = manifest.get("iconPathDark", "")
    if icon_path_dark and repo:
        result["iconUrlDark"] = _blob_url(icon_path_dark)
    # Lucide fallback icon from manifest extra fields
    if manifest.get("icon"):
        result["icon"] = manifest["icon"]

    # Screenshots — convert repo-relative paths to blob proxy URLs
    screenshots = manifest.get("screenshots", [])
    if screenshots and repo:
        result["screenshots"] = [_blob_url(p) for p in screenshots]

    # Screenshots dark — convert repo-relative paths to blob proxy URLs
    screenshots_dark = manifest.get("screenshotsDark", [])
    if screenshots_dark and repo:
        result["screenshotsDark"] = [_blob_url(p) for p in screenshots_dark]

    # Hero images — convert repo-relative paths to blob proxy URLs
    hero = manifest.get("heroImage", "")
    if hero and repo:
        result["heroImage"] = _blob_url(hero)
    hero_dark = manifest.get("heroImageDark", "")
    if hero_dark and repo:
        result["heroImageDark"] = _blob_url(hero_dark)
    # Detail-page hero images (wide banner ratio) — convert repo-relative paths
    # to blob proxy URLs. The detail page prefers these over the (near-square)
    # Browse-card hero so the wide banner isn't cropped.
    hero_detail = manifest.get("heroImageDetail", "")
    if hero_detail and repo:
        result["heroImageDetail"] = _blob_url(hero_detail)
    hero_detail_dark = manifest.get("heroImageDetailDark", "")
    if hero_detail_dark and repo:
        result["heroImageDetailDark"] = _blob_url(hero_detail_dark)

    return result
