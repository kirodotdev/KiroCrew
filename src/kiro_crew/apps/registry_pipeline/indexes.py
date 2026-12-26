"""External registry indexes: fetch, the configured-branch rule, cache, load.

An index is a shallow clone of the registry repository, parsed from
``app-registry.json`` or synthesized from ``apps/*/app.json``. Fetch-then-swap keeps
a stale cache serving when a refresh fails. ``_owner_tier_confirmed`` is the one
install-time decision that re-reads an index fresh instead of trusting its cache.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps.registry_pipeline import _FACADE, _facade
from kiro_crew.apps.registry_pipeline.caches import (
    _clear_external_registry_failure,
    _credential_free_external_registry_entries,
    _external_registry_cache_identity,
    _read_external_registry_cache,
    _read_external_registry_failure,
    _remove_legacy_credential_registry_cache,
    _remove_legacy_name_keyed_registry_cache,
    _write_external_registry_cache,
    _write_external_registry_failure,
)
from kiro_crew.apps.registry_pipeline.checkout import (
    _CLONE_TIMEOUT,
    _HOOKS_NEUTRALIZER_ARGV,
    _git_fetch_branch,
    _local_checkout,
    _mkdtemp_settled,
    _rmtree_force_settled,
    _transfer_env,
    _trusted_git,
)
from kiro_crew.apps.registry_pipeline.gh_credential import (
    _gh_access,
    _github_https_repo,
    _private_github_shaped,
)
from kiro_crew.apps.registry_pipeline.git_targets import (
    _FETCH_CAUSE_AUTH,
    _FETCH_CAUSE_OTHER,
    _FETCH_CAUSE_TIMEOUT,
    _GIT_FAILURE_CLASS_LABELS,
    _classify_registry_fetch_failure,
    _entry_git_url,
    _git_target_is_unsupported,
    _loggable_git_transport_output,
    _looks_like_git_url,
    _public_registry_name,
    _redact_url_userinfo,
    _same_git_target,
    _strip_git_target_userinfo,
)
from kiro_crew.apps.registry_pipeline.process_wait import _communicate_with_timeout
from kiro_crew.apps.registry_pipeline.sources import (
    _TRUST_OWNER,
    _context_clone_sandbox_mode,
    _effective_registries,
    _install_coordinates,
    _registry_trust_tier_of,
    _sel_credential_decision,
    _sel_fn,
)
from kiro_crew.apps.registry_pipeline.store_art import (
    _SAFE_BRANCH_RE,
    _prewarm_owner_tier_store_assets,
)
from kiro_crew.apps.registry_pipeline.subprocess_env import (
    _proxy_env_has_credentials,
    minimal_env,
    transfer_home,
)
from kiro_crew.sandbox import (
    cgroup_scope_argv,
    create_subprocess_limited,
    wrap_argv,
    wrap_argv_async,
)

logger = logging.getLogger(_FACADE)


async def _owner_tier_confirmed(entry: dict[str, Any]) -> bool:
    """True when an ``owner``-tier registry FRESHLY confirms *entry*'s clone URL.

    The credential escalation an organisation-wide registry needs cannot come from
    :func:`_is_owner_designated_repo`: that compares against the index URL itself,
    and a real catalog's apps live in other repos. But it also cannot simply
    believe the row, because the row reaching this point was read from
    ``_read_external_registry_cache`` — **agent-writable** content, as
    :func:`_resolve_registry_row` says of the same file when it refuses to resolve
    an install from it. Trusting the tier on a cached row would let anything able
    to write that cache name an arbitrary repo on the operator's own forge and
    have it cloned with the gateway's git identity: the confused-deputy read the
    anonymous posture exists to prevent, merely relocated from the index to its
    cache.

    So the tier is honoured only after a FRESH fetch of that registry's index
    confirms an entry whose clone URL is **byte-identical** to this one's. That
    mirrors the official catalog, whose install coordinates likewise never come
    from a cache. Consequences, all deliberate:

    - **Install only.** Callers are the explicit per-app install action. The
      automatic browse/refresh clones keep the credential-free posture, per
      :func:`anonymous_git_env`'s contract — they are not gated by any owner
      action, and a network round trip per listed row would be the wrong cost
      anyway. The ONE browse-time exception shares this function's authority
      rather than weakening it: ``store_art._prewarm_owner_tier_store_assets``
      runs on the rows a fresh index fetch just returned, in the same call, so it
      needs no re-fetch — the fresh index IS its input, never the cache.
    - **Fail closed, never fall back.** An unreachable index, a parse failure, a
      missing entry, or a URL that does not match exactly all return ``False``,
      which leaves the anonymous posture in place. The cost is availability on a
      path that already needs the network to clone.
    - **The fresh index is authority for the URL only.** It cannot promote the
      tier (that is read from operator/edition config) and it cannot widen the
      host set (``is_clone_host_trusted`` still gates the clone).
    - **Every install coordinate must match, not just the URL.** ``branch`` and
      ``subdirectory`` reach the clone from the same cached row, and
      :func:`_apply_configured_branch` forces the configured branch only onto
      **same-repo** entries — an owner-tier registry's apps are cross-repo by
      definition, so their branch declaration survives from the cache. Matching
      the URL alone would leave a poisoned row free to keep the curated URL and
      swap the ref, or point ``subdirectory`` at another app's directory in the
      same repo, and have either cloned with credentials and its setup script
      run. So the fresh row must agree on name, URL, branch AND subdirectory.
    """
    registry_name = entry.get("_registry")
    if not registry_name:
        return False

    effective_url = _entry_git_url(entry)
    if not effective_url:
        return False

    registry_name = str(registry_name)
    # Resolve trust AND the fresh-index coordinates from ONE immutable snapshot.
    # config.json and the index cache are both agent-writable, so resolving the
    # tier from one load (a bare `_registry_trust_tier(name)`) and the fetch
    # coordinates from a second, independent `_effective_registries()` load left a
    # window: a row could be swapped between the two reads, the tier passing on row
    # A while the fresh fetch ran against row B's coordinates and B's index
    # confirmed — B getting owner credentials it was never granted. Loading the
    # snapshot once and reading both the tier and the repo/branch off the SAME row
    # object closes that window.
    snapshot = await asyncio.to_thread(_effective_registries)
    reg = None
    for candidate in snapshot:
        if _public_registry_name(candidate) == registry_name:
            reg = candidate
            break
    if reg is None:
        return False

    if await asyncio.to_thread(_registry_trust_tier_of, reg) != _TRUST_OWNER:
        return False

    try:
        fresh = await _fetch_external_registry_index(reg.repo, reg.branch)
    except Exception:
        logger.warning(
            "owner-tier confirmation failed for %r; keeping the credential-free posture",
            _strip_git_target_userinfo(registry_name),
            exc_info=True,
        )
        _sel_credential_decision(
            "install_from_registry_owner_tier",
            effective_url,
            granted=False,
            reason="index_unreadable",
        )
        return False
    if not fresh:
        logger.info(
            "owner-tier registry %r could not be re-read; keeping the credential-free posture",
            _strip_git_target_userinfo(registry_name),
        )
        _sel_credential_decision(
            "install_from_registry_owner_tier",
            effective_url,
            granted=False,
            reason="index_unavailable",
        )
        return False

    fresh_rows = [row for row in fresh if isinstance(row, dict)]
    # Normalise the fresh rows the same way a cached row was normalised, so the
    # comparison is like-for-like rather than a branch-override artefact.
    _apply_configured_branch(fresh_rows, reg)

    wanted = _install_coordinates(entry)
    for row in fresh_rows:
        if _install_coordinates(row) == wanted:
            return True

    logger.warning(
        "owner-tier registry %r does not currently list app %r at %s (branch %r, subdir %r) — "
        "refusing the credential escalation",
        _strip_git_target_userinfo(registry_name),
        wanted[0],
        _redact_url_userinfo(wanted[1]),
        wanted[2],
        wanted[3],
    )
    # The load-bearing audit record: the local row claimed coordinates the
    # registry's own current index does not list, which is what a poisoned cache
    # looks like from here.
    _sel_credential_decision(
        "install_from_registry_owner_tier",
        wanted[1],
        granted=False,
        reason="coordinates_not_in_fresh_index",
    )
    return False


# Why the latest index fetch of each registry failed, one of
# ``_REGISTRY_FETCH_CAUSES``, keyed by (public repo, branch); a fetch that
# succeeded leaves no entry. The fetch keeps returning ``None`` on failure
# (callers and tests depend on that shape), so the cause travels beside it for
# the caller to write into the failed-fetch marker and for the refresh to report.
_FETCH_FAILURE_CAUSES: dict[tuple[str, str], str] = {}


def _registry_fetch_failure(repo: str, branch: str) -> str:
    """Why the latest fetch of *repo*@*branch* failed, or ``""`` when none is recorded."""
    return _FETCH_FAILURE_CAUSES.get((_strip_git_target_userinfo(repo), branch), "")


def _load_index_entries_sync(
    clone_path: Path, repo: str, branch: str
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Read the clone's index and scan its ``apps/`` tree — both blocking.

    Return ``(index_entries, fallback_entries)``: the object entries of a
    well-formed ``app-registry.json`` (``None`` when the file is absent,
    unreadable or not a JSON list), and the ``apps/*/app.json`` fallback rows
    (empty when the clone has none). The index probe governs which of the two
    answers the caller reads — an EMPTY index list is a valid index result,
    never a trigger to scan the fallback.

    Blocking: every probe and read here is a filesystem call, so the caller
    runs this in one ``asyncio.to_thread`` hop rather than probing on the event
    loop. Read and decode errors propagate to the fetch's own handler.
    """
    index_path = clone_path / "app-registry.json"
    if index_path.is_file():
        try:
            data = json.loads(index_path.read_text("utf-8"))
            if isinstance(data, list):
                # Keep only well-formed object entries — a malformed index
                # item (e.g. a bare string) must never reach normalization.
                return [item for item in data if isinstance(item, dict)], []
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            pass

    entries: list[dict[str, Any]] = []
    apps_dir = clone_path / "apps"
    if apps_dir.is_dir():
        for app_dir in sorted(apps_dir.iterdir()):
            if not app_dir.is_dir():
                continue
            if not (app_dir / "app.json").is_file():
                continue
            app_name = app_dir.name
            if not app_name or app_name in (".", ".."):
                continue
            entries.append(
                {
                    "name": app_name,
                    "repo": repo,
                    "branch": branch,
                    "subdirectory": f"apps/{app_name}",
                }
            )
    return None, entries


