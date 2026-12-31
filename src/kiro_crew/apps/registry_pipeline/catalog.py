"""The store listing, and the lookups install and consent resolve through.

Seed, published catalog and external registries merged under one precedence
(``list_registry``, ``list_catalog_apps``); install status and the server-computed
trust fields; the refresh sweep; and the candidate resolution that decides which
row an install or an update acts on.
"""

from __future__ import annotations

import asyncio
import json
import logging
import platform as _platform
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps import official_catalog
from kiro_crew.apps.execution import app_execution_denied
from kiro_crew.apps.manager import get_app
from kiro_crew.apps.manager import list_apps as list_installed_apps
from kiro_crew.apps.manager import shipped_builtin_names
from kiro_crew.apps.registry_pipeline import _FACADE
from kiro_crew.apps.registry_pipeline.caches import (
    _expire_cache_file,
    _external_registry_cache_identity,
    _installed_manifest_cache_path,
    _manifest_cache_path,
    _manifest_negative_cache_path,
    _manifest_source_coordinates,
    _read_external_registry_cache,
    _read_installed_manifest_cache,
    _read_manifest_cache,
)
from kiro_crew.apps.registry_pipeline.gh_credential import _github_https_repo
from kiro_crew.apps.registry_pipeline.git_targets import (
    _FETCH_CAUSE_OTHER,
    _GH_FETCH_CAUSES,
    _entry_git_url,
    _git_target_is_unsupported,
    _git_url_host,
    _grant_repository,
    _public_registry_name,
    _same_git_target,
    _same_git_url_text,
    _strip_git_target_userinfo,
)
from kiro_crew.apps.registry_pipeline.indexes import (
    _apply_configured_branch,
    _fetch_and_cache_external_registry,
    _load_external_registries,
    _registry_fetch_failure,
)
from kiro_crew.apps.registry_pipeline.manifests import (
    _REGISTRY_ROW_KEYS,
    _SSH_SIGN_IN_REFUSED,
    _merge_manifest,
    _resolve_manifest,
)
from kiro_crew.apps.registry_pipeline.process_wait import _communicate_with_timeout
from kiro_crew.apps.registry_pipeline.sources import (
    _edition_registry_rows,
    _effective_registries,
    _is_pinned_registry_move,
    _load_registry_file,
)
from kiro_crew.apps.registry_pipeline.store_art import (
    _PREWARM_ROW_FIELDS,
    _clear_clone_failure,
    _clone_failure_path,
    _prewarm_owner_tier_store_assets,
    _slim_prewarm_row,
)
from kiro_crew.apps.registry_pipeline.subprocess_env import _detect_probe_env
from kiro_crew.apps.version import parse_version as _parse_version
from kiro_crew.sandbox import (
    app_backend_secret_mask_targets,
    create_subprocess_limited,
    sandboxed_spawn_argv,
    sandboxed_spawn_argv_async,
)

logger = logging.getLogger(_FACADE)

# A manifest cache miss spawns a ``git clone``; on Windows asyncio's CreateProcess
# runs on the loop thread, so an unbounded burst stalls the loop past its watchdog.
_MANIFEST_RESOLVE_CONCURRENCY = 8


async def _gather_bounded(entries: list[Any], resolve: Any) -> list[Any]:
    gate = asyncio.Semaphore(_MANIFEST_RESOLVE_CONCURRENCY)

    async def _one(entry: Any) -> Any:
        # The fan-out's git children start with posix_spawn: a fork holds the GIL
        # while it copies the gateway's memory, which stalls the loop on macOS.
        # Imported here so the registry facade's name inventory stays as it is.
        from kiro_crew.sandbox_rlimit import fork_free_spawns

        async with gate:
            with fork_free_spawns():
                return await resolve(entry)

    return await asyncio.gather(*[_one(e) for e in entries], return_exceptions=True)


#: How long one store listing waits for its per-app ``app.json`` fetches. A cache
#: miss costs a ``git clone``, and a source that fails can cost up to the clone
#: timeout, so a listing that waited for every row of a large registry took
#: minutes -- and the app page waits for the listing. A fetch still running at
#: the budget keeps running and fills the cache for the next listing.
_LISTING_MANIFEST_BUDGET = 5.0

#: Listing fetches keyed by a SHA-256 of source coordinates and entry, while they
#: run. A listing that arrives while an earlier one's fetches still run joins them
#: instead of cloning the same source again. The digest keeps each key a fixed size
#: whatever an external index puts in its rows; done fetches leave, and the cap
#: bounds the count against a registry with more rows than any real one.
_MANIFEST_FETCHES: dict[str, asyncio.Task[Any]] = {}
_MANIFEST_FETCHES_MAX = 2048

#: Listing batches still running past their budget. Held so the loop keeps a
#: reference to them; each leaves when its fetches finish.
_MANIFEST_BATCHES: set[asyncio.Future[Any]] = set()

#: One gate per event loop for the shared fetches, so listings that overlap
#: still run at most ``_MANIFEST_RESOLVE_CONCURRENCY`` clones in all.
_MANIFEST_FETCH_GATE: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}


#: What ``copy.deepcopy`` and ``json.dumps`` raise for a value an index nests too
#: deep, or builds of types JSON never yields.
_UNCOPYABLE_ROW_ERRORS = (RecursionError, TypeError, ValueError)


def _forget_manifest_fetch(key: str, task: asyncio.Task[Any]) -> None:
    if _MANIFEST_FETCHES.get(key) is task:
        del _MANIFEST_FETCHES[key]


def _bare_listing_row(entry: dict[str, Any]) -> dict[str, Any]:
    """*entry* reduced to its name and the coordinates that are strings."""
    return {k: entry[k] for k in _PREWARM_ROW_FIELDS if isinstance(entry.get(k), str)}


def _own_listing_row(entry: dict[str, Any]) -> dict[str, Any]:
    """A deep copy of listing row *entry*, or its bare row when it cannot be copied.

    Every row a listing hands back goes through here, so a row an index nests past
    ``user_json.MAX_DOCUMENT_NESTING`` shows bare instead of failing the whole listing.
    The depth is measured before the copy, so the copy never runs near the
    recursion limit, where a finalizer the collector runs mid-copy would fail.
    """
    import copy  # local: see ``_join_manifest_fetch``

    from kiro_crew.user_json import exceeds_nesting  # local, like ``copy``

    if not exceeds_nesting(entry):
        try:
            return copy.deepcopy(entry)
        except _UNCOPYABLE_ROW_ERRORS:
            pass
    bare = _bare_listing_row(entry)
    logger.warning("store listing shows %r bare: its row cannot be copied", bare.get("name"))
    return bare


def _waiter_listing_row(entry: dict[str, Any], merged: dict[str, Any]) -> dict[str, Any]:
    """The merged row a fetch answered, with *entry*'s own registry keys.

    The fetch holds only ``_PREWARM_ROW_FIELDS``, so the other registry keys
    (``detectInstalled``, ``resources``, ``_index_author`` ...) come from the
    waiter's entry, the values ``_merge_manifest`` keeps from it; the fetch keys
    keep the merged values, which ``_merge_manifest`` cleaned (``repo``).
    """
    row = {
        k: merged.get(k, v) if k in _PREWARM_ROW_FIELDS else v
        for k, v in entry.items()
        if k in _REGISTRY_ROW_KEYS
    }
    row.update((k, v) for k, v in merged.items() if k not in _REGISTRY_ROW_KEYS)
    return row


def _join_manifest_fetch(entry: dict[str, Any]) -> asyncio.Task[dict[str, Any] | None] | None:
    """The shared ``_resolve_manifest`` task for *entry*, joined or started now.

    The task answers the merged row, or ``None`` when ``_resolve_manifest`` handed
    back its input unchanged (no clone URL, a failed or skipped fetch): each waiter
    then answers its OWN entry. The task holds only the entry's digest and its
    ``_PREWARM_ROW_FIELDS``, the keys a background fetch reads, so a row an index
    pads with fields it never needs costs a fetch still running nothing beyond
    those keys.

    ``None`` instead of a task when ``_slim_prewarm_row`` rejects the entry (a fetch
    key that is neither a string nor ``None``, or too long), the entry's key cannot
    be computed, or ``_MANIFEST_FETCHES_MAX`` fetches already run: that row gets no
    fetch and answers ``_stale_manifest_row``.
    """
    # Local imports: every module-level name here is re-exported by the registry
    # facade, and stdlib modules are not part of its surface.
    import hashlib

    # The shared fetch works on its own dict of the fetch keys: the caller stamps
    # trust fields on its entry (``_apply_trust_fields`` pops ``_index_author``)
    # while a fetch past the budget still runs for listings that join it later.
    # The task holds these strings past the listing, so they get a prewarm row's
    # length cap: a padded row starts no fetch. A ``None`` key is kept as ``None``,
    # since ``_resolve_manifest`` reads a missing ``branch`` as ``main``.
    fetch_entry = _slim_prewarm_row(entry, allow_none=True)
    if fetch_entry is None:
        logger.info("store listing fetches no app.json for a row with a malformed source")
        return None
    loop = asyncio.get_running_loop()
    # The whole entry is in the key, not only its coordinates: a seed row and an
    # external row naming the same source differ in ``_registry``, which the fetch
    # reads, and must not answer with each other's row.
    try:
        key = hashlib.sha256(
            json.dumps(
                [_manifest_source_coordinates(entry), entry], sort_keys=True, default=repr
            ).encode()
        ).hexdigest()
    except _UNCOPYABLE_ROW_ERRORS:
        logger.info(
            "store listing fetches no app.json for %r: its row cannot be keyed", entry.get("name")
        )
        return None
    task = _MANIFEST_FETCHES.get(key)
    if task is None or task.get_loop() is not loop:
        # Every fetch is in the map, so the cap bounds the fetches the background
        # holds. A row that would pass it starts none and answers its fallback row.
        if key not in _MANIFEST_FETCHES and len(_MANIFEST_FETCHES) >= _MANIFEST_FETCHES_MAX:
            logger.info(
                "store listing fetches no app.json for %r: %d fetches already run",
                entry.get("name"),
                len(_MANIFEST_FETCHES),
            )
            return None
        gate = _MANIFEST_FETCH_GATE.get(loop)
        if gate is None:
            # Gates of closed loops are dropped here, so the map holds one entry.
            _MANIFEST_FETCH_GATE.clear()
            gate = _MANIFEST_FETCH_GATE[loop] = asyncio.Semaphore(_MANIFEST_RESOLVE_CONCURRENCY)

        async def _gated() -> dict[str, Any] | None:
            async with gate:
                row = await _resolve_manifest(fetch_entry)
            return None if row is fetch_entry else row

        task = loop.create_task(_gated())
        _MANIFEST_FETCHES[key] = task
        task.add_done_callback(lambda done: _forget_manifest_fetch(key, done))
    return task