async def _fetch_external_registry_index(
    repo: str,
    branch: str,
    *,
    gh_path: str = "",
) -> list[dict[str, Any]] | None:
    """Fetch app-registry.json from an external repo via a shallow git clone.

    Every failure records its cause for :func:`_registry_fetch_failure`; any
    later fetch of the same registry clears the record first.

    *repo* is a git-cloneable URL (https/ssh/git/scp-style).  The repo is
    shallow-cloned into a throwaway temp directory.  If it contains an
    ``app-registry.json`` index, that is parsed and returned.  Otherwise the
    clone is scanned for ``apps/*/app.json`` and a synthetic index is built.

    Returns None on any failure (unreachable repo, invalid input, etc.) so a
    misconfigured external registry never crashes the listing path.

    Security controls:
    - Input validation: branch is regex-validated; only cloneable URLs accepted.
    - OS-level sandbox: wrap_argv with a trusted-host-gated mode
      (_clone_sandbox_mode). An SSH/scp remote on a well-known public forge or a
      user-configured registry host clones in "standard" mode (~/.ssh exposed so
      git can offer the owner's keys); any other remote stays "strict" (~/.ssh
      hidden) so a typo'd/hostile host is never offered the owner's SSH keys.
      https remotes never need ~/.ssh and always stay strict. Both modes unshare
      the user/mount namespaces and hide sensitive config dirs (.gnupg,
      .config/gcloud, ...).
    - Timeout + kill: _communicate_with_timeout() kills on timeout.
    - Read-only: only ``git clone`` (no write operations to the remote).
    - SEL audit (best-effort): start/outcome events logged when SEL is present.

    A private ``https://github.com/<owner>/<repo>`` index: when the clone fails the
    way a private repository fails (:func:`_private_github_shaped`), the host's
    ``gh`` is checked (:func:`_gh_access`) and the fetch runs once more with
    *gh_path*, through the split fetch whose network step alone signs in. When
    ``gh`` cannot read it, the recorded cause is the ``gh_*`` one. A URL with
    embedded credentials never reaches ``gh``; a credential-bearing proxy keeps
    the retry on the split path.
    """
    failure_key = (_strip_git_target_userinfo(repo), branch)
    _FETCH_FAILURE_CAUSES.pop(failure_key, None)

    def _failed(cause: str) -> list[dict[str, Any]] | None:
        """Record *cause* and give the fetch's failure answer, ``None``."""
        _FETCH_FAILURE_CAUSES[failure_key] = cause
        return None

    # Input validation — reject values that could be used for command injection.
    if not _looks_like_git_url(repo):
        logger.warning("Rejecting non-cloneable external registry repo")
        return _failed(_FETCH_CAUSE_OTHER)
    if not _SAFE_BRANCH_RE.match(branch) or ".." in branch:
        logger.warning("Rejecting invalid branch name: %r", branch)
        return _failed(_FETCH_CAUSE_OTHER)

    if _git_target_is_unsupported(repo):
        logger.warning("external registry fetch refused an unsupported clone target")
        return _failed(_FETCH_CAUSE_OTHER)
    credential_target = repo
    git_url = _strip_git_target_userinfo(credential_target)
    credentialed_transport = credential_target != git_url
    if gh_path and credentialed_transport:
        raise ValueError("a gh sign-in is only for a credential-free registry URL")
    # A proxy URL holding a password is a credential too: it takes the split path,
    # so no checkout-time filter inherits it (see `_proxy_env_has_credentials`).
    # A gh sign-in takes it as well: only the network step may run the helper.
    isolate_transport = (
        credentialed_transport or bool(gh_path) or _proxy_env_has_credentials(git_url)
    )

    async def _retry_with_gh(output: str, cause: str) -> list[dict[str, Any]] | None:
        """Retry an eligible private source once, otherwise record the failure."""
        if not credentialed_transport and not gh_path:
            github_repo = _github_https_repo(git_url)
            if github_repo and _private_github_shaped(output):
                found_gh, gh_cause = await _gh_access(github_repo)
                if gh_cause:
                    return _failed(gh_cause)
                return await _fetch_external_registry_index(repo, branch, gh_path=found_gh)
        return _failed(cause)

    # SEL audit: log external subprocess invocation for traceability (best-effort).
    def _sel_outcome(outcome: str) -> None:
        if _sel_fn is None:
            return
        try:
            _sel_fn().log_api_access(
                caller="registry",
                operation="fetch_external_registry",
                outcome=outcome,
                resources=(f"repo={_strip_git_target_userinfo(repo)} branch={branch}"),
            )
        except Exception as exc:
            logger.debug("SEL audit log failed for fetch_external_registry: %s", exc)

    _sel_outcome("started")

    tmp_root: str | None = None
    try:
        tmp_root = await _mkdtemp_settled("kirocrew-registry-")
        clone_path = Path(tmp_root)
        if isolate_transport:
            # See `_git_fetch_branch`: a combined credentialed clone would let
            # checkout-time filters inherit the one-shot credential mapping.
            clone_path /= "branch"
            fetch_log: list[str] = []
            err = await _git_fetch_branch(
                git_url,
                branch,
                clone_path,
                fetch_log,
                credential_target=credential_target,
                clone_env=minimal_env(GIT_LFS_SKIP_SMUDGE="1"),
                sandbox_mode=await asyncio.to_thread(_context_clone_sandbox_mode, git_url),
                gh_path=gh_path,
                index_originated=False,
            )
            if err is not None:
                _sel_outcome("failed")
                fetch_text = "\n".join(fetch_log)
                # The credentialed fetch already replaced git's output with a fixed
                # label, which the classifier and this lookup both match.
                cause = _classify_registry_fetch_failure(fetch_text)
                failure_class = next(
                    (label for _, label in _GIT_FAILURE_CLASS_LABELS if label in fetch_text), ""
                )
                # A credentialed remote's output is never logged, only a fixed label.
                logger.warning(
                    "external registry clone failed: %s",
                    (
                        "git refused the sign-in"
                        if cause == _FETCH_CAUSE_AUTH
                        else failure_class or "unclassified git failure"
                    ),
                )
                return await _retry_with_gh(fetch_text, cause)
        else:
            git_bin = await asyncio.to_thread(_trusted_git)
            if not git_bin:
                _sel_outcome("failed")
                return _failed(_FETCH_CAUSE_OTHER)
            clone_cmd = [
                git_bin,
                *_HOOKS_NEUTRALIZER_ARGV,
                "clone",
                "--no-checkout",
                "--depth",
                "1",
                "--branch",
                branch,
                "--single-branch",
                "--",
                git_url,
                tmp_root,
            ]
            # An owner-configured registry row, never an index entry: ask for the
            # ssh-agent socket and let wrap_argv re-judge it against the tier. The
            # environment below takes the forward the wrap reports, not this request.
            mode = await asyncio.to_thread(_context_clone_sandbox_mode, git_url)
            forward_applied: list[bool] = []
            sandboxed_cmd, _ = await wrap_argv_async(
                clone_cmd,
                mode=mode,
                forward_ssh_auth_sock=True,
                forward_ssh_auth_sock_out=forward_applied,
                _prepare=wrap_argv,
            )
            sandboxed_cmd = cgroup_scope_argv(sandboxed_cmd)  # cgroup DoS ceiling
            # TRANSFER only (``--no-checkout``) under the isolated transfer env plus
            # the owner subset (the owner configured this registry URL). The ssh
            # agent socket is kept and repaired only when the wrap applied the
            # forward (``forward_applied``). The LOCAL checkout below runs under the
            # normal env.
            process_env = await _transfer_env(
                minimal_env(),
                git_url,
                git_url,
                owner_designated=True,
                forward_applied=forward_applied,
            )
            # The owner configured this registry URL, so the transfer is
            # owner-designated: keep the real HOME (its credential store / .netrc
            # still work), with global and system config off via _git_network_env.
            with transfer_home(owner_designated=True) as _home_env:
                process_env = {**process_env, **_home_env}
                proc = await create_subprocess_limited(
                    *sandboxed_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=process_env,
                    start_new_session=platform_compat.IS_POSIX,
                    creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
                )
                _, stderr = await _communicate_with_timeout(proc, timeout=_CLONE_TIMEOUT)
            if proc.returncode != 0:
                text = stderr.decode(errors="replace")
                tail = _loggable_git_transport_output(text, credentialed=False)[-400:]
                # When ssh fails silently the tail is only git's generic fatal
                # line, so the exit code is logged beside it.
                logger.warning(
                    "external registry clone failed (git exit %s): %r", proc.returncode, tail
                )
                _sel_outcome("failed")
                return await _retry_with_gh(text, _classify_registry_fetch_failure(text))
            # LOCAL checkout under the normal env so the index tree materialises.
            # Git LFS downloads nothing: the listing reads only JSON.
            env = minimal_env(GIT_LFS_SKIP_SMUDGE="1")
            co_code, _co_out = await _local_checkout(
                git_bin, git_url, branch, Path(tmp_root), mode, env, True
            )
            if co_code != 0:
                _sel_outcome("failed")
                return _failed(_FETCH_CAUSE_OTHER)

        # Prefer an explicit app-registry.json index, then the apps/*/app.json
        # fallback. Both walk the clone's disk, so they run in ONE
        # asyncio.to_thread hop: a slow or network clone root stalls this
        # fetch's worker thread, not every session's turn on the loop.
        index_entries, fallback_entries = await asyncio.to_thread(
            _load_index_entries_sync, clone_path, repo, branch
        )
        if index_entries is not None:
            _sel_outcome("success")
            return _credential_free_external_registry_entries(index_entries)
        if not fallback_entries:
            _sel_outcome("failed")
            return _failed(_FETCH_CAUSE_OTHER)
        _sel_outcome("success")
        return _credential_free_external_registry_entries(fallback_entries)

    # First: on Python 3.11 and later ``asyncio.TimeoutError`` is an ``OSError``.
    except asyncio.TimeoutError:
        logger.debug("Fetching an external registry timed out")
        _sel_outcome("failed")
        return _failed(_FETCH_CAUSE_TIMEOUT)
    except OSError:
        logger.debug("Failed to fetch external registry")
        _sel_outcome("failed")
        return _failed(_FETCH_CAUSE_OTHER)
    finally:
        if tmp_root:
            await _rmtree_force_settled(tmp_root)


def _apply_configured_branch(entries: list[dict[str, Any]], reg, *, warn: bool = False) -> None:
    """Force the operator-configured registry branch onto same-repo entries.

    The registry index is cloned and parsed from exactly ``reg.branch``, so a
    same-repo entry declaring a different branch describes a state that does
    not exist on the ref the operator asked for (e.g. a pre-merge entry
    declaring ``main``); honouring it makes install clone a ref where the
    app's subdirectory is missing. The declared value is index-controlled
    (untrusted) content, while ``reg.branch`` already passed the branch regex
    gate before the fetch, so the override also narrows what a registry index
    can make the installer clone.

    A cross-repo entry — one whose effective clone URL differs from the
    configured registry repo — keeps its declaration: its branch names a ref
    in ANOTHER repository, about which ``reg.branch`` carries no information.
    The comparison is byte-identical string equality, matching the
    owner-designated carve-out semantics (no normalization, no host-level
    matching). A cross-repo entry with no usable declared branch still
    inherits ``reg.branch`` (an explicit JSON ``null`` counts as absent, so
    ``None`` can never flow to the clone coordinates).

    Runs at fetch finalisation AND on every cache read that feeds a branch
    consumer, so a cache written before the registry's branch config changed
    (or by a version that honoured per-app declarations) cannot keep an
    overridden branch alive until the next refresh. ``warn`` is set only on
    the fetch path so a divergent declaration is logged once per refresh
    rather than on every lookup.
    """
    for entry in entries:
        declared_branch = entry.get("branch")
        if _same_git_target(_entry_git_url(entry), reg.repo):
            if warn and declared_branch is not None and declared_branch != reg.branch:
                logger.warning(
                    "External registry %s entry %r declares branch %r; using the "
                    "configured registry branch %r",
                    _public_registry_name(reg),
                    entry.get("name"),
                    declared_branch,
                    reg.branch,
                )
            entry["branch"] = reg.branch
        elif not declared_branch:
            entry["branch"] = reg.branch