async def _resolve_manifest_once(entry: dict[str, Any]) -> dict[str, Any]:
    """``_resolve_manifest``, shared by every listing that asks while it runs."""
    # Shielded: a listing that stops waiting must not cancel a fetch it shares.
    # Each waiter gets its own deep copy, because the listing stamps install status
    # and trust fields on the row and ``_apply_trust_fields`` pops ``_index_author``;
    # no row object crosses between the shared fetch and a listing.
    task = _join_manifest_fetch(entry)
    if task is None:
        return await asyncio.to_thread(_stale_manifest_row, entry)
    row = await asyncio.shield(task)
    return _own_listing_row(entry if row is None else _waiter_listing_row(entry, row))


def _stale_manifest_row(entry: dict[str, Any]) -> dict[str, Any]:
    """A deep copy of *entry* dressed from its last cached manifest however old, else bare.

    Reads exactly the caches ``_resolve_manifest`` reads, in its order: the source's
    cache, then the installed checkout's, each whatever its age. Bare is the row a
    failed fetch gives. A copy on every path, because the shared fetch for *entry*
    may still be running. Blocking: reads the cache files.
    """
    if not _entry_git_url(entry):
        return _own_listing_row(entry)
    cached = _read_manifest_cache(entry, ignore_ttl=True) or _read_installed_manifest_cache(
        entry, ignore_ttl=True
    )
    return _own_listing_row(_merge_manifest(entry, cached) if cached else entry)


async def _gather_listing_manifests(
    entries: list[dict[str, Any]], resolve: Any, deadline: float | None = None
) -> list[Any]:
    """``_gather_bounded`` for a store listing: answers by the listing's *deadline*.

    *deadline* is on the running loop's clock. A listing computes it once, at
    ``_LISTING_MANIFEST_BUDGET`` from its start, and hands it to each batch, so all
    its batches together wait at most the budget. ``None`` gives this batch the
    whole budget. A row still resolving at the deadline answers through
    ``_stale_manifest_row``. Its fetch keeps running in the background and fills
    the cache.

    *resolve* is ``_resolve_manifest_once`` or a wrapper that calls it: at the
    deadline the batch hands each row it has not settled to that row's shared fetch
    (``_join_manifest_fetch``) and stops, so nothing past the listing holds the
    caller's rows.
    """
    loop = asyncio.get_running_loop()
    if deadline is None:
        deadline = loop.time() + _LISTING_MANIFEST_BUDGET
    settled: dict[int, Any] = {}

    async def _settle(item: tuple[int, dict[str, Any]]) -> Any:
        index, entry = item
        settled[index] = await resolve(entry)
        return settled[index]

    batch = asyncio.ensure_future(_gather_bounded(list(enumerate(entries)), _settle))
    _MANIFEST_BATCHES.add(batch)
    batch.add_done_callback(_MANIFEST_BATCHES.discard)
    try:
        return await asyncio.wait_for(asyncio.shield(batch), max(0.0, deadline - loop.time()))
    except TimeoutError:
        pass
    pending = [i for i in range(len(entries)) if i not in settled]
    # The batch's waiters hold the caller's whole rows, so it does not outlive the
    # listing. Each row it has not settled joins or starts its shared fetch, which
    # holds only the keys the fetch reads and waits on the shared gate; the batch is
    # then cancelled, and the shielded fetches keep running to fill the cache.
    joined: list[asyncio.Task[Any]] = []
    try:
        for i in pending:
            task = _join_manifest_fetch(entries[i])
            if task is not None:
                joined.append(task)
    finally:
        _MANIFEST_BATCHES.discard(batch)
        batch.cancel()
    fetches = asyncio.gather(*joined, return_exceptions=True)
    _MANIFEST_BATCHES.add(fetches)
    fetches.add_done_callback(_MANIFEST_BATCHES.discard)
    logger.info(
        "store listing answered with %d of %d app manifests still fetching",
        len(pending),
        len(entries),
    )
    stale = await asyncio.gather(
        *(asyncio.to_thread(_stale_manifest_row, entries[i]) for i in pending),
        return_exceptions=True,
    )
    # Each settled row is this listing's own copy (``_resolve_manifest_once``), and
    # the batch, cancelled above, holds none of them.
    results: list[Any] = [settled.get(i) for i in range(len(entries))]
    for i, row in zip(pending, stale, strict=True):
        results[i] = row if isinstance(row, dict) else _own_listing_row(entries[i])
    return results


# Source type prefix for registry-installed apps.
SOURCE_REGISTRY_PREFIX = "registry:"


def _catalog_row_supersedes_seed(seed: dict[str, Any], catalog_row: dict[str, Any]) -> bool:
    """Whether *catalog_row* may stand in for the same-named *seed* row.

    The catalog is the shelf and the bundled seed is its offline snapshot, so when
    both describe the same app the catalog's row is the better one: it carries the
    curated copy AND the commit pin, while the seed carries four coordinate fields
    and no pin. Deferring to the seed instead is what made the pin dead data for
    every app that actually has one -- both git catalog entries are also seed
    entries, so a name-collision rule that favoured the seed discarded 100% of the
    published pins.

    Requiring URL equality is the security half. Without it, a catalog revision
    could rebind a bundled app's NAME to a different repository, and app trust is
    keyed by name -- so the row that replaces the seed must be describing the same
    repository the wheel shipped against, not merely claiming the same name.
    """
    return _same_git_target(_entry_git_url(seed), _entry_git_url(catalog_row))


def _is_catalog_row(entry: dict[str, Any]) -> bool:
    """Whether *entry* came from the official catalog and may skip the manifest fetch.

    Both halves are required. ``_catalog`` is on the row-projection allowlist, so
    an external registry's index -- untrusted, index-controlled JSON -- can set it
    on its own rows; ``_registry`` is attached server-side per configured registry
    and cannot be forged. Testing only ``_catalog`` would let such a row skip the
    fetch of the app's OWN manifest and keep index-supplied display copy instead,
    which is the substitution the manifest fetch exists to prevent.
    """
    return bool(entry.get("_catalog")) and not entry.get("_registry")


async def _identity(entry: dict[str, Any]) -> dict[str, Any]:
    """Return *entry* unchanged, as an awaitable.

    Lets the manifest-fetch gather hold a uniform list of coroutines while a
    catalog row skips the fetch entirely: the alternative is branching on row
    kind at the gather site AND at the result-zip below it, where an index
    mismatch would silently pair a row with another row's manifest.
    """
    return entry


def _is_external_row(entry: dict[str, Any]) -> bool:
    """Whether *entry* is an EXTERNAL registry's row, for trust-field stamping.

    Refuses on the PRESENCE of an external marker rather than granting from its
    absence: ``_registry`` is attached server-side per configured registry and
    cannot be forged by index content, and ``provenance == "external"`` is the
    server-computed stamp derived from it. Deliberately NOT
    :func:`_remote_controlled_url`: a ``_catalog`` row is remote-controlled for
    CREDENTIAL purposes but is still an app WE list, so its trust fields are
    first-party.
    """
    return bool(entry.get("_registry")) or entry.get("provenance") == "external"