async def _fetch_and_cache_external_registry(reg) -> list[dict[str, Any]] | None:
    """Fetch a registry's index, normalize entries, and write the cache.

    Returns the fresh entries on success (cache overwritten), or ``None`` on a
    fetch failure — in which case the caller decides whether to fall back to a
    stale cache. Because the cache is only overwritten on success, a transient
    forge/network failure leaves the prior (stale) cache intact ("stale >
    missing"): this is the fetch-then-swap contract the refresh path relies on.

    Every call fetches, and its outcome sets or clears the registry's
    failed-fetch marker (``_EXTERNAL_REGISTRY_FAILURE_TTL``), which a failure
    writes with its cause. Only the listing's ``_load_external_registries`` is
    held back by that marker, so a refresh never is; the dashboard reads the
    cause off it (``_external_registry_fetch_status``).
    """
    # An unnamed legacy registry used its raw URL as the old cache identity,
    # which exposed HTTP userinfo in the filename. Remove that exact artifact
    # even when this is a fresh fetch with no preceding cache read — and the
    # pre-identity name-keyed caches with it (both filename forms), so a
    # credential-bearing artifact is reclaimed even when the fetch below
    # fails. No reader derives any of these paths any more.
    _remove_legacy_credential_registry_cache(reg.repo)
    _remove_legacy_name_keyed_registry_cache(reg)
    public_registry_repo = _strip_git_target_userinfo(reg.repo)
    name = _public_registry_name(reg)
    cache_identity = _external_registry_cache_identity(reg)
    entries = await _fetch_external_registry_index(reg.repo, reg.branch)
    if entries is None:
        cause = _registry_fetch_failure(reg.repo, reg.branch) or _FETCH_CAUSE_OTHER
        await asyncio.to_thread(_write_external_registry_failure, cache_identity, cause)
        return None
    # Defensively drop malformed (non-dict) index items before normalization:
    # a configured repo can return a valid JSON array containing a non-object
    # (e.g. ``["oops"]``), and ``entry.setdefault(...)`` on a str would raise
    # AttributeError — which, on the refresh path, escapes as an HTTP 500.
    entries = _credential_free_external_registry_entries(
        [e for e in entries if isinstance(e, dict)]
    )
    # Path-safety gate: an external registry index is untrusted input, so every
    # entry passes the name and subdirectory gates BEFORE it is cached or listed.
    # The gates live in the facade (see ``registry._admit_fetched_index_entries``),
    # reached at call time.
    admitted: list[dict[str, Any]] = _facade()._admit_fetched_index_entries(entries, name)
    entries = admitted
    # Ensure each entry has gitUrl/repo set (for install_from_registry), then
    # apply the operator-configured branch policy (see _apply_configured_branch:
    # same-repo entries get reg.branch forced with a divergence warning;
    # cross-repo entries keep their declaration).
    for entry in entries:
        entry.setdefault("gitUrl", public_registry_repo)
        entry.setdefault("repo", public_registry_repo)
        entry["_registry"] = name
    _apply_configured_branch(entries, reg, warn=True)
    await asyncio.to_thread(_write_external_registry_cache, cache_identity, entries)
    await asyncio.to_thread(_clear_external_registry_failure, cache_identity)
    return entries