def _enrich_with_install_status(
    entries: list[dict[str, Any]],
    installed_map: dict[str, dict[str, Any]],
    detected: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Add ``installed``, ``installedVersion``, ``enabled``, ``updateAvailable``.

    *detected* is a set of app names that were found via ``detectInstalled``
    shell commands (installed outside Kiro Crew's app manager).
    """
    from kiro_crew.apps.market_source import is_market_source  # facade star import stays
    from kiro_crew.apps.version import check_min_version  # facade star import stays

    detected = detected or set()
    for entry in entries:
        name = entry.get("name", "")
        existing = installed_map.get(name)
        externally_detected = name in detected

        entry["installed"] = existing is not None or externally_detected
        if existing:
            entry["installedVersion"] = existing.get("version", "")
            entry["enabled"] = existing.get("enabled", False)
            # ``origin`` is trust-adjacent (surfaces read ``"builtin"`` as
            # first-party), and ``installed_map`` matches by NAME alone — so an
            # external registry's row named after an installed built-in must not
            # inherit that app's ``origin``, or the gateway emits a row whose
            # ``origin`` contradicts the ``provenance: "external"`` stamped
            # beside it by ``_apply_trust_fields``. External rows keep whatever
            # the trust boundary decides for them instead.
            if not _is_external_row(entry):
                entry["origin"] = existing.get("origin", "registry")
            entry["resources"] = existing.get("resources", "gateway")
            entry["lifecycle"] = existing.get("lifecycle", "gateway")
            # A Kiro Space install is matched to this row by NAME only, so the row
            # must not offer an update that would reinstall it from git.
            from_market = is_market_source(existing.get("source"))
            if from_market:
                entry["installedFrom"] = "market"
            # A version that needs a newer Kiro Crew is refused by the install
            # step, so it is not offered as an update either.
            entry["updateAvailable"] = (
                not from_market
                and _version_newer(entry.get("version", ""), existing.get("version", ""))
                and check_min_version(entry.get("minKiroCrewVersion", "")) is None
            )
        elif externally_detected:
            entry["installedVersion"] = "unknown"
            entry["enabled"] = True
            entry["origin"] = "external"
            entry["resources"] = "app"
            entry["lifecycle"] = "app"
            entry["updateAvailable"] = False
        else:
            entry["updateAvailable"] = False
    return entries


#: Index-declared author spellings that name US, folded by ``_fold_author``.
#
# The product name is two words, so the bundled catalog and the official
# published catalog both state ``Kiro Crew``; the historical bundled spelling
# was the single token ``kirocrew``. Both are us, so both mint the mark.
FIRST_PARTY_AUTHORS: frozenset[str] = frozenset(
    {"kirocrew", "kiro crew"}  # brand-ok: folded values, lower-cased by contract
)


def _fold_author(value: object) -> str:
    """Fold an author name for the first-party comparison.

    NFKC maps fullwidth forms onto ASCII, category-``Cf`` code points (ZWSP,
    soft hyphen, bidi marks) are dropped, and runs of whitespace collapse to a
    single space. Without this, ``Ｋｉｒｏ Ｃｒｅｗ`` and ``kiro\u200bcrew``
    read as us to a human but compare unequal, so an index row that legitimately
    names us in a non-ASCII form would silently lose the mark.

    Widening the match is safe HERE and only here: ``_apply_trust_fields``
    short-circuits every ``_registry``-tagged row to ``verified: False`` before
    consulting the author at all, so the folded comparison is only ever reached
    for rows whose index we ship or sign. Do not reuse this to GRANT trust on a
    path where untrusted content supplies the name.
    """
    if not isinstance(value, str):
        return ""
    folded = unicodedata.normalize("NFKC", value)
    folded = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")
    return " ".join(folded.split()).lower()


def _apply_trust_fields(
    entries: list[dict[str, Any]],
    *,
    trust_repositories: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Stamp server-computed trust fields on every row.

    SECURITY CONTRACT: these fields are the API trust boundary for
    ``GET /api/apps/registry``. They are computed here — where the
    server-attached ``_registry`` tag is authoritative — and OVERWRITE any
    value an index entry may have published, so an external registry can
    never spoof them. Client code must read these fields and must not
    re-derive trust from the absence of ``_registry``, an internal tagging
    detail. ``_registry`` stays in the payload: the external-source label
    text, older clients, ``appManifest.ts::keysFor`` (first-party copy
    gate), and ``pickFeatured``'s legacy arm all still read it — do not
    stop emitting or rename it without migrating those dependants.

    Per row:

    - ``provenance``: ``"external"`` when ``_registry`` is set (the tag is
      applied server-side per configured registry and cannot be forged by
      index content); otherwise ``"builtin"`` when ``origin == "builtin"``,
      else ``"official"``.

      ``"official"`` means "an app WE list", and the bundled
      ``app-registry.json`` is one delivery of that list — the offline seed
      that ships inside the wheel. It answers the same question the remote
      signed catalog answers, so it gets the same value rather than a second
      one: two provenance values for one claim would put a weaker integrity
      guarantee (rides on the install artifact, cannot be revoked before the
      next release) behind a label a client cannot tell apart from the
      stronger one. The value names WHOSE list an app is on; how that list
      reached the client is a separate axis, and belongs in a separate field
      once there is more than one answer to record.

      ``"core"`` was the previous spelling. Clients accept both during the
      migration, so an older gateway's rows still label correctly.
    - ``verified``: ``True`` only when provenance is NOT ``"external"`` AND
      (``origin == "builtin"`` or the INDEX-declared author — snapshotted
      into ``_index_author`` by ``list_registry`` before the manifest merge
      — names us after ``_fold_author`` (see ``FIRST_PARTY_AUTHORS``). The
      badge asserts first-party
      provenance next to an Install button that runs setup code with
      gateway privileges, so it is never awardable from index-published
      trust keys or from the repo-fetched ``app.json``: a third-party core
      repo publishing ``"author": "kirocrew"`` in its manifest does not
      mint it (the merged ``author`` display field is deliberately NOT
      consulted).
    - ``featured``: dropped entirely from external rows so an external index
      can never self-flag into the Discover spotlight, regardless of client
      logic. Core-entry ``featured`` flags are preserved.
    - ``origin``: on external rows, any value other than the server-stamped
      ``"external"`` is dropped, so the wire never carries an ``origin`` that
      contradicts ``provenance: "external"`` — neither an index-published one
      nor one cross-stamped from an installed same-named app.
    - ``trustRepository``: the normalized clone target the server resolved for
      the app. It is OVERWRITTEN here, never copied from index or manifest
      content, because the consent modal sends it back as proof of what the
      operator reviewed. ``trust_repositories`` lets the catalog storefront
      supply coordinates resolved separately from its display-only rows.
    """
    for entry in entries:
        entry.pop("trustRepository", None)
        name = entry.get("name")
        if trust_repositories is None:
            trust_candidate = _entry_git_url(entry)
        elif isinstance(name, str):
            trust_candidate = trust_repositories.get(name, "")
        else:
            trust_candidate = ""
        # A semantic query cannot be removed from the consent identity while
        # remaining on the eventual Git transport. Do not mint a grant proof for
        # a target the install path must refuse.
        trust_repository = (
            ""
            if _git_target_is_unsupported(trust_candidate)
            else _grant_repository(trust_candidate)
        )
        if trust_repository:
            entry["trustRepository"] = trust_repository

        # These coordinates are display/provenance fields on the storefront
        # response. Installation resolves its own authoritative row again; the
        # browser neither needs nor may receive embedded clone credentials.
        for coordinate_key in ("gitUrl", "repo", "sourceUrl"):
            coordinate = entry.get(coordinate_key)
            if isinstance(coordinate, str):
                entry[coordinate_key] = _strip_git_target_userinfo(coordinate)

        registry_name = entry.get("_registry")
        if isinstance(registry_name, str):
            entry["_registry"] = _strip_git_target_userinfo(registry_name)

        # ``stargazersCount`` is a trust cue, so it follows the ``featured``
        # precedent below: only the publisher's bake step may mint it, and an
        # external index can never self-report one (a fabricated ``★ 50K`` on
        # a hostile git app would render identically to a signed-catalog
        # count — a false trust cue is worse than none). The shape check
        # still runs on EVERY row because this function is the only boundary
        # every row crosses (``_resolve_manifest`` returns the row unchanged
        # when the manifest fetch fails, so the allowlist projection is not a
        # guaranteed exit). ``bool`` is excluded (it IS an int subclass), and
        # the JS safe-integer bound is a layout guard: Python accepts a
        # 309-digit int that JavaScript renders as hundreds of digits.
        stars = entry.get("stargazersCount")
        if (
            not isinstance(stars, int)
            or isinstance(stars, bool)
            or stars < 0
            or stars > official_catalog._STARS_MAX
        ):
            entry.pop("stargazersCount", None)

        # ``updatedAt`` orders the "Recently updated" sort and is not a trust
        # cue, but an external index could otherwise pin its apps to the top by
        # claiming a future date: only the catalog's value is kept.
        if entry.get("_registry"):
            entry.pop("updatedAt", None)

        index_author = entry.pop("_index_author", None)
        folded_author = _fold_author(index_author)
        if entry.get("_registry"):
            entry["provenance"] = "external"
            entry["verified"] = False
            entry.pop("featured", None)
            entry.pop("stargazersCount", None)
            # ``origin`` is trust-adjacent (``"builtin"`` reads as first-party
            # to every consumer), and on an external row it can arrive from
            # untrusted content: an index may publish the key itself, and it
            # survives a failed manifest fetch because ``_resolve_manifest``
            # returns the row as-is on that path. The only value the server
            # itself stamps on an external row is ``"external"``
            # (``detectInstalled`` hits in ``_enrich_with_install_status``);
            # anything else must not go on the wire beside
            # ``provenance: "external"``. Scrubbed HERE and not only at the
            # sources because this function is the trust boundary — a rule
            # stated anywhere else is a rule some later assignment can undo.
            if entry.get("origin") != "external":
                entry.pop("origin", None)
        else:
            builtin = entry.get("origin") == "builtin"
            entry["provenance"] = "builtin" if builtin else "official"
            if entry.get("_catalog"):
                # A catalog row's author is curated copy from a document whose
                # signature this client does not yet check, so it must never mint
                # the first-party badge.
                #
                # The refusal lives HERE and not at the row's source because
                # omitting `_index_author` upstream does not survive: the snapshot
                # loop in `list_registry` assigns `_index_author = entry["author"]`
                # unconditionally, which silently re-created the very path the
                # omission was meant to close. This function is the trust
                # boundary, so a rule stated anywhere else is a rule some later
                # assignment can undo.
                entry["verified"] = False
            else:
                entry["verified"] = builtin or folded_author in FIRST_PARTY_AUTHORS
    return entries


def _trust_repository_bindings(
    entries: list[dict[str, Any]],
    installed_map: dict[str, dict[str, Any]],
    resolved: dict[str, str] | None = None,
) -> dict[str, str]:
    """Authoritative consent target for each storefront row.

    An installed app is bound to the source URL recorded at install time; that
    is also what the grant handler resolves first. A not-yet-installed catalog
    row may have display and install coordinates from separate documents, so its
    caller supplies the freshly resolved target in *resolved*. Every remaining
    row (seed and external registries) resolves through ``_entry_git_url`` so a
    legitimate ``gitUrl``/``repo`` difference follows the same precedence as
    clone/install rather than treating the display alias as authority.
    """
    bindings: dict[str, str] = {}
    resolved = resolved or {}
    for entry in entries:
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        installed = installed_map.get(name)
        if installed is not None:
            # The listing row was resolved from the same authoritative source
            # as install. Supply it to the shared legacy fallback so storefront
            # proof and the grant handler cannot disagree, without performing a
            # second blocking catalog lookup on the event loop.
            coordinate = resolved.get(name)
            authoritative_entry = {"gitUrl": coordinate} if coordinate is not None else entry
            _, bindings[name] = resolve_installed_trust_repository(
                installed, registry_entry=authoritative_entry
            )
        elif name in resolved:
            bindings[name] = resolved[name]
        else:
            bindings[name] = _entry_git_url(entry)
    return bindings


#: A whole version string: an optional ``v``, a numeric release, then an optional
#: pre-release (``-beta.1``, ``-1``, or ``rc3`` with no separator) and build
#: metadata. Anything else (``1.0.0 <b>``, ``latest``) is not a version, so it
#: never reads as newer.
_VERSION_STRING_RE = re.compile(
    r"v?\d+(?:\.\d+)*(?:-[0-9A-Za-z][0-9A-Za-z.-]*|\.?[A-Za-z][0-9A-Za-z.-]*)?(?:\+[0-9A-Za-z.-]+)?"
)


def _version_newer(registry_ver: str, installed_ver: str) -> bool:
    """Return True if registry version is strictly newer than installed.

    Compares the numeric release (major.minor.patch) through
    :func:`kiro_crew.apps.version.parse_version`, the parser every other version
    check uses, so a PEP 440 suffix with no separator (``0.4.0rc3``) and a leading
    ``v`` are read like ``-beta.1`` and ``+build``. Falls back to False when either
    side is not a whole version string (conservative).
    """
    if not (isinstance(registry_ver, str) and isinstance(installed_ver, str)):
        return False
    registry_ver, installed_ver = registry_ver.strip(), installed_ver.strip()
    if not (
        _VERSION_STRING_RE.fullmatch(registry_ver) and _VERSION_STRING_RE.fullmatch(installed_ver)
    ):
        return False
    try:
        registry_release = _parse_version(registry_ver)
        installed_release = _parse_version(installed_ver)
    except ValueError:
        return False  # Conservative: don't flag update on parse failure
    if registry_release != installed_release:
        return registry_release > installed_release
    # Same release: a final build is newer than a pre-release of it (0.4.0 over
    # 0.4.0rc3). Two pre-releases of one release are not ordered, so they stay
    # conservative.
    return _is_prerelease(installed_ver) and not _is_prerelease(registry_ver)


#: The leading ``v`` and numeric release of a whole version string.
_VERSION_RELEASE_RE = re.compile(r"v?\d+(?:\.\d+)*")


def _is_prerelease(version: str) -> bool:
    """Whether *version* carries a pre-release part after its numeric release.

    *version* has already matched :data:`_VERSION_STRING_RE`. Build metadata
    (``+build.9``) is not a pre-release.
    """
    release = _VERSION_RELEASE_RE.match(version)
    return bool(release and version[release.end() :].split("+", 1)[0])


async def refresh_registries(
    repo: str | None = None, *, retry_clone_failures: bool = True
) -> dict[str, Any]:
    """Refetch external-registry caches (fetch-then-swap) and re-warm.

    For every configured registry (or just the one whose ``.repo`` matches
    *repo*), refetches its index and — only on a successful fetch — overwrites
    the cache and expires the per-app manifest caches its entries contributed
    (via mtime backdating, so a failed manifest refetch still falls back to the
    stale copy). A registry whose refetch FAILS keeps its existing cache intact
    and is reported in ``failed`` rather than silently reported as synced.

    Returns ``{ok, refreshed, failed, results, apps, lastSyncedAt}`` where
    ``ok`` is True only if every matched registry refreshed successfully and
    ``results`` carries the per-registry outcome so the UI can distinguish
    "synced" from "sync failed, serving stale". Every failed row carries
    ``cached``: whether an index cache from an earlier successful fetch is still
    there for the listing to serve, so the UI can tell a registry shown as last
    synced from one whose apps are missing. A failed row whose failure was
    classified also carries ``reason`` (``auth``, ``dns``, ``host_key``,
    ``network`` or ``timeout``) and the ``host`` from its configured URL, so the
    UI can name the fix and where it applies. When *repo* is supplied but
    matches no configured registry, returns ``ok: False`` with
    ``not_found: True`` so the route can map it to HTTP 404.

    It also forgets every remembered ssh sign-in refusal, so the listing it ends
    with asks a destination again wherever this refresh expired a row's
    failed-fetch marker; a registry it did not refetch keeps its markers.

    With *retry_clone_failures* (the default, for a refresh a person asks for) it
    also removes, best-effort as the expiry is, the clone-failure record of each
    row whose caches it expires, so this refresh's prewarm, or a later one that
    reaches a row its batch does not, clones the row again instead of backing
    it off for the rest of ``_CLONE_FAILURE_BACKOFF``. The automatic update check
    passes False and keeps the backoff, as the listing's own index fetch does.
    """
    _SSH_SIGN_IN_REFUSED.clear()
    registries = await asyncio.to_thread(_effective_registries)
    if repo:
        registries = [r for r in registries if _same_git_target(r.repo, repo)]
        # A caller-supplied ``repo`` that matches no configured registry is a
        # client error, not a silent success: refreshing nothing and returning
        # ``ok: true`` would let an API client believe a sync happened when the
        # target does not exist. Signal not-found so the route maps it to 404.
        if not registries:
            return {
                "ok": False,
                "not_found": True,
                "refreshed": [],
                "failed": [],
                "results": [],
                "apps": 0,
                "lastSyncedAt": datetime.now(timezone.utc).isoformat(),
            }

    refreshed: list[str] = []
    failed: list[str] = []
    results: list[dict[str, Any]] = []
    # Registries whose index was refetched in this refresh, with the fresh in-memory
    # rows the fetch returned. Their store art is prewarmed AFTER the loop, not
    # inside it: the prewarm's provenance gate reads every sibling registry's index
    # cache, and a sibling later in the loop has not written its cache yet when an
    # earlier registry's prewarm runs, so an in-loop prewarm would skip the rows a
    # not-yet-refreshed sibling also names as ambiguous -- the same reason
    # ``_load_external_registries`` prewarms after its gather settles.
    fresh: list[tuple[Any, list[dict[str, Any]]]] = []

    async def _fetch_one(reg: Any) -> tuple[Any, list[dict[str, Any]] | None]:
        # Read the (possibly stale) prior index up front so we know which
        # per-app manifest caches this registry contributed, even if the
        # refetch changes/removes some entries.
        name = _external_registry_cache_identity(reg)
        prior = await asyncio.to_thread(_read_external_registry_cache, name, ignore_ttl=True)
        # Fetch-then-swap: the cache is overwritten only on a successful fetch.
        return prior, await _fetch_and_cache_external_registry(reg)

    # The fetches run side by side, bounded, so the request lasts about as long as
    # the slowest registry rather than the sum of all of them; the outcomes are
    # still read in configured order, and a fetch that raised still propagates.
    outcomes = await _gather_bounded(registries, _fetch_one)
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
    for reg, (prior, entries) in zip(registries, outcomes, strict=True):
        display_name = _public_registry_name(reg)
        if entries is None:
            failed.append(display_name)
            # The fetch never touches the cache on failure, so the copy read
            # above is the one the listing serves from.
            row: dict[str, Any] = {"name": display_name, "ok": False, "cached": prior is not None}
            cause = _registry_fetch_failure(reg.repo, reg.branch)
            if cause and cause != _FETCH_CAUSE_OTHER:
                row["reason"] = cause
                host = _git_url_host(reg.repo)
                if host:
                    row["host"] = host
                github_repo = _github_https_repo(reg.repo)
                if cause in _GH_FETCH_CAUSES and github_repo:
                    row["repo"] = github_repo
            results.append(row)
            continue
        # Expire per-app manifest caches so fresh display info is refetched
        # lazily on the next read (mtime expiry preserves the stale fallback).
        # Both the prior and the fresh index rows contribute: the cache path is
        # derived from each row's FULL source coordinates, so a row whose
        # branch/repo changed in the new index expires the old coordinates'
        # cache (via the prior row) as well as priming a miss for the new ones.
        # Each row's failed-fetch marker is expired with it, so a refresh
        # retries a source whose last listing fetch failed. Its clone-failure
        # record dates itself in its body, so it is removed instead (one row per
        # record, since the prior and fresh rows usually share coordinates).
        expire_paths: set[Path] = set()
        backed_off: dict[Path, dict[str, Any]] = {}
        for e in (prior or []) + entries:
            if not isinstance(e, dict):
                continue
            entry_name = e.get("name")
            if isinstance(entry_name, str) and entry_name:
                expire_paths.add(_manifest_cache_path(e))
                expire_paths.add(_installed_manifest_cache_path(e))
                expire_paths.add(_manifest_negative_cache_path(e))
                if retry_clone_failures:
                    backed_off.setdefault(_clone_failure_path(e), e)
        for cache_path in expire_paths:
            await asyncio.to_thread(_expire_cache_file, cache_path)
        for e in backed_off.values():
            await asyncio.to_thread(_clear_clone_failure, e)
        # Prewarmed after the loop, and AFTER this expiry, so an owner-tier
        # registry's rows come back warm from this refresh instead of bare: the
        # expiry above would otherwise discard the manifests the prewarm writes.
        # ``entries`` is the fresh index ``_fetch_and_cache_external_registry``
        # returned, the only input the prewarm accepts (see ``store_art``).
        fresh.append((reg, entries))
        refreshed.append(display_name)
        results.append({"name": display_name, "ok": True})

    # Every refreshed registry has written its index cache and expired its manifest
    # caches by now, so the prewarm's provenance gate reads a settled set of
    # siblings. One bounded batch per fresh owner-tier registry, in refresh order;
    # a failing prewarm still propagates exactly as it did inside the loop.
    for reg, entries in fresh:
        await _prewarm_owner_tier_store_assets(reg, entries)

    # An index-tier registry has no prewarm, so the branch tip of an app installed
    # from one of its versionless rows is read here, after the same expiry.
    from kiro_crew.apps.installed_app_tips import refresh_installed_tips

    for reg, entries in fresh:
        await refresh_installed_tips(reg, entries)

    # Re-warm so the response's app count reflects post-refresh state (and
    # untouched registries read their still-valid caches).
    apps = await list_registry()

    return {
        "ok": not failed,
        "refreshed": refreshed,
        "failed": failed,
        "results": results,
        "apps": len(apps),
        "lastSyncedAt": datetime.now(timezone.utc).isoformat(),
    }


#: Why a manifest shell string (``detectInstalled``, ``openCommand``) is not run
#: on native Windows. The one copy of the text: the install precheck and the open
#: route report it too. It sits here, not beside ``NATIVE_WINDOWS_HOOK_REFUSAL`` in
#: ``install``, because this module is the lowest owner that needs it.
NATIVE_WINDOWS_SHELL_REFUSAL = (
    "manifest shell commands are not supported on native Windows (they run through /bin/sh)"
)


def _manifest_shell_platform_refusal() -> str | None:
    """Why a manifest shell string cannot run on this host, or None when it can.

    ``detectInstalled`` and ``openCommand`` run through ``/bin/sh -c``, and native
    Windows has no ``/bin/sh``: the spawn would raise ``FileNotFoundError``, which
    a caller swallowing ``OSError`` reads as a wrong answer ("not installed"), and
    the open route never gets that far (a display-less host reads as remote). The
    same policy as ``NATIVE_WINDOWS_HOOK_REFUSAL`` for the lifecycle hooks.
    """
    if platform_compat.IS_POSIX:
        return None
    return NATIVE_WINDOWS_SHELL_REFUSAL


async def _detect_installed_probe(
    entries: list[dict[str, Any]],
    installed_map: dict[str, dict[str, Any]],
) -> set[str]:
    """Run each entry's ``detectInstalled`` probe; return the names that report installed.

    Names already known to the app manager (present in *installed_map*) are
    skipped, as are names whose execution policy denies the probe. A probe
    timeout or ``OSError`` is swallowed and treated as not-installed. On native
    Windows no probe starts, since there is no ``/bin/sh`` to run it through: the
    names read not-installed and one WARNING names the reason. Shared by
    ``list_registry`` (offline path) and ``_append_external_registry_apps``
    (online path) so both probe identically -- an app installed OUTSIDE the app
    manager reads installed on either path.
    """
    detected: set[str] = set()
    platform_refusal = _manifest_shell_platform_refusal()
    not_run: list[str] = []
    for entry in entries:
        name = entry.get("name", "")
        if name in installed_map:
            continue
        detect_cmd = entry.get("detectInstalled", "")
        if not detect_cmd:
            continue
        denied = app_execution_denied(
            name,
            action="registry_detect_installed",
            caller="registry",
            repository=_entry_git_url(entry),
        )
        if denied:
            logger.debug("Skipping registry detectInstalled for %s: %s", name, denied)
            continue
        if platform_refusal:
            not_run.append(name)
            continue
        try:

            base_cmd = ["/bin/sh", "-c", detect_cmd]
            # Through the single sandboxed-spawn chokepoint, not a hand-rolled
            # wrap + cgroup pair: it applies the strict launcher, the credential
            # scrub and the cgroup DoS ceiling, AND it forwards the systemd bus
            # locators that the ceiling's own `systemd-run --user` wrapper needs
            # to reach the user bus, dropping them again with an `env -u` shim
            # inside the scope so the probe itself never sees a live bus address.
            # A caller-built env that omits those locators makes `systemd-run`
            # exit 1 before the command runs, which with DEVNULL stderr reads as
            # "not installed" for every app on a cgroup-delegated host.
            #
            # `_detect_probe_env` is the credential-free base it scrubs on top of:
            # no agent socket, no git credential helper, no prompt, no toolchain
            # variable. The command string comes from a registry manifest, which
            # is untrusted content, and `strict` mode's own scrub only runs when
            # the launcher does -- not on Windows, and not on a host with no
            # sandbox backend plus agent.sandbox_allow_unsandboxed_exec -- so the
            # env handed over here is the only control left on those hosts.
            sandboxed_cmd, probe_env, _cleanup = await sandboxed_spawn_argv_async(
                base_cmd,
                mode="strict",
                env=_detect_probe_env(),
                # ``strict`` leaves run/ and .local_secret readable, and this shell string
                # comes from a registry manifest.
                extra_hidden_dirs=await asyncio.to_thread(app_backend_secret_mask_targets),
                _prepare=sandboxed_spawn_argv,
            )
            proc = await create_subprocess_limited(
                *sandboxed_cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=probe_env,
                start_new_session=platform_compat.IS_POSIX,
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
            )
            await _communicate_with_timeout(proc, timeout=5)
            if proc.returncode == 0:
                detected.add(name)
                logger.info("Detected external install: %s", name)
        except (asyncio.TimeoutError, OSError):
            pass  # detection failed, treat as not installed
    if not_run:
        logger.warning("detectInstalled not run for %s: %s", ", ".join(not_run), platform_refusal)
    return detected


async def _append_external_registry_apps(
    rows: list[dict[str, Any]],
    reserved_names: set[Any],
    installed_map: dict[str, dict[str, Any]],
    deadline: float | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Append user-configured external-registry apps to *rows*; return ``(rows, detected)``.

    *deadline* is the listing's manifest deadline (``_gather_listing_manifests``).

    The SINGLE site where external registries merge into a store listing, called
    by both ``list_registry`` (offline fallback) and ``list_catalog_apps`` (online
    catalog path) so the two paths cannot drift. External rows:

    - load via ``_load_external_registries`` (each server-tagged ``_registry``);
    - deduplicate by ``name`` against *reserved_names* AND each other, so a
      catalog/seed/builtin row always wins a collision and an external row only
      ADDS a name no reserved source claims (mirrors ``list_registry``'s original
      ``seen_names`` precedence). The caller reserves EVERY name the catalog and
      seed declare -- including a catalog ``git`` name it filtered out as
      not-yet-installable -- so an external row can never shadow a name install
      resolves by, which would point install-by-name at the wrong repository;
    - resolve display copy from the app's own ``app.json`` via ``_resolve_manifest``
      (the per-app fetch external rows pay today; catalog/seed rows do not pay it);
    - are probed with ``detectInstalled`` via ``_detect_installed_probe``.

    ``_index_author`` is deliberately NOT snapshotted here: every external row
    carries ``_registry``, so ``_apply_trust_fields`` takes its external branch,
    which drops ``_index_author`` and never derives the verified mark from it.
    """
    external = await _load_external_registries()
    seen = set(reserved_names)
    kept: list[dict[str, Any]] = []
    for entry in external:
        name = entry.get("name")
        if name in seen:
            continue
        seen.add(name)
        kept.append(entry)
    if not kept:
        return rows, set()
    # Snapshot the index's version BEFORE the merge, which takes ``version`` from
    # the app's own app.json -- and for an installed app that file is read from
    # its persistent checkout, i.e. the tree that was installed, so it names the
    # installed version until that checkout moves. The index is then the only
    # listing input that has seen the registry's newer release.
    index_versions = [e.get("version") for e in kept]
    resolved = await _gather_listing_manifests(kept, _resolve_manifest_once, deadline=deadline)
    kept = [r if isinstance(r, dict) else kept[i] for i, r in enumerate(resolved)]
    for row, index_version in zip(kept, index_versions, strict=True):
        # The index may only RAISE the version: a manifest fetched from the remote
        # tip can be ahead of a lagging index, and that answer stands. An index
        # value `_version_newer` cannot parse is never newer, so it is ignored.
        if isinstance(index_version, str) and _version_newer(
            index_version, row.get("version") or "0"
        ):
            row["version"] = index_version
    detected = await _detect_installed_probe(kept, installed_map)
    rows.extend(kept)
    return rows, detected


async def list_registry() -> list[dict[str, Any]]:
    """Return all registry apps with display info and install status.

    1. Load minimal registry JSON (name, repo, branch)
    2. Load external registries from user config
    3. Fetch each app's app.json (cached, 24h TTL) for display info
    4. Run detectInstalled commands for external installs
    5. Enrich with install status from Kiro Crew's app manager
    6. Stamp server-computed trust fields (``provenance``/``verified``) and
       strip ``featured`` from external rows — see ``_apply_trust_fields``
    """
    entries = await asyncio.to_thread(_load_registry_file)

    # The catalog is the shelf, and the bundled seed is its offline snapshot.
    #
    # This runs FIRST, before the manifest fetches below, because a catalog row
    # already carries everything the list renders -- display copy, artwork, and
    # the `version` that decides whether an update is available. Applied here,
    # those rows need no per-app clone at all. Applied afterwards (which is what
    # `annotate` alone did) the clone is paid for and then overwritten.
    #
    # Seed rows LOSE a name collision when both name the same repository, because
    # the seed's four coordinate fields carry no pin: favouring it discarded every
    # published pin, since both git catalog entries are also seed entries. The seed
    # remains the fallback for when the catalog cannot be loaded at all (the
    # `except` below), which is the availability job it actually exists for. A
    # catalog row naming a DIFFERENT repository does not supersede -- see
    # `_catalog_row_supersedes_seed`.
    catalog_entries: list[dict[str, Any]] = []
    try:
        # A FRESH fetch, not `load_official_catalog` -- that reads the agent-writable
        # cache, and a cached row that MATERIALISES inventory can render with official
        # provenance and deduplicate the real same-named external row out of the
        # listing. The consent prompt would then describe an official app while the
        # name grant it produces installs the external one. The cache still feeds
        # `annotate` further down, which is display copy for rows that exist anyway
        # and skips rows carrying `_registry`.
        catalog_entries = await asyncio.to_thread(official_catalog.fetch_inventory_entries)
        if catalog_entries:
            by_name = {e.get("name"): i for i, e in enumerate(entries)}
            for row in official_catalog.inventory(catalog_entries):
                idx = by_name.get(row.get("name"))
                if idx is None:
                    entries.append(row)
                elif _catalog_row_supersedes_seed(entries[idx], row):
                    # Same app, same repo: take the catalog's row whole. It carries
                    # the pin and the curated copy; the seed carries neither.
                    # Replacing rather than overlaying `commit` onto the seed row is
                    # deliberate -- a row needs `_catalog` for the install path to
                    # honour its pin at all, and a seed row given `_catalog` would
                    # then skip the manifest fetch it depends on for display copy.
                    entries[idx] = row
                else:
                    logger.warning(
                        "catalog entry %r names a different repository than the "
                        "bundled seed (%r vs %r); keeping the seed row",
                        row.get("name"),
                        _entry_git_url(row),
                        _entry_git_url(entries[idx]),
                    )
    except official_catalog.CatalogUnavailable as exc:
        official_catalog.log_unavailable(logger, "no official catalog inventory this listing", exc)
    except Exception:  # noqa: BLE001 - degrade, never 500 the store
        # No catalog inventory this listing. That is the behaviour the store had
        # before this module existed (seed + built-ins discovered on disk), and it
        # is the right degradation: a name we cannot confirm right now must not
        # appear as an official row, because that row is what a consent grant is
        # made against.
        logger.warning("no official catalog inventory this listing", exc_info=True)

    installed = await asyncio.to_thread(list_installed_apps)
    installed_map = {a["name"]: a for a in installed}
    # Snapshot the INDEX-declared author before the manifest merge below
    # overwrites ``author`` with the repo-fetched app.json value.
    # ``_apply_trust_fields`` derives ``verified`` from this snapshot only:
    # the bundled/edition index is trusted content, the fetched manifest is
    # the app author's — a repo publishing ``"author": "kirocrew"`` in its
    # app.json must not mint the badge. Unconditional assignment also
    # neutralizes an index that pre-seeds the key itself. External rows are
    # appended AFTER this by ``_append_external_registry_apps`` and always carry
    # ``_registry``, so ``_apply_trust_fields`` drops ``_index_author`` for them
    # and never reads it — which is why the helper does not snapshot it.
    for entry in entries:
        entry["_index_author"] = entry.get("author")

    # Fetch manifests in parallel, EXCEPT for catalog rows.
    #
    # A catalog row already carries the display fields and the `version` this
    # list needs, baked at publish time from the app's own app.json by a pipeline
    # that read it once, centrally. Cloning the app's repository again to learn
    # what the catalog already told us is the per-app network cost this document
    # exists to remove -- and it is O(N) in the number of third-party apps, which
    # is exactly the number the store is meant to grow.
    #
    # Catalog rows never enter the listing's fetch queue either: one queued behind
    # slow clones would hit the deadline and be dressed from the agent-writable
    # manifest cache, over the catalog's own identity, version and permissions.
    #
    # One deadline for the whole listing, shared with the external batch below, so
    # a cold listing waits ``_LISTING_MANIFEST_BUDGET`` in all, not once per batch.
    deadline = asyncio.get_running_loop().time() + _LISTING_MANIFEST_BUDGET
    fetch_at = [i for i, e in enumerate(entries) if not _is_catalog_row(e)]
    resolved = await _gather_listing_manifests(
        [entries[i] for i in fetch_at], _resolve_manifest_once, deadline=deadline
    )
    for i, row in zip(fetch_at, resolved, strict=True):
        if isinstance(row, dict):
            entries[i] = row

    # Probe the seed/catalog rows, then append external registries at the single
    # shared merge site. Reserving every seed/catalog name means an external row
    # can only ADD a name none of them claim, which is the precedence this merge
    # site enforces.
    detected = await _detect_installed_probe(entries, installed_map)
    entries, external_detected = await _append_external_registry_apps(
        entries, {e.get("name") for e in entries}, installed_map, deadline=deadline
    )
    detected |= external_detected

    # Overlay the official catalog's curated fields LAST among the content
    # sources, so they win over a fetched manifest -- that is what curation
    # means: the catalog is ours, the manifest belongs to the app. It runs BEFORE
    # the trust stamp so `_apply_trust_fields` still derives `verified` from the
    # index-declared author snapshot, which the overlay deliberately leaves
    # alone while the document's signature is not yet checked.
    #
    # Containment, not defensiveness. This handler has no try/except above it, so
    # anything escaping the catalog step is an HTTP 500 for the WHOLE store -- and the
    # curated copy is an enhancement to a listing that is already complete without it.
    # "Anything went wrong, render what we had" is therefore the correct semantics at
    # this seam specifically, and a broad catch here is not hiding a defect: it logs
    # with a traceback, and the module's own precise guards still run first.
    #
    # Annotate from the SAME fresh entries the inventory came from, never the cache.
    #
    # Blocking the agent-writable cache from INTRODUCING a row is not enough; this
    # stops it from REWRITING one. `annotate` overlays `displayName` and `description`, which
    # are exactly what the consent modal renders, and it only skips rows carrying
    # `_registry` -- so a poisoned cache entry could re-label a freshly fetched
    # first-party row and the name-scoped grant would then execute the real app under
    # a spoofed identity. Same value, different verb, same trust boundary.
    #
    # When the fetch failed, `catalog_entries` is empty and no catalog-derived copy is
    # applied at all. That is the correct degradation: rows then render the copy their
    # own manifest supplies, which is what the store did before this module existed.
    # There is no third source to fall back to -- a second source for the same rows is
    # precisely the defect.
    if catalog_entries:
        try:
            official_catalog.annotate(entries, catalog_entries)
        except Exception:  # noqa: BLE001 - degrade, never 500 the store
            logger.warning("ignoring curated catalog copy after a failure", exc_info=True)

    trust_repositories = _trust_repository_bindings(entries, installed_map)
    return _apply_trust_fields(
        _enrich_with_install_status(entries, installed_map, detected),
        trust_repositories=trust_repositories,
    )


def _catalog_installable_rows() -> dict[str, dict[str, Any]]:
    """Catalog install rows by name, from a FRESH fetch -- never the cache.

    ``list_catalog_rows`` reads the cache under the data home, which is
    agent-writable. That is harmless while a cached row only re-dresses a row that
    exists anyway -- the posture ``annotate`` already documents -- and NOT harmless
    if a cached row could CREATE a listed row: a planted name would render with
    official provenance and deduplicate the real same-named external row out of the
    listing, so a consent prompt would describe an official app while the name grant
    it produces installs the external one.

    So the decision to LIST a catalog-only ``git`` name is authorised from the
    fetched document and never from the cache. ``fetch_inventory_entries`` is the
    only source allowed to materialise inventory, and it honours the module's
    failure memory, so an outage costs a refusal rather than a fresh timeout on
    every listing.

    Returns an empty mapping on ANY failure, which degrades the storefront to the
    seed's names -- the listing this path produced before the catalog could supply
    coordinates. Keeping the rows (rather than only their names) also lets the
    server show the exact resolved clone target in the consent dialog without a
    second network fetch.
    """
    try:
        entries = official_catalog.fetch_inventory_entries()
        return {
            row["name"]: row
            for row in official_catalog.inventory(entries)
            if isinstance(row.get("name"), str)
        }
    except official_catalog.CatalogUnavailable as exc:
        official_catalog.log_unavailable(logger, "cannot confirm catalog install coordinates", exc)
        return {}
    except Exception:  # noqa: BLE001 - degrade to the seed, never 500 the store
        logger.warning("cannot confirm the catalog's install coordinates", exc_info=True)
        return {}


async def list_catalog_apps() -> list[dict[str, Any]]:
    """Store rows built from the published catalog, enriched and trust-stamped.

    The JSON-only storefront path: when the published catalog is available its
    rows REPLACE the seed + per-app manifest fetch, so the store renders the
    published document's list and display copy. An empty result means the catalog
    was unavailable, and the caller falls back to ``list_registry`` offline.

    Install coordinates are the CATALOG's when it pins them: a ``git`` row is kept
    when the seed or an external registry names it, or when the catalog itself
    supplies validated pinned coordinates for it -- the same resolution
    ``inventory_for_install`` performs on the install path. Gating the listing on
    the seed alone made the two disagree, so a published app stayed invisible in
    the store until a release shipped a new seed -- the release-per-app cost
    ``inventory`` exists to remove. The row still carries no clone URL of its own;
    install resolves the coordinates by name. ``verified`` stays ``False`` for
    non-builtin rows until the catalog signature is checked, so this path never
    mints the first-party badge from a document trusted only as far as TLS.

    User-configured external registries (``config.registries``) are appended here
    too, through the same ``_append_external_registry_apps`` merge site
    ``list_registry`` uses, so they surface whether or not the catalog is
    reachable and are enriched, probed, and trust-stamped identically on both
    paths. A catalog/seed/builtin row WINS a name collision — external rows only
    ADD apps no catalog or seed name claims — and only external rows pay the
    per-app manifest fetch. The reserved names include EVERY catalog row name,
    snapshotted before the ``git``-installability filter below drops a
    not-yet-installable ``git`` row, so an external row can never shadow a name
    install resolves by (which would point install-by-name at the wrong repo).
    A ``builtin`` row naming a builtin this build cannot register is dropped the
    same way, and keeps its reservation the same way.

    Edition rows (the ``AppsLoader.registry_rows`` seam) are added to the
    published list on the same ADD-only terms ``_load_registry_file`` adds them to
    the seed: a catalog row or a bundled seed row wins a name collision, the first
    of two edition rows sharing a name wins, and the filters below judge them like
    any other row.
    Replacing the seed with the catalog would otherwise drop every edition row
    whenever the catalog is reachable. They carry no display copy of their own,
    so like external rows they pay the manifest fetch, and they are probed with
    ``detectInstalled`` -- the same treatment ``list_registry`` gives them.
    """
    # Off the event loop: the first call after a cache expiry does network I/O.
    rows = await asyncio.to_thread(official_catalog.list_catalog_rows)
    if not rows:
        return []
    # One manifest deadline for the whole listing, shared by the edition batch and
    # the external batch, so a cold listing waits ``_LISTING_MANIFEST_BUDGET`` in all.
    deadline = asyncio.get_running_loop().time() + _LISTING_MANIFEST_BUDGET
    installable = await asyncio.to_thread(_load_registry_file)
    seed_by_name = {
        e["name"]: e for e in installable if isinstance(e, dict) and isinstance(e.get("name"), str)
    }
    seen = {row.get("name") for row in rows}
    rows = list(rows)
    edition_rows: list[dict[str, Any]] = []
    for row in await asyncio.to_thread(_edition_registry_rows):
        name = row.get("name")
        if name in seen:
            continue
        seen.add(name)
        # Install-by-name resolves through ``_load_registry_file``, where a bundled
        # seed row wins a same-name edition row. List the edition row only when it
        # is the row its name installs, or its card would show one app and Install
        # another. Its own names cannot simply be reserved: the merged seed already
        # carries every surviving edition row, so that would drop them all.
        seed = seed_by_name.get(name)
        if seed is not None and seed != row:
            continue
        edition_rows.append(dict(row))
    if edition_rows:
        # An edition row is a bare ``app-registry.json`` row (name and source
        # coordinates, no display copy), so it is dressed exactly as
        # ``list_registry`` dresses it offline: the index author is snapshotted
        # before the manifest merge overwrites ``author``, and display copy and
        # ``version`` come from the app's own app.json.
        for row in edition_rows:
            row["_index_author"] = row.get("author")
        resolved_edition = await _gather_listing_manifests(
            edition_rows, _resolve_manifest_once, deadline=deadline
        )
        edition_rows = [
            r if isinstance(r, dict) else edition_rows[i] for i, r in enumerate(resolved_edition)
        ]
        rows.extend(edition_rows)
    installable_names = set(seed_by_name)
    # Reserve every catalog name BEFORE the git filter, plus every seed name, so
    # an external row can never shadow a catalog/seed name — including a catalog
    # `git` row filtered out here for not being installable yet, whose name
    # install still resolves by.
    reserved_names: set[Any] = {row.get("name") for row in rows} | installable_names
    # A `git` row the seed does not name is STILL installable when the catalog
    # pins it -- that is exactly what `inventory_for_install` resolves on the
    # install path. Asking only the seed made the two resolvers disagree: install
    # accepted a catalog-only row while the storefront dropped it, so a published
    # app was unlistable, and therefore undiscoverable, until a release shipped a
    # new seed.
    #
    # Only paid when it can change the answer. With every `git` row already seeded
    # the fetch cannot unlock anything, so the storefront's hot path keeps costing
    # one cached read.
    #
    # The fresh fetch and the external-registry rows do not depend on each other:
    # the external rows are deduplicated against ``reserved_names``, which is
    # settled above and never reads the fetch. So the two run at the same time,
    # and the listing waits for the slower one instead of for both in turn.
    needs_fresh_installable = any(
        row.get("source", {}).get("type") == "git" and row.get("name") not in installable_names
        for row in rows
    )

    async def _fresh_installable_rows() -> dict[str, dict[str, Any]]:
        if not needs_fresh_installable:
            return {}
        return await asyncio.to_thread(_catalog_installable_rows)

    installed = await asyncio.to_thread(list_installed_apps)
    installed_map = {a["name"]: a for a in installed}
    fresh_installable, (external_rows, external_detected) = await asyncio.gather(
        _fresh_installable_rows(),
        _append_external_registry_apps([], reserved_names, installed_map, deadline=deadline),
    )
    installable_names |= set(fresh_installable)
    rows = [
        row
        for row in rows
        if row.get("source", {}).get("type") != "git" or row.get("name") in installable_names
    ]
    # A `builtin` row is only installable when this build ships that builtin, so a
    # catalog ahead of this gateway would otherwise render an Install that cannot work.
    if any(row.get("source", {}).get("type") == "builtin" for row in rows):
        shipped = await asyncio.to_thread(shipped_builtin_names)
        rows = [
            row
            for row in rows
            if row.get("source", {}).get("type") != "builtin" or row.get("name") in shipped
        ]

    # Catalog display rows intentionally carry no clone URL. Resolve the
    # consent target from the same install coordinates name-only install uses:
    # a bundled seed wins a different-repository catalog collision, while a
    # catalog-only row uses the freshly fetched pin row above.
    resolved_repositories: dict[str, str] = {}
    for row in rows:
        if row.get("source", {}).get("type") != "git":
            continue
        name = row.get("name")
        if not isinstance(name, str):
            continue
        install_row = seed_by_name.get(name) or fresh_installable.get(name)
        resolved_repositories[name] = _entry_git_url(install_row) if install_row is not None else ""

    # Probed like every seed row is offline, so an edition app installed outside
    # the app manager reads installed on either path.
    edition_names = {row.get("name") for row in edition_rows}
    detected = await _detect_installed_probe(
        [row for row in rows if row.get("name") in edition_names], installed_map
    )
    rows.extend(external_rows)
    detected |= external_detected
    trust_repositories = _trust_repository_bindings(rows, installed_map, resolved_repositories)
    return _apply_trust_fields(
        _enrich_with_install_status(rows, installed_map, detected),
        trust_repositories=trust_repositories,
    )


def get_server_platform() -> dict[str, str]:
    """Return the server's platform info for frontend compatibility checks."""
    from kiro_crew.apps.manifest import PlatformConfig

    return {"os": PlatformConfig.current_os(), "arch": _platform.machine()}


def _seed_row(name: str) -> dict[str, Any] | None:
    """The bundled seed row named *name*, if this wheel shipped one."""
    for entry in _load_registry_file():
        if isinstance(entry, dict) and entry.get("name") == name:
            return entry
    return None


def _resolve_registry_row(name: str) -> tuple[dict[str, Any] | None, str]:
    """Resolve *name* to an installable row, or a refusal reason.

    Searches the official catalog first, then the bundled seed, then external
    registry caches. Returns ``(row, reason)``; a non-empty *reason* means the
    caller must REFUSE and must not substitute another row.

    **"The catalog says there is no pin" and "I could not ask the catalog" are
    different answers, and collapsing them is a security defect.** A seeded
    official app has a published pin, so falling back to its branch-only seed row
    on a lookup failure installs a mutable branch tip while the store claims the
    app is pinned -- the pin silently not applying, which is this path's one
    quiet-yet-"successful" failure mode. So a lookup FAILURE with a seed row
    present refuses, while an authoritative "no catalog row" keeps using the seed.

    The availability cost is bounded and small: an install already requires the
    network to clone, so the only window this closes is "catalog host unreachable
    while the git host is reachable". Refusing there is the same choice made for
    the coordinate cache (never read for install) and for existing checkouts
    (never reused) -- a security property that holds only when the network
    cooperates is not one anybody can reason about.
    """
    seed_row = _seed_row(name)

    catalog_row: dict[str, Any] | None = None
    catalog_failed = False
    no_install_source = False
    try:
        catalog_row = official_catalog.inventory_for_install(name)
    except official_catalog.CatalogNoInstallSource:
        # The catalog answered: it lists this app with no install coordinates.
        # Still a refusal (the catalog is curating the name), but not an outage.
        catalog_failed = True
        no_install_source = True
        logger.warning("official catalog lists the app without install coordinates")
    except official_catalog.CatalogUnavailable:
        catalog_failed = True
        # The caller may be classifying a config-derived grant name, and catalog
        # exceptions may include source coordinates.  Neither belongs in logs;
        # the fixed classification is enough to explain the fail-closed branch.
        logger.warning("official catalog coordinate lookup is unavailable")
    except Exception:  # noqa: BLE001 - fail closed: an unexpected error is not "no row"
        catalog_failed = True
        logger.warning("official catalog coordinate lookup failed unexpectedly")

    if catalog_row is not None and (
        seed_row is None or _catalog_row_supersedes_seed(seed_row, catalog_row)
    ):
        # The catalog row carries the pin and the curated copy; a same-repo seed row
        # carries neither, so it does not win. Deferring to it is what made every
        # published pin unreachable on the install path.
        return catalog_row, ""

    if catalog_failed:
        # Before ANY fallback, seed or external. Without the catalog we cannot know
        # whether this name is a catalog app, and app trust is keyed by name: a
        # same-named external registry row would install a different repository's
        # code under a name the owner already permitted for execution. The local
        # cache cannot be consulted to decide -- it is agent-writable, which is the
        # surface `inventory_for_install` refuses to read in the first place.
        if no_install_source:
            return None, (
                "the official catalog lists the requested app but gives it no "
                "install source, so it cannot be installed from the registry yet "
                "— refusing to resolve it from another source."
            )
        detail = (
            "is bundled and may carry an official commit pin"
            if seed_row is not None
            else "may be an official catalog app"
        )
        return None, (
            f"the requested app {detail}, but the official catalog could not be "
            "reached to confirm it — refusing to resolve it from another source. "
            "Retry when the catalog is reachable."
        )

    if seed_row is not None:
        return seed_row, ""
    return _external_registry_row(name), ""


def get_registry_app(name: str) -> dict[str, Any] | None:
    """Look up a registry app by name (synchronous, for internal use).

    Returns the row, or ``None`` when no source offers *name*.

    RAISES :class:`official_catalog.CatalogUnavailable` when resolution was refused
    because the catalog could not be consulted. Raising rather than returning None is
    what lets the refusal keep its reason while this stays the single lookup the
    install path goes through: a returned None is indistinguishable from "no such
    app", and re-deriving the difference in the caller costs a second catalog fetch
    and stops being sound as soon as the refusal covers more than one case.

    Blocking (reads the bundled file, fetches the catalog over HTTPS, and reads
    external index caches) — call it off the event loop.
    """
    row, refusal = _resolve_registry_row(name)
    if refusal:
        raise official_catalog.CatalogUnavailable(refusal)
    return row


def resolve_installed_trust_repository(
    app: dict[str, Any],
    *,
    registry_entry: dict[str, Any] | None = None,
    allow_registry_lookup: bool = True,
) -> tuple[bool, str]:
    """Resolve the repository an installed app's trust prompt must bind to.

    New registry installs persist ``sourceUrl`` and are bound directly to that
    immutable install provenance.  Older installs predate that field, but retain
    the ``registry:<name>`` source marker; for those records, resolve the same
    current authoritative row a legacy update would use.  A marketplace install
    (``source = "market:<ref>@<n>"``) binds to ``market:<ref>``, so a grant
    recorded for local-folder code never covers it.  A genuinely local or
    self-registered app has neither form of registry provenance and remains a
    valid repository-less app.

    The boolean distinguishes that legitimate local case from a legacy registry
    record whose current source cannot be resolved.  Callers that grant execution
    trust must refuse the latter rather than silently creating a name-only grant.
    A caller that already resolved an authoritative storefront row can pass it as
    *registry_entry*, avoiding duplicate blocking catalog I/O while keeping the
    same coordinate precedence. ``CatalogUnavailable`` intentionally propagates
    when this function must perform the lookup itself, so a caller can fail closed.

    Runtime admission passes ``allow_registry_lookup=False``.  A legacy registry
    record without durable ``sourceUrl`` provenance is then unresolved instead of
    synchronously consulting the catalog from a request/startup event loop.  The
    storefront/grant path remains the only caller that may perform that blocking
    migration lookup, and already offloads it.
    """
    # Imported here so the registry facade's star import gains no new names.
    from kiro_crew.apps.market_source import is_market_source, market_trust_coordinate

    source = app.get("source", "")
    if is_market_source(source):
        # A marketplace app binds its grant to its listing, never to a local
        # folder: a non-empty coordinate is what keeps an ``apps_trusted_local``
        # grant from covering it. A malformed marker is unresolved, so the
        # grant path refuses instead of recording a local grant.
        coordinate = market_trust_coordinate(source)
        return bool(coordinate), coordinate

    source_url = app.get("sourceUrl", "")
    source_url = source_url if isinstance(source_url, str) else ""
    if _git_target_is_unsupported(source_url):
        return False, ""
    repository = _grant_repository(source_url)
    if repository:
        return True, repository

    if not isinstance(source, str) or not is_registry_source(source):
        return True, ""

    name = app.get("name", "")
    if not isinstance(name, str) or not name:
        return False, ""
    if registry_entry is None and not allow_registry_lookup:
        return False, ""
    entry = registry_entry if registry_entry is not None else get_registry_app(name)
    if entry is None:
        return False, ""
    entry_url = _entry_git_url(entry)
    if _git_target_is_unsupported(entry_url):
        return False, ""
    repository = _grant_repository(entry_url)
    return bool(repository), repository


def _external_registry_row(name: str) -> dict[str, Any] | None:
    """The first row named *name* from an owner-configured external registry cache.

    Separate from the catalog/seed resolution above because these rows are a
    different trust class: they carry ``_registry``, which flips provenance and is
    attached here at the lookup boundary so a stale cache cannot omit it.
    """
    for reg in _effective_registries():
        cache_name = _external_registry_cache_identity(reg)
        public_name = _public_registry_name(reg)
        cached = _read_external_registry_cache(cache_name, ignore_ttl=True)
        if cached:
            for entry in cached:
                if entry.get("name") == name:
                    # Repair a stale cache's branch before install reads it.
                    _apply_configured_branch([entry], reg)
                    # Old cache files may predate persisted origin tags. Restore
                    # the authoritative discriminator at the lookup boundary so
                    # privacy gates never mistake a custom source for official.
                    return {**entry, "_registry": public_name}
    return None


def _registry_app_candidates(name: str) -> list[dict[str, Any]]:
    """Every catalog row named *name*: bundled first, then each configured
    registry in config order.

    :func:`get_registry_app` returns only the FIRST match, which is precisely
    what lets a same-named row from another source answer for an app installed
    from somewhere else.  Provenance-pinned resolution needs the full candidate
    set so it can select the row the app is actually pinned to.
    """
    candidates = [
        entry
        for entry in _load_registry_file()
        if isinstance(entry, dict) and entry.get("name") == name
    ]
    # The catalog is an inventory source, so it must appear here too. An app
    # installed from a catalog-only row records its provenance, and provenance-
    # pinned resolution then looks for a candidate offering that same source: a
    # candidate set that omits the catalog refuses EVERY later update of exactly
    # the apps this inventory exists to make installable.
    try:
        row = official_catalog.inventory_for_install(name)
        if row is not None:
            # REPLACE the equivalent seed candidates, do not merely outrank them.
            #
            # Ordering alone is not enough because provenance matching compares the
            # recorded source URL EXACTLY: an app installed when the seed's URL had no
            # `.git` suffix does not match a catalog URL that has one, so the match
            # walks past the catalog row and takes the retained seed -- delivering a
            # branch-tip update for an app the store presents as pinned. Ordering only
            # helped in the case that never needed help (URLs already identical).
            #
            # Replacing also keeps this path consistent with `_resolve_registry_row`,
            # where the catalog row wins outright; two resolvers disagreeing about the
            # same collision is how one of them ends up wrong.
            superseded = [c for c in candidates if _catalog_row_supersedes_seed(c, row)]
            if superseded:
                candidates = [c for c in candidates if c not in superseded]
                candidates.insert(0, row)
            else:
                candidates.append(row)
    except official_catalog.CatalogUnavailable:
        # Raised, not swallowed into an empty set: the caller must be able to tell
        # "the catalog could not be asked" from "no candidate offers this source",
        # or an outage reads as a source mismatch. Raising still offers nothing and
        # still reaches no external cache below.
        raise
    except Exception:  # noqa: BLE001 - a failed lookup is not "no pin"; see below
        # A seed candidate names the SAME repository as the catalog row it shadows,
        # so provenance-pinned resolution would accept it and deliver a branch-tip
        # update for an app the store says is pinned. With the pin unknowable, the
        # seed candidates are dropped rather than offered.
        logger.warning(
            "official catalog lookup failed for %r; refusing to offer any candidate "
            "rather than resolving an update from an unconfirmed source",
            name,
            exc_info=True,
        )
        # Return immediately. Clearing the seed candidates and then falling through
        # to the external caches below still let a same-named external row answer --
        # and a tampered cache row missing its `_registry` marker reads as official,
        # so a provenance match would install an unpinned branch with the OWNER's
        # credentials. `_resolve_registry_row` already refuses before any fallback;
        # this is its sibling and must refuse the same way.
        return []
    for reg in _effective_registries():
        cached = _read_external_registry_cache(
            _external_registry_cache_identity(reg), ignore_ttl=True
        )
        for entry in cached or []:
            if isinstance(entry, dict) and entry.get("name") == name:
                _apply_configured_branch([entry], reg)
                # The registry a row came from is decided here, by which index it
                # was read out of. A tag the cache file carries is not evidence:
                # the file is agent-writable, and provenance matching would read
                # a forged tag as the row's source.
                candidates.append({**entry, "_registry": _public_registry_name(reg)})
    return candidates


def _pinned_registry_entry(name: str, meta: dict[str, Any]) -> dict[str, Any] | None:
    """Select the catalog row an installed app's recorded provenance pins it to.

    A row matches only when BOTH the clone URL and the originating registry id
    equal what was recorded at install time, so neither a row that reuses the
    name on a different repo nor a different registry publishing the same
    name/URL pair can stand in for the pinned source.  The one exception is an
    app that moved between two build-pinned registries; see
    :func:`_moved_between_pinned_registries`.  Returns None when no candidate
    matches; raises :class:`official_catalog.CatalogUnavailable` when the
    official catalog could not be consulted to build the candidate set.
    """
    want_url = str(meta.get("sourceUrl", "") or "")
    want_registry = str(meta.get("sourceRegistry", "") or "")
    candidates = _registry_app_candidates(name)
    for entry in candidates:
        # Credentials select how git fetches the source, not which one, so rotating
        # them must not strand an update. Any other change to the URL text (a ``.git``
        # suffix too) may name another repository, so it is not the recorded source.
        if not _same_git_url_text(_entry_git_url(entry), want_url):
            continue
        current_registry = str(entry.get("_registry", "") or "")
        if current_registry != want_registry and not _same_git_target(
            current_registry, want_registry
        ):
            continue
        return entry
    reseed = _seed_respelled_by_catalog(name, candidates, want_url, want_registry)
    if reseed is not None:
        return reseed
    return _moved_between_pinned_registries(name, candidates, want_url, want_registry)


def _seed_respelled_by_catalog(
    name: str,
    candidates: list[dict[str, Any]],
    want_url: str,
    want_registry: str,
) -> dict[str, Any] | None:
    """The catalog row for an app installed from a bundled seed the catalog respelled.

    An app installed while only the bundled seed listed it records the seed's URL.
    When the official catalog later lists the app under a loosely-equal spelling (a
    ``.git`` suffix), :func:`_registry_app_candidates` drops the seed row in favour
    of the catalog row (``_catalog_row_supersedes_seed``), so the exact-text match
    above finds nothing and the app would never update again. It is still the app
    the seed named and the user consented to, so resolve it to the catalog row for
    its pin and metadata, but fetch from the recorded ``sourceUrl``: a respelled URL
    is never fetched without fresh consent.
    """
    if want_registry:
        # Seed and catalog rows are bundled and carry no registry id; a recorded
        # external registry is not this case.
        return None
    seed_rows = [
        entry
        for entry in _load_registry_file()
        if isinstance(entry, dict)
        and entry.get("name") == name
        and _same_git_url_text(_entry_git_url(entry), want_url)
    ]
    if not seed_rows:
        return None
    for entry in candidates:
        if entry.get("_registry"):
            # Only a bundled catalog row supersedes a seed row.
            continue
        if any(_catalog_row_supersedes_seed(seed, entry) for seed in seed_rows):
            # Keep the catalog's pin and metadata; fetch from the consented URL.
            return {**entry, "gitUrl": want_url, "repo": want_url}
    return None


def _moved_between_pinned_registries(
    name: str,
    candidates: list[dict[str, Any]],
    want_url: str,
    want_registry: str,
) -> dict[str, Any] | None:
    """The row for an app whose listing moved from one build-pinned registry to another.

    Only reached when no row matches the recorded source exactly. Without it,
    every existing install of a moved app refuses all later updates, and
    installing it again is refused for the same reason, so the only way out is
    uninstall and reinstall. :func:`_is_pinned_registry_move` decides which moves
    qualify; each candidate's ``_registry`` is stamped from the index it was read
    from, so a cache file cannot claim to be a pinned registry. The repository
    must still match exactly. Execution trust is bound to the repository, so it
    carries over.

    The install that consumes this row records the new registry as the app's
    source, so the move is accepted once and the record then matches exactly.
    """
    for entry in candidates:
        current = str(entry.get("_registry", "") or "")
        if not _is_pinned_registry_move(want_registry, current):
            continue
        if not _same_git_url_text(_entry_git_url(entry), want_url):
            continue
        logger.info(
            "app %r: recorded registry %r no longer lists it; resolving to pinned registry %r",
            name,
            want_registry,
            current,
        )
        return entry
    return None


def _resolve_install_entry(name: str) -> tuple[dict[str, Any] | None, str]:
    """Resolve the catalog row that ``install_from_registry`` may act on.

    Fresh installs — and legacy records that predate provenance capture, which
    carry only the bare ``registry:<name>`` marker — keep the historical
    first-match-wins :func:`get_registry_app` lookup, so no migration is needed
    and today's behaviour is unchanged for them.  An installed app that DOES
    carry provenance is pinned to it: its update must come from the source it was
    installed from, never from whichever same-named row happens to resolve first.

    Blocking (reads installed metadata, config, and index caches) — call it off
    the event loop.  Returns ``(entry, error)``; a non-empty *error* means the
    caller must refuse, and must NOT fall back to a bare-name lookup.
    """
    meta = get_app(name) or {}
    pinned_url = str(meta.get("sourceUrl", "") or "")
    if not pinned_url:
        try:
            # The install itself: one bad store-listing response must not
            # refuse this click from memory without a real fetch attempt.
            with official_catalog.install_attempt():
                return get_registry_app(name), ""
        except official_catalog.CatalogUnavailable as exc:
            # A refusal, not an absence: report the cause so the user is not sent
            # looking for a missing app during a catalog outage.
            return None, str(exc)
    try:
        # The update itself, so the same real-fetch rule as the install above.
        with official_catalog.install_attempt():
            entry = _pinned_registry_entry(name, meta)
    except official_catalog.CatalogNoInstallSource:
        return None, (
            "the official catalog lists the requested app but gives it no "
            "install source, so it cannot be updated from the registry yet "
            "— refusing to update it from another source."
        )
    except official_catalog.CatalogUnavailable:
        # Fixed text, as in `_resolve_registry_row`: the exception can quote the
        # name and the fetched document, and this reason is returned and SEL-logged.
        logger.warning("official catalog lookup for a pinned update is unavailable")
        return None, (
            "the official catalog could not be reached to confirm the requested "
            "app's recorded source — refusing to update it from another source. "
            "Retry when the catalog is reachable."
        )
    if entry is None:
        # ``pinned_url`` can contain clone credentials. It is comparison state,
        # never API/audit text: the caller returns and SEL-logs this reason.
        return None, (
            f"app {name!r} has no registry entry that matches its recorded source "
            "— refusing to update it from a different source"
        )
    return entry, ""


def _external_registry_app_by_repo(repo: str) -> dict[str, Any] | None:
    """Look up an app entry by repo across the user's external (federated)
    registries, reading local sync caches only (``ignore_ttl`` so a stale index
    still resolves) — never fetches, so it is safe to call from the per-request
    blob-proxy worker. Fails open to ``None``."""
    try:
        for reg in _effective_registries():
            cached = _read_external_registry_cache(
                _external_registry_cache_identity(reg), ignore_ttl=True
            )
            for entry in cached or []:
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("repo"), str)
                    and _same_git_target(entry["repo"], repo)
                ):
                    _apply_configured_branch([entry], reg)
                    return entry
    except Exception:  # fail open: branch resolution must never break blob serving
        logger.debug("_external_registry_app_by_repo: read failed", exc_info=True)
    return None


def get_registry_app_by_repo(repo: str) -> dict[str, Any] | None:
    """Look up a registry app by repo name (for blob proxy branch lookup).

    Searches the bundled registry first, then the user's external (federated)
    registries — matching ``known_registry_repos()``'s union — so an
    external-registry app pinned to a non-``main`` branch resolves the correct
    ref in the ``/api/apps/blob`` branch fallback instead of silently 403ing.
    """
    for entry in _load_registry_file():
        if isinstance(entry.get("repo"), str) and _same_git_target(entry["repo"], repo):
            return entry
    return _external_registry_app_by_repo(repo)


def is_registry_source(source: str) -> bool:
    """Check if a source string indicates a registry-installed app."""
    return source.startswith(SOURCE_REGISTRY_PREFIX)


def registry_name_from_source(source: str) -> str:
    """Extract the app name from a ``registry:<name>`` source string."""
    return source[len(SOURCE_REGISTRY_PREFIX) :]


def _external_registry_repos() -> set[str]:
    """Repo names of apps in the user's configured external (federated) registries.

    Reads each registry index from the local sync cache only (``ignore_ttl`` so a
    stale index still resolves) — never fetches, so it is safe to call from the
    per-request blob-proxy worker thread. Fails open to an empty set; the caller
    treats these as additive to the bundled allowlist.
    """
    repos: set[str] = set()
    try:
        for reg in _effective_registries():
            cached = _read_external_registry_cache(
                _external_registry_cache_identity(reg), ignore_ttl=True
            )
            for entry in cached or []:
                if isinstance(entry, dict) and isinstance(entry.get("repo"), str) and entry["repo"]:
                    repos.add(_strip_git_target_userinfo(entry["repo"]))
    except Exception:  # fail open: the allowlist must never break blob serving
        logger.debug("_external_registry_repos: read failed", exc_info=True)
    return repos


def known_registry_repos() -> set[str]:
    """Repo names trusted by the ``/api/apps/blob`` SSRF gate.

    Union of the bundled registry and the user's external (federated)
    registries — external-registry apps resolve an ``/api/apps/blob`` iconUrl,
    so their repos must be allowlisted here or the App Store icon 403s.
    """
    bundled = {
        _strip_git_target_userinfo(e["repo"])
        for e in _load_registry_file()
        if isinstance(e.get("repo"), str) and e["repo"]
    }
    return bundled | _external_registry_repos()