async def _load_external_registries() -> list[dict[str, Any]]:
    """Load app entries from all configured external registries.

    Reads the ``registries`` config field and fetches each repo's index.
    Results are cached for 1 hour. Each entry is tagged with its registry
    source for UI grouping. Before this returns, a freshly fetched index is
    handed to the owner-tier store-art prewarm and to ``installed_app_tips``,
    which reads the branch tips of the apps installed from an index-tier
    registry's versionless rows.
    """
    registries = await asyncio.to_thread(_effective_registries)
    if not registries:
        return []

    all_entries: list[dict[str, Any]] = []
    # Registries whose index was FRESHLY fetched in this load, with the in-memory
    # rows that fetch returned. Their store art is prewarmed AFTER the gather
    # below settles, not inside ``_load_one``: the prewarm's provenance gate reads
    # every sibling registry's cache, and the siblings are fetched concurrently,
    # so a prewarm run inside the per-registry load would find the siblings'
    # caches still unwritten on a first load and skip every row as ambiguous.
    # After the gather each fresh sibling has written its cache. The rows handed
    # over are still the fresh in-memory lists -- a cache hit never reaches this
    # list, so a poisoned cache row can never reach the prewarm.
    fresh: list[tuple[Any, list[dict[str, Any]]]] = []

    async def _load_one(reg) -> list[dict[str, Any]]:
        cache_name = _external_registry_cache_identity(reg)
        public_name = _public_registry_name(reg)

        # Try cache first
        cached = await asyncio.to_thread(_read_external_registry_cache, cache_name)
        if cached is not None:
            for entry in cached:
                entry["_registry"] = public_name
            # Repair caches written before a branch-config change (or by a
            # version that honoured per-app declarations) — see helper.
            _apply_configured_branch(cached, reg)
            return cached

        # Fetch from repo (writes the cache on success), unless the last fetch
        # failed within the failure window: then go straight to the stale copy
        # instead of paying for a clone that is likely to fail the same way.
        failed_recently = await asyncio.to_thread(_read_external_registry_failure, cache_name)
        if not failed_recently:
            entries = await _fetch_and_cache_external_registry(reg)
            if entries is not None:
                fresh.append((reg, entries))
                return entries

        # Fall back to stale cache (stale > missing)
        stale = await asyncio.to_thread(
            _read_external_registry_cache,
            cache_name,
            ignore_ttl=True,
        )
        if stale is not None:
            for entry in stale:
                entry["_registry"] = public_name
            _apply_configured_branch(stale, reg)
            return stale
        logger.warning(
            "Failed to load external registry %s from %s",
            public_name,
            _strip_git_target_userinfo(reg.repo),
        )
        return []

    results = await asyncio.gather(
        *[_load_one(reg) for reg in registries],
        return_exceptions=True,
    )
    for reg, result in zip(registries, results, strict=True):
        if isinstance(result, list):
            all_entries.extend(result)
        elif isinstance(result, Exception):
            logger.warning(
                "External registry load failed: %s",
                _loggable_git_transport_output(
                    str(result),
                    credentialed=_strip_git_target_userinfo(reg.repo) != reg.repo,
                ),
            )

    if fresh:
        from kiro_crew.apps.installed_app_tips import refresh_installed_tips

        # Two bounded batches per fresh registry, all run together so the
        # listing waits for the slower of them (the prewarm at most its listing
        # wait), however many registries were fresh: the owner-tier
        # prewarm, and for an index-tier registry, which has no prewarm, the
        # branch tips of the apps installed from its versionless rows. Each
        # returns at once for the other tier. The tips finish before the caller
        # resolves the rows, so a tip read here is what the row's ``version``
        # and ``update_status`` report. A failing batch is logged and never
        # fails the listing: the rows are already in hand.
        prewarms = [_prewarm_owner_tier_store_assets(reg, entries) for reg, entries in fresh]
        tips = [refresh_installed_tips(reg, entries) for reg, entries in fresh]
        outcomes = await asyncio.gather(*prewarms, *tips, return_exceptions=True)
        labels = ["store art prewarm"] * len(fresh) + ["installed app tips"] * len(fresh)
        for label, (reg, _entries), outcome in zip(labels, fresh + fresh, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.warning(
                    "%s for registry %s failed: %s",
                    label,
                    _public_registry_name(reg),
                    _loggable_git_transport_output(
                        str(outcome),
                        credentialed=_strip_git_target_userinfo(reg.repo) != reg.repo,
                    ),
                )

    return all_entries
