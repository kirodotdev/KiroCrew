"""Registering and managing sources: list, add, rename, delete, pause, confirm, resume.

Also the native folder picker, a folder source's file list with its retry and skip
routes, and ``GET /api/knowledge/config``.

Served through :mod:`kiro_crew.dashboard.handlers.knowledge`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import weakref
from functools import partial
from os.path import normcase
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, NamedTuple, cast

from aiohttp import web

from kiro_crew import _sqlite_compat, platform_compat
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_dashboard_request,
    require_owner_for_dashboard_caller,
    string_field_error,
)
from kiro_crew.dashboard.handlers.files import (
    _path_probe_stall_key,
    _PathProbeBusy,
    _probe_busy_response,
    _run_path_probe,
)
from kiro_crew.dashboard.handlers.knowledge_access import (
    _audited_write,
    _sel_log,
    _store,
    _task_registry,
    _track_scan_task,
    audience_bot_choices,
    audience_bot_names,
    caller_hides_source,
    caller_scope,
    hidden_source_refusal,
    requested_audience,
)
from kiro_crew.dashboard.handlers.knowledge_sync import (
    DocIngestHostsUnavailable,
    _add_source_unique,
    _doc_ingest_hosts,
    _hosts_unavailable_response,
    _ingest_local_file_task,
    _is_syncable,
    _source_row,
    _url_refusal_response,
)
from kiro_crew.dashboard.origin import is_direct_local_request
from kiro_crew.knowledge.folder_watcher import max_files_prop  # noqa: F401 -- the facade serves it
from kiro_crew.knowledge.folder_watcher import (
    estimate_scan_cost,
    folder_chunk_budget,
    scan_max_files,
    walk_filters,
)
from kiro_crew.knowledge.ingestion import _redact
from kiro_crew.knowledge.kiroignore import MAX_RULES
from kiro_crew.knowledge.partial_index import partial_documents, partial_sources
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.spend import (  # noqa: F401 -- the knowledge facade serves source_spend
    source_progress,
    source_spend,
)
from kiro_crew.knowledge.store import AUTO_REGISTRATION_RETIRED_PROP
from kiro_crew.knowledge.url_fetch import url_fetch_refusal
from kiro_crew.security import as_written_refusal, is_sensitive_path
from kiro_crew.shared_crew.teammate_access import (
    REQ_UNSCANNED_SOURCE_ONLY,
    source_awaits_first_scan,
)

if TYPE_CHECKING:
    # Type-only: importing the module at runtime would load boto3 at gateway
    # boot, which the lazy connector proxy in knowledge_lifecycle exists to avoid.
    from kiro_crew.knowledge.connectors.bedrock_kb import BedrockKBConnector

logger = logging.getLogger("kiro_crew.dashboard.handlers.knowledge")


# Max length for a user-editable source display name (rename endpoint).
_MAX_SOURCE_NAME_LEN = 200

# Ceilings on a folder source's ``ignore_patterns`` at write time. Every scan
# matches every pattern against every file, so an unbounded list costs each
# sweep. The count matches ``.kiroignore``'s rule cap. A stored list over
# either cap still loads; only new writes are refused.
_MAX_IGNORE_PATTERNS = MAX_RULES
_MAX_IGNORE_PATTERN_LEN = 1024


def _ignore_patterns_limit_error(patterns: list[str]) -> str | None:
    """The limit a list of ignore patterns breaks, else None."""
    if len(patterns) > _MAX_IGNORE_PATTERNS:
        return f"ignore_patterns can hold at most {_MAX_IGNORE_PATTERNS} patterns"
    if any(len(p) > _MAX_IGNORE_PATTERN_LEN for p in patterns):
        return f"each ignore pattern must be {_MAX_IGNORE_PATTERN_LEN} characters or fewer"
    return None


def _create_source_audited(store, source_type: str, **kwargs) -> tuple[str, bool]:
    """:func:`_add_source_unique`, auditing only a row this call created."""
    sid, created = _add_source_unique(store, source_type=source_type, **kwargs)
    if created:
        _sel_log("source.add", source_id=sid, source_type=source_type)
    return sid, created


def _reclaim_rowless_attestations(store, consent_mod, recorded) -> int:
    """Revoke each Bedrock attestation whose ``sources`` row is gone; the count.

    Called by the add route when the attested population is full. The delete
    route answers 404 for a missing row, so an attestation whose row was
    removed outside the dashboard routes has no other way out and would hold
    one of the registration slots for good. A row minted under that id later
    is unattested, as after a delete through the route. Sync (sqlite and the
    consent store's file lock); the caller holds ``target_change_lock`` on a
    worker thread.
    """
    reclaimed = 0
    for sid in recorded:
        if _source_row(store, sid) is not None:
            continue
        if consent_mod.revoke_source_attestation(sid):
            _sel_log("source.attestation_reclaim", source_id=sid, reason="row_missing")
            reclaimed += 1
    return reclaimed


def _taken_for_other_readers() -> web.Response:
    """409 for a uri another reader's source holds, naming neither the row nor its uri."""
    return web.json_response(
        {
            "error": "This place is already a source here. It cannot be added again.",
            "code": "source_exists_for_other_reader",
        },
        status=409,
    )


def _source_exists_response(source_type: str, source_id: str) -> web.Response:
    """The 409 for a uri that already has a row: same code and id for every type.

    A ``bedrock_kb`` row can exist and still be dark: a grant confirmed for
    another account leaves its attestation outside ``attested_sources``, and
    re-adding the same knowledge base lands here, where only a row the add
    CREATES is attested. So that type's text names the recovery that does
    work -- the owner-only delete revokes the attestation with the row, and a
    fresh add validates, inserts and attests -- rather than a re-add that
    can never re-attest. Every other type keeps the plain text.
    """
    error = "source already exists"
    if source_type == "bedrock_kb":
        error = (
            "A source for these knowledge bases is already registered. If it "
            "stopped returning results after the AWS account changed, remove "
            "it and add it again."
        )
    return web.json_response({"error": error, "id": source_id, "code": "source_exists"}, status=409)


def _folder_spellings(plain: str, sep: str, altsep: str | None) -> list[str]:
    """Spellings that name the folder ``plain`` (``str(Path(uri))``) lexically.

    ``<dir>``, ``<dir><sep>`` and ``<dir><sep>.``, once with each separator the
    platform accepts, so on Windows ``C:/x/`` matches a later ``C:\\x``. A path
    mixing both separators in its body is not among them; on Windows
    ``_folder_source_row`` folds separators as well as letter case, which
    matches it there. A bare Windows drive (``C:``) is a drive-relative path, so
    it gets no separator: ``C:\\`` is the drive root.
    """
    if sep == "\\" and plain.endswith(":") and PureWindowsPath(plain).drive == plain:
        return [plain]
    out: list[str] = []
    for s in (sep, altsep):
        if s:
            base = plain.replace(sep, s)
            out += [base, base + s, base + s + "."]
    return list(dict.fromkeys(out))


def _folder_source_row(store, spellings: list[str]) -> dict | None:
    """The oldest source whose uri is one of *spellings* under ``normcase``, in one off-loop take.

    ``normcase`` is the platform's path fold: on Windows it folds letter case and
    separators, so ``D:\\Notes`` and ``d:/notes`` are one folder; on POSIX it
    returns its argument unchanged, so only an exact spelling matches there.
    """
    wanted = {normcase(s) for s in spellings}
    rows = store.db.execute("SELECT id, uri FROM sources ORDER BY created_at, id").fetchall()
    return next((dict(r) for r in rows if normcase(r["uri"]) in wanted), None)


def _set_file_state(store, source_id: str, file_path: str, status: str) -> bool:
    """Reset one scanned file to *status* and clear its error, in one off-loop take.

    One take per logical write, for the reason ``_set_sync_status`` documents.
    A ``scanning`` row is left alone and answers ``False``: the read owns it
    until its terminal write, which would overwrite this one.
    """
    store.db.execute("BEGIN IMMEDIATE")
    try:
        row = store.db.execute(
            "SELECT status FROM folder_file_state WHERE source_id = ? AND file_path = ?",
            (source_id, file_path),
        ).fetchone()
        written = row is None or row["status"] != "scanning"
        if written:
            store.db.execute(
                "UPDATE folder_file_state SET status = ?, error_message = NULL "
                "WHERE source_id = ? AND file_path = ?",
                (status, source_id, file_path),
            )
        store.db.execute("COMMIT")
    except BaseException:
        _sqlite_compat.rollback_if_open(store.db)
        raise
    return written


def _resolved_filter(uri_filter: str) -> str:
    """The ``?uri=`` filter in the spelling add_source stores a local path under.

    add_source keeps ``Path(uri).resolve()`` for every non-remote uri, so the
    filter folds a local path the same way (on Windows: separators, drive
    letter case, ``.`` and ``..``). A remote uri, a UNC or extended-length
    prefix (which add_source refuses before resolving, as resolving one on
    Windows reaches the network), or a path that cannot be resolved, is
    compared as typed.
    """
    if uri_filter.startswith(_REMOTE_URI_PREFIXES):
        return uri_filter
    if len(uri_filter) >= 2 and uri_filter[0] in ("\\", "/") and uri_filter[1] in ("\\", "/"):
        return uri_filter
    try:
        return str(Path(uri_filter).resolve())
    except (OSError, RuntimeError, ValueError):
        return uri_filter


def _source_rows(store, uri_filter: str | None) -> list:
    """The sources listing with per-source item counts, in one off-loop take.

    Sync on purpose: the dashboard polls the sources list while a source is
    syncing -- exactly the window in which the knowledge DB is contended --
    and the LEFT JOIN aggregates over ``items``, which grows without bound.
    The caller dispatches this to a worker thread; ``store.db`` is
    thread-local, so the thread gets its own connection.

    ``item_count`` is the distinct items a source holds, owned or through a
    ``source_locations`` row (a duplicate collapse leaves the source a location
    of the surviving copy): the union ``source_counts`` and the items list use,
    with no status filter, so an item held both ways counts once.
    """
    head = (
        "SELECT s.*, COALESCE(c.cnt, 0) AS item_count FROM sources s "
        "LEFT JOIN (SELECT sid, COUNT(*) AS cnt FROM ("
        "SELECT source_id AS sid, id AS item_id FROM items WHERE source_id IS NOT NULL "
        "UNION SELECT sl.source_id, sl.item_id FROM source_locations sl "
        "JOIN items i ON i.id = sl.item_id) GROUP BY sid) c ON s.id = c.sid "
    )
    if uri_filter:
        return store.db.execute(
            head + "WHERE s.uri IN (?, ?) ORDER BY s.updated_at DESC",
            (uri_filter, _resolved_filter(uri_filter)),
        ).fetchall()
    return store.db.execute(head + "ORDER BY s.updated_at DESC").fetchall()


def _mark_bedrock_searchable(sources: list[dict]) -> None:
    """Set ``searchable`` on each ``bedrock_kb`` row: would a search query it now?

    The same registration check the search enumeration applies
    (``attested_sources`` + ``source_matches_attestation``), read once.
    Read-only, no audit line, and fail-closed: any error marks every row
    unsearchable.

    An unsearchable row also gets ``searchable_reason``. ``other_account``
    only when the gateway's own registration of exactly this row exists and
    names an account other than the one the current grant confirms (the
    profile was re-pointed): removing and adding the row again is the
    recovery. Every other cause is ``unknown`` and the dashboard offers no
    recovery for it, because ``knowledge.db`` is agent-writable and a row the
    gateway never registered must not be presented as one to add again.

    A searchable row also gets ``last_search`` once a search has reached it
    since the gateway started (:func:`bedrock_kb.last_searches`).
    """
    rows = [s for s in sources if s.get("source_type") == "bedrock_kb"]
    if not rows:
        return
    from kiro_crew import aws_consent as consent_mod
    from kiro_crew.knowledge.connectors import bedrock_kb

    last_searches = bedrock_kb.last_searches()

    try:
        grant, attested = consent_mod.bedrock_authorization_snapshot()
    except Exception:
        logger.warning("bedrock_kb: could not read source attestations", exc_info=True)
        grant, attested = None, {}
    try:
        recorded = consent_mod.recorded_source_attestations()
    except Exception:
        recorded = {}
    for source in rows:
        try:
            props = source.get("properties")
            if isinstance(props, str):
                props = json.loads(props or "{}")
            if not isinstance(props, dict):
                props = {}
            sid, uri = str(source.get("id") or ""), str(source.get("uri") or "")
            source["searchable"] = bool(
                consent_mod.source_matches_attestation(attested, sid, uri, props)
            )
            if source["searchable"] and sid in last_searches:
                source["last_search"] = last_searches[sid]
            if not source["searchable"]:
                entry = recorded.get(sid)
                other_account = (
                    grant is not None
                    and bool(grant.account)
                    and isinstance(entry, dict)
                    and consent_mod.source_matches_attestation(recorded, sid, uri, props)
                    and str(entry.get("account") or "") not in ("", grant.account)
                )
                source["searchable_reason"] = "other_account" if other_account else "unknown"
        except Exception:
            source["searchable"] = False
            source["searchable_reason"] = "unknown"


#: How long the Sources list waits for its cost estimates before it answers
#: without the ones still running. Healthy folders stat in milliseconds.
_SPEND_ESTIMATE_WAIT_SECS = 5.0

_Owed = list[tuple[str, tuple[list[tuple[str, float]], int]]]
_Estimate = tuple[asyncio.Task[None], dict[str, int | None]]

#: The latest estimate for each stall key, per event loop, with the results it
#: has so far. A read that finds one running waits on it instead of starting
#: another, so this route never holds more than one probe under one key; a read
#: that finds it finished starts the next and answers from it if the next is late.
_running_estimates: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, _Estimate]] = (
    weakref.WeakKeyDictionary()
)


async def _wait_for_estimates(tasks: list[asyncio.Task[None]]) -> None:
    """Wait for *tasks* until they finish or the estimate deadline passes."""
    await asyncio.wait(tasks, timeout=_SPEND_ESTIMATE_WAIT_SECS)


async def _estimate_in_turn(
    members: _Owed, uris: dict[str, str], results: dict[str, int | None]
) -> None:
    """Fill *results* with each member's estimate, one probe at a time."""
    for sid, (paths, headroom) in members:
        try:
            cost = await _run_path_probe(
                partial(estimate_scan_cost, paths, max_files=headroom),
                stall_path=uris.get(sid, ""),
            )
        except (_PathProbeBusy, TimeoutError):
            results[sid] = None
        else:
            results[sid] = cost["llm_calls"]


async def _spend_estimates(
    owed: dict[str, tuple[list[tuple[str, float]], int]],
    uris: dict[str, str],
    *,
    prune: bool,
) -> dict[str, int | None]:
    """The requests-left estimate per source in *owed*, or None where it could not run.

    The size stat per outstanding file touches the source's folder, which can sit on
    a mount that never answers. On the shared default executor each list read would
    park one of its workers there. Here the estimates run on the bounded path-probe
    pool, keyed to the folder, one probe at a time per stall key across all reads:
    a dead mount holds one probe worker however often the list is read, and a slow
    healthy share is never charged two probes at once, so its own estimate cannot
    make the pool refuse that share. The wait is bounded: an estimate not finished
    at the deadline runs on, and the list answers with the mount's last finished
    estimate, or None when there is none or the pool refused the probe.
    """
    running = _running_estimates.setdefault(asyncio.get_running_loop(), {})
    groups: dict[str, _Owed] = {}
    for sid, args in owed.items():
        key = _path_probe_stall_key((uris.get(sid, ""),)) or f"source:{sid}"
        groups.setdefault(key, []).append((sid, args))
    estimates: list[_Estimate] = []
    found: dict[str, int | None] = {}
    for key, members in groups.items():
        last = running.get(key)
        if last is not None and not last[0].done():
            estimates.append(last)
            continue
        # The next estimate starts from the last finished one, so every read that
        # joins it before its probes finish still answers the last known figure.
        # A filtered read carries every finished value forward, since it cannot
        # tell a removed source from one it was not shown.
        results: dict[str, int | None] = {}
        if last is not None and not last[0].cancelled() and last[0].exception() is None:
            ids = {sid for sid, _ in members}
            results.update(
                (sid, value) for sid, value in last[1].items() if sid in ids or not prune
            )
        task = asyncio.ensure_future(_estimate_in_turn(members, uris, results))
        running[key] = (task, results)
        estimates.append(running[key])
    # A read of every source (*prune*) keeps a finished estimate only for the mounts
    # it owes; a filtered read sees too little to judge. A running one stays, since
    # its probe still holds a worker under that key.
    for key in [k for k, (task, _) in running.items() if prune and task.done() and k not in groups]:
        del running[key]
    if estimates:
        await _wait_for_estimates([task for task, _ in estimates])
    for task, results in estimates:
        if task.done():
            task.result()
        found.update(results)
    return {sid: found.get(sid) for sid in owed}


async def list_sources(request: web.Request) -> web.Response:
    """GET /api/knowledge/sources.

    Each source carries a ``spend`` block: how far its indexing has got and how
    many Kiro requests it still owes -- one model call is one billed request, so
    the figure is directly comparable to a bill. Indexing draws those requests
    sweep after sweep at idle, so without them here the only place the ongoing
    cost surfaces is a credit balance after the fact.
    """
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.sources.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    watcher = request.app.get("knowledge_watcher")
    folder_watcher = getattr(watcher, "_folder_watcher", None)
    # Snapshot before the counter reads: a scan ending during them must keep
    # the dashboard polling rather than leave stale counts marked as finished.
    scanning = folder_watcher.scanning_source_ids() if folder_watcher else set()
    rows = await asyncio.to_thread(_source_rows, store, request.query.get("uri"))
    # An app or a tool sees Global sources and its own bot's, never another bot's.
    scope = await caller_scope(request)
    hidden = await asyncio.to_thread(lambda: scope.source_ids(store.db))
    sources = [dict(r) for r in rows if r["id"] not in hidden]
    # Aggregate scans, and the dashboard polls this list while a source is syncing
    # -- offloaded so a large folder cannot stall chat and heartbeat processing on
    # the event loop.
    counters, owed = await asyncio.to_thread(source_progress, store, sources)
    spend: dict[str, dict[str, int | None]] = {sid: dict(c) for sid, c in counters.items()}
    uris = {s["id"]: str(s.get("uri") or "") for s in sources}
    whole = not request.query.get("uri") and not hidden
    for sid, estimate in (await _spend_estimates(owed, uris, prune=whole)).items():
        spend[sid]["estimated_llm_calls_remaining"] = estimate
    cut = await asyncio.to_thread(partial_sources, store)
    # Reads the consent store from disk, so off the loop like the spend scan.
    await asyncio.to_thread(_mark_bedrock_searchable, sources)
    bots = await asyncio.to_thread(audience_bot_names)
    for source in sources:
        # Who reads it: null is Global, else the bot's name (its id is ``audience``).
        source["audience_bot"] = bots.get(source.get("audience") or "")
        source["scanning"] = source["id"] in scanning
        source["spend"] = spend.get(source["id"], {})
        # Null unless it holds a document the chunker cut (partial_sources).
        source["partial"] = cut.get(source["id"])
        # Whether POST /sources/{id}/sync can do anything for this row. The
        # Sources list offers Sync from this flag, so the button and the 409
        # source_not_syncable refusal in _sync_source_body share one rule.
        source["syncable"] = _is_syncable(source)
    return web.json_response(sources)


# Max wall-clock the native folder dialog may stay open before we give up.
_FOLDER_DIALOG_TIMEOUT = 180  # seconds


def _folder_picker_available(request: web.Request) -> bool:
    """The native folder picker is offered only on macOS (via osascript) and
    only when the dashboard is local -- a dialog on a remote gateway would open
    on the wrong screen.

    It also requires osascript to resolve out of the fixed system directories.
    A host where it does not hides the button rather than offering one whose
    only possible answer is a refusal."""
    if sys.platform != "darwin" or not bool(request.app.get("local_only", False)):
        return False
    if platform_compat.trusted_system_bin("osascript") is None:
        return False
    # `local_only` is necessary but not sufficient: it describes how the GATEWAY
    # was started, not where THIS request came from. The gateway binds loopback
    # and remote access is delivered by a same-host tunnel or reverse proxy, so a
    # remote user's request arrives from a loopback peer with `local_only` still
    # True. A host-side native dialog must never open for such a request -- it
    # would appear on the gateway operator's screen, not the requester's, and
    # block there for up to `_FOLDER_DIALOG_TIMEOUT`. Require a DIRECT local
    # request too, so a proxied one fails the gate and falls back to the
    # typed-path route. The sibling project picker in `file_api/desktop.py`
    # gates on the same helper for the same reason.
    return is_direct_local_request(request)


def _run_folder_dialog() -> str | None:
    """Open the macOS native folder chooser (blocking) and return the selected
    absolute path, or None if the user cancelled or it failed to launch. Meant
    to run off the event loop via an executor.

    The binary is resolved from the fixed system directories rather than PATH: a
    gateway's PATH can lead with an agent-writable directory, so a bare argv name
    lets a planted shim run with the gateway's environment and outside the
    sandbox. An unresolvable osascript reads as "failed to launch", which is what
    it is -- the spawn does not happen at all."""
    osascript = platform_compat.trusted_system_bin("osascript")
    if osascript is None:
        return None
    cmd = [
        osascript,
        "-e",
        "POSIX path of (choose folder with prompt "
        '"Select a folder to add to your knowledge base")',
    ]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_FOLDER_DIALOG_TIMEOUT,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None
    # osascript exits non-zero (and prints nothing) when the user cancels.
    path = proc.stdout.strip()
    return path if proc.returncode == 0 and path else None


async def pick_folder(request: web.Request) -> web.Response:
    """POST /api/knowledge/pick-folder -- open the macOS native folder chooser on
    the gateway host and return the selected absolute path.

    Offered only on a local macOS dashboard (see _folder_picker_available). The
    returned path is not trusted -- it is fed back into the folder path field and
    re-validated by add_source like any typed path."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.pick_folder")
    if owner_denied is not None:
        return owner_denied
    if not _folder_picker_available(request):
        return web.json_response(
            {"error": "Folder picker is not available on this system"},
            status=403,
        )
    loop = asyncio.get_running_loop()
    path = await loop.run_in_executor(None, _run_folder_dialog)
    if path:
        _sel_log("source.pick_folder", outcome="completed")
    return web.json_response({"path": path})


#: URI prefixes add_source treats as remote: no filesystem probe runs for them.
_REMOTE_URI_PREFIXES = ("https://", "http://", "upload://", "code://", "bedrock-kb://")


class _LocalUriProbe(NamedTuple):
    """What one off-loop look at a local source path found.

    ``resolved`` is the canonical path. ``is_file`` / ``is_dir`` are only
    probed when the path is not sensitive, so a restricted path is never
    stat'ed.
    """

    resolved: str
    sensitive: bool
    is_file: bool
    is_dir: bool


def _probe_local_uri(uri: str) -> _LocalUriProbe:
    """Resolve *uri* once, then check and stat that same canonical path.

    Blocking, and the path is the caller's choice, so it runs on the
    request-path probe pool via ``_run_path_probe``. One resolve feeds the
    sensitive-path check and the type check alike, so no symlink swap between
    two resolves can split what was checked from what is stored.
    """
    resolved = Path(uri).resolve()
    canonical = str(resolved)
    if is_sensitive_path(canonical):
        return _LocalUriProbe(canonical, True, False, False)
    # The canonical path is what is stored and swept, so also judge the spelling as given. A
    # folder that only holds a store is refused where the two differ: the sweep then reads the
    # store under a path no rule names. Where they are one path, the sweep's check of each
    # file refuses the store, and the folder is served as at the default place.
    handed = os.path.abspath(uri)
    moved = os.path.normcase(canonical) != os.path.normcase(handed)
    if as_written_refusal(canonical, pre_resolved=True, handed=handed, contains=moved):
        return _LocalUriProbe(canonical, True, False, False)
    return _LocalUriProbe(canonical, False, resolved.is_file(), resolved.is_dir())


def _add_source_path_checks(  # type: ignore[no-untyped-def]
    connector, config: dict, uri: str
) -> tuple[str | None, _LocalUriProbe | None]:
    """add_source's filesystem work, in the order the handler answers it.

    Returns ``(connector_error, probe)``. A connector's ``validate_config`` can
    stat the path (``LocalFolderConnector`` calls ``exists`` and ``is_dir``),
    so it runs here, in the same hop as the resolve: one request pays one
    trip to the probe pool. ``probe`` is ``None`` for an empty or remote uri.
    """
    if connector:
        valid, err = connector.validate_config(config)
        if not valid:
            return err, None
    if not uri or uri.startswith(_REMOTE_URI_PREFIXES):
        return None, None
    return None, _probe_local_uri(uri)


def _file_path_restricted(file_path: str) -> bool:
    """retry_file / skip_file's sensitive-path check: the raw and resolved forms.

    Blocking (``Path.resolve``) on a request-supplied path, so the handlers run
    it through ``_run_path_probe``.
    """
    return is_sensitive_path(file_path) or is_sensitive_path(str(Path(file_path).resolve()))


# Every top-level field ``add_source`` reads as text. Absent or ``null`` is
# fine (each has a default); any other non-string is refused.
_ADD_SOURCE_TEXT_FIELDS = ("name", "source_type", "uri", "namespace")

# What a ``bedrock_kb`` row retains in ``properties`` is the connector's
# business: ``bedrock_kb.retained_properties`` returns the validated triple
# (``kb_ids``, ``region``, ``profile``) the insert below stores verbatim.


def _add_source_shape_error(body: dict) -> str | None:
    """First shape violation in a POST /api/knowledge/sources body, else None.

    The ONE gate for the body's types, run before any field is read: a
    wrong-typed field stops here as a 400, so no line downstream
    dereferences one. Per-field checks at each first use leave one gap per
    field: a connector's ``validate_config`` may ignore ``url``, so a JSON
    object in ``uri`` would reach ``str.startswith`` and surface as a 500.
    """
    for key in _ADD_SOURCE_TEXT_FIELDS:
        value = body.get(key)
        if value is not None and not isinstance(value, str):
            return f"{key} must be a string"
    properties = body.get("properties")
    if properties is not None and not isinstance(properties, dict):
        return "properties must be an object"
    if isinstance(properties, dict):
        nested = properties.get("namespace")
        if nested is not None and not isinstance(nested, str):
            return "namespace must be a string"
        patterns = properties.get("ignore_patterns")
        if patterns is not None:
            if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
                return "ignore_patterns must be a list of strings"
            return _ignore_patterns_limit_error(patterns)
    return None


def _bedrock_registration_identity(properties: dict) -> tuple[dict, str, int]:
    """``(retained, uri, name_cap)`` for a ``bedrock_kb`` add; ValueError if invalid.

    Sync, and the only place add_source imports the connector: the first
    import loads boto3, so the caller runs this on a worker thread.
    """
    from kiro_crew.knowledge.connectors.bedrock_kb import (
        _MAX_RESULT_SOURCE_NAME_CHARS,
        canonical_source_uri,
        retained_properties,
    )

    retained = retained_properties(properties)
    return retained, canonical_source_uri(retained), _MAX_RESULT_SOURCE_NAME_CHARS


async def _insert_bedrock_source(  # type: ignore[no-untyped-def]
    store, source_type: str, stored_name: str, uri: str, retained: dict, validated_account: str
) -> tuple[str, bool] | web.Response:
    """add_source's ``bedrock_kb`` insert: ``(sid, created)`` or the refusal.

    Recheck-and-insert under the connector's target-change lock -- the same
    lock the consent POST holds across its check + grant write -- so a grant
    confirmed between the handler's earlier check and this insert cannot
    interleave. The slow validation stayed outside the lock; this section is
    sqlite-only. add_source has already loaded ``bedrock_kb`` on a worker
    thread (``_bedrock_registration_identity``), so this import is a
    ``sys.modules`` lookup, not a boto3 load on the loop.
    """
    from kiro_crew.knowledge.connectors.bedrock_kb import (
        MAX_BEDROCK_KB_SOURCES,
        TargetLookupError,
        registered_target_mismatch,
        target_change_lock,
    )

    def _locked_insert():
        from kiro_crew import aws_consent as consent_mod

        # ``retained`` and ``uri`` were derived from the validated config;
        # the checks under the lock compare these same values, so the row can
        # only ever hold what the grant equality matched.
        new_profile = retained["profile"]
        new_region = retained["region"]
        with target_change_lock:
            # Recheck the UNIQUE uri inside the lock before the count gate.
            # The earlier fast-path check can race another add; an existing
            # registration remains a duplicate even when the population is
            # full, and no consent-store read or write is needed to say so.
            try:
                existing = store.get_source_by_uri(uri)
            except Exception as e:
                raise TargetLookupError(f"bedrock_kb source duplicate lookup failed: {e}") from e
            if existing is not None:
                return (existing["id"], False), None, None

            # Count every sealed registration, including one recorded under
            # an older account. Those dark rows still occupy a registration
            # and must be removed before their slot can be reused. A full
            # population first reclaims attestations whose row is gone,
            # which no route can remove. Read strictly, before either the
            # database row or attestation is written, so an unreadable
            # consent store fails closed.
            try:
                registered = consent_mod.recorded_source_attestations()
                held_slots = len(registered)
                if held_slots >= MAX_BEDROCK_KB_SOURCES:
                    held_slots -= _reclaim_rowless_attestations(store, consent_mod, registered)
            except Exception as e:
                raise TargetLookupError(f"bedrock_kb source attestation lookup failed: {e}") from e
            if held_slots >= MAX_BEDROCK_KB_SOURCES:
                return None, "source_limit", None

            held = registered_target_mismatch(store, new_profile, new_region)
            if held is not None:
                return None, "conflict", held
            # The grant this source depends on must match ITS target AT
            # INSERT TIME, under the same lock the consent write holds:
            # validation ran seconds ago against the then-current grant,
            # and a target-B confirmation landing in between would leave
            # this source registered but grantless -- dark while its row
            # says Live. Same-target re-confirmation (fresh grant_id, same
            # target) passes: retrieval demands target equality, not grant
            # identity.
            granted, _reason = consent_mod.is_granted(
                consent_mod.SERVICE_BEDROCK_KB, profile=new_profile, region=new_region
            )
            if not granted:
                return None, "grant_changed", None
            # Same target is not the same account: a profile can be
            # re-pointed and re-confirmed for the same (profile, region)
            # while validation was probing the KB in the account before.
            # The attestation pins the account the grant confirms now, so
            # it must be the one validation ran under, else the row would
            # authorize paid retrieval of a KB never validated there. A
            # same-target, same-account re-confirmation (a fresh grant_id)
            # still passes.
            live = consent_mod.read_grant(consent_mod.SERVICE_BEDROCK_KB)
            if live is None or live.account != validated_account:
                return None, "grant_changed", None
            sid, created = _create_source_audited(
                store, source_type, name=stored_name, uri=uri, properties=retained
            )
            if created:
                # The row is proof of nothing on its own: knowledge.db is
                # agent-writable in-sandbox. The sealed consent store records
                # that THIS gateway insert, owner-gated and consent-checked
                # above, registered exactly this row, and the paid enumeration
                # searches only rows so attested. The two writes are not one
                # transaction, so a failed attestation undoes the insert: a
                # row nothing attests is dark for good, and an add that
                # reports success must have produced a row the enumeration
                # will search.
                try:
                    consent_mod.record_source_attestation(
                        sid, uri, retained, expected_account=validated_account
                    )
                except Exception:
                    store.delete_source_cascade(sid)
                    _sel_log(
                        "source.delete",
                        source_id=sid,
                        source_type=source_type,
                        reason="attestation_failed",
                    )
                    raise
            return (sid, created), None, None

    try:
        inserted, refusal, held = await asyncio.to_thread(_locked_insert)
    except TargetLookupError as e:
        # Fail CLOSED: an unreadable sources table must refuse the add, not
        # wave it through as "no conflict". The exception text goes to the
        # log, never to the form: it can carry a filesystem path.
        logger.warning("bedrock_kb one-account check failed: %s", e)
        return web.json_response(
            {
                "error": (
                    (
                        "The existing Bedrock Knowledge Base source could not be checked. Try "
                        "again."
                    )
                ),
                "code": "bedrock_kb_conflict_check_failed",
            },
            status=503,
        )
    except Exception:
        # The insert was undone above (or never happened). Same log/form
        # split as the conflict check: the text can carry a path.
        logger.exception("bedrock_kb source registration failed")
        return web.json_response(
            {
                "error": (
                    (
                        "The source could not be registered with the account confirmation. Try "
                        "again."
                    )
                ),
                "code": "bedrock_kb_attestation_failed",
            },
            status=500,
        )
    if refusal == "source_limit":
        return web.json_response(
            {
                "error": (
                    "Bedrock Knowledge Base sources are limited to "
                    f"{MAX_BEDROCK_KB_SOURCES}; remove a source before adding another."
                ),
                "code": "bedrock_kb_source_limit",
            },
            status=409,
        )
    if refusal == "conflict":
        # 409 like the consent POST's refusal under the same code: the
        # request is well formed and the conflict is with registered state,
        # which the owner can change by removing that source.
        return web.json_response(
            {
                "error": (
                    f"{held} already uses a different AWS profile or "
                    "region. Only one is supported for Bedrock Knowledge "
                    "Base sources right now; remove that source first."
                ),
                "code": "bedrock_kb_target_conflict",
            },
            status=409,
        )
    if refusal == "grant_changed":
        return web.json_response(
            {
                "error": (
                    "the AWS account confirmation changed while this source was "
                    "being validated — confirm the account for this exact "
                    "profile and region, then add again"
                ),
                "code": "bedrock_kb_grant_changed",
            },
            status=409,
        )
    return inserted


async def add_source(request: web.Request) -> web.Response:
    """POST /api/knowledge/sources -- add a remote source."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.add")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    shape_error = _add_source_shape_error(body)
    if shape_error is not None:
        return web.json_response({"error": shape_error}, status=400)
    name = body.get("name") or ""
    source_type = body.get("source_type") or ""
    uri = body.get("uri") or ""
    properties = body.get("properties") or {}
    namespace = body.get("namespace") or properties.get("namespace") or ""
    if namespace:
        namespace = namespace.strip()[:64]

    if not source_type:
        return web.json_response({"error": "source_type required"}, status=400)
    # Global (None) or one bot. A remote KB is searched live for every reader,
    # so it is always Global.
    audience, audience_err = await requested_audience(request, body)
    if audience_err is not None:
        return audience_err
    if audience is not None and source_type == "bedrock_kb":
        return web.json_response(
            {"error": "A remote knowledge base is always Global.", "code": "invalid_audience"},
            status=400,
        )

    if source_type == "bedrock_kb":
        # Owner action, like the consent grant it rides: validation below
        # probes the KB with the owner's AWS credentials and the insert
        # registers a KB the gateway then queries on the owner's account.
        # ``require_owner_for_dashboard_caller`` above gates dashboard users only; an
        # app token and an internal-secret caller pass it, which is fine for
        # a local folder but would let them expose an unapproved KB against
        # the owner's grant. This gate refuses every caller but the owner.
        owner_denied = await require_owner_dashboard_request(
            request, "knowledge.add_source.bedrock_kb"
        )
        if owner_denied is not None:
            return owner_denied
        # The account validation below proves the KB access in. The locked
        # insert requires the grant's account to still be this one, because the
        # attestation pins the account the grant confirms AT INSERT, and a grant
        # confirmed for another account in between would attest a KB never
        # validated there. It comes from validation itself, never from a grant
        # read before it: the grant can move to another account and back while
        # the probes run, and then a read taken first matches the final grant
        # while the KB was proven in the other account. Empty until a
        # validation succeeds, which the insert refuses.
        validated_account = ""

    # Refuse UNC ("\\host\share") and Win32 extended-length ("\\?\") prefixes
    # BEFORE anything filesystem-adjacent runs — connector.validate_config()
    # can do Path.exists() on the value, and resolving a UNC path on Windows
    # fires an outbound SMB/DNS lookup to `host` before any sensitive-path
    # check would reject it. This gate also has to precede the Path.resolve()
    # below, because resolve() leaves "\\?\" un-normalized so is_sensitive_path
    # misses a `\\?\C:\Users\me\.ssh\id_rsa` bypass of the credential floor.
    # Windows accepts either slash flavour AND their mixture as a device-path
    # prefix — Path("\\/?\\C:\\...") normalizes to the same extended path as
    # \\?\ — so match on "first two chars are any slash", not literal "\\" /
    # "//" alone.
    if len(uri) >= 2 and uri[0] in ("\\", "/") and uri[1] in ("\\", "/"):
        _sel_log("source.add_denied", reason="unsupported_prefix", uri=uri)
        return web.json_response(
            {
                "error": "UNC and extended-length paths are not supported",
                "code": "uri_unsupported_prefix",
            },
            status=400,
        )

    # Validate via connector if available. The connector check and the local
    # path's resolve both touch the filesystem on a caller-chosen path, so they
    # run off the loop, on the bounded probe pool, in one hop.
    sync_scheduler = request.app.get("knowledge_sync")
    connector = sync_scheduler.get_connector(source_type) if sync_scheduler else None
    retained: dict[str, str] | None = None
    bedrock_name_cap = 0
    if source_type == "bedrock_kb":
        # Bedrock validation is a live network probe (boto session + one
        # Retrieve per KB, ~seconds worst case), not a filesystem look, so it
        # runs on a worker thread rather than the bounded path-probe pool.
        if connector:
            bedrock = cast("BedrockKBConnector", connector)
            valid, err, validated_account = await asyncio.to_thread(
                bedrock.validate_registration, {**properties, "url": uri}
            )
            if not valid:
                return web.json_response({"error": err}, status=400)
        # The row's identity and config come from what validation judged,
        # never from the caller's spelling: ``uri`` is the UNIQUE dedup handle,
        # so a caller-chosen one could mint a row per request for the same
        # knowledge base. Derived once here; the locked insert below stores
        # exactly these values and runs its checks on them. The connector's
        # own bounds on every retained field apply here too, so a value no
        # grant could name is refused even when no sync scheduler validated.
        # Off the loop: the first import of ``bedrock_kb`` loads boto3, which
        # reads hundreds of files and would stall every gateway task.
        try:
            retained, uri, bedrock_name_cap = await asyncio.to_thread(
                _bedrock_registration_identity, properties
            )
        except ValueError as e:
            return web.json_response(
                {"error": str(e), "code": "bedrock_kb_config_invalid"}, status=400
            )
        probe = None
    else:
        try:
            connector_err, probe = await _run_path_probe(
                _add_source_path_checks, connector, {**properties, "url": uri}, uri
            )
        except _PathProbeBusy:
            return _probe_busy_response(resource=str(uri), operation="knowledge.source.add")
        if connector_err is not None:
            return web.json_response({"error": connector_err}, status=400)

    if not uri:
        return web.json_response({"error": "uri required"}, status=400)

    # Sandbox guard: reject sensitive paths for any local source
    if probe is not None and probe.sensitive:
        _sel_log("source.add_denied", reason="sensitive_path", uri=uri)
        return web.json_response({"error": "Path is restricted for security reasons"}, status=403)

    # Validate URI format for sources without a dedicated connector
    if source_type == "local_file":
        # local_file sources use absolute file paths as URIs. Use is_absolute()
        # rather than a leading-"/" test: a Windows absolute path starts with a
        # drive letter (C:\... or C:/...), never "/", so the string test
        # rejected every valid Windows input and made single-file ingest 100%
        # unusable there.
        #
        # UNC / extended-length prefixes are already refused by the pre-gate
        # above (before any Path.resolve() call), so we do not re-check them
        # here — that check has to precede the probe's own resolve().
        # is_absolute() is flavour-bound to the RUNNING host, so a Windows drive
        # path is NOT "absolute" to a POSIX gateway (the documented Windows
        # browser -> Linux gateway topology). Accept either flavour explicitly so
        # the answer does not depend on which OS the gateway happens to run.
        if not (PurePosixPath(uri).is_absolute() or PureWindowsPath(uri).is_absolute()):
            return web.json_response(
                {"error": "local_file URI must be an absolute path", "code": "uri_not_absolute"},
                status=400,
            )
        # The probe resolved symlinks and ".." once and refused a sensitive
        # result above; that same canonical path is what is typed here and
        # then stored and ingested. A uri with a remote prefix was never
        # probed and names no local file.
        if probe is None or not probe.is_file:
            return web.json_response({"error": "file not found"}, status=404)
        uri = probe.resolved
    elif not (sync_scheduler and sync_scheduler.get_connector(source_type)):
        # A source with no connector is synced by the URL-fetch pool, so it is
        # held to the same rule as the fetch: https, and a listed host.
        try:
            allowed_hosts = await asyncio.to_thread(_doc_ingest_hosts)
        except DocIngestHostsUnavailable:
            return _hosts_unavailable_response()
        refusal = url_fetch_refusal(uri, allowed_hosts)
        if refusal is not None:
            _sel_log("source.add_denied", reason=refusal[0], uri=uri, outcome="denied")
            return _url_refusal_response(*refusal)

    # Check for existing source with same URI
    existing = await asyncio.to_thread(store.get_source_by_uri, uri)
    if existing and await caller_hides_source(request, existing["id"]):
        return _taken_for_other_readers()
    if existing:
        return _source_exists_response(source_type, existing["id"])

    # A folder typed with a trailing separator or a "." segment names the same
    # directory as its plain spelling, but the check above matches spellings
    # exactly. When a row already holds one of those spellings, answer with that
    # row instead of adding a second one that would ingest the folder again.
    # Where paths ignore letter case (Windows), a row spelled in another case
    # names it too. The new row keeps the spelling it was given, as before.
    # Lexical only: ".." is never collapsed, since that can change which
    # directory a symlinked path names.
    if source_type in ("local_folder", "obsidian_vault") and probe is not None and probe.is_dir:
        spellings = _folder_spellings(str(Path(uri)), os.sep, os.altsep)
        same = await asyncio.to_thread(_folder_source_row, store, spellings)
        if same and await caller_hides_source(request, same["id"]):
            return _taken_for_other_readers()
        if same:
            logger.warning(
                "Folder source %s is already registered as %s; not adding it again",
                uri,
                same["uri"],
            )
            # The row's id under "id" too, the key every caller reads: an
            # app that registers a folder (Notes does) confirms the id it gets
            # back, as it does for a 409, and the Knowledge tab's add form
            # names the row it holds under that id.
            return web.json_response(
                {
                    "id": same["id"],
                    "status": "exists",
                    "warning": f"This folder is already a source ({same['uri']}).",
                }
            )

    # The name every insert below stores, resolved once the uri is final; a
    # blank name falls back to the uri. Only a bedrock_kb name is cut, and it
    # is cut rather than refused: the search reads those rows through
    # bedrock_kb._BOUNDED_ROW_SELECT, which returns a name longer than
    # _MAX_RESULT_SOURCE_NAME_CHARS as NULL, and the result would then name the
    # source "Bedrock KB <kb id>" instead. Cutting it here keeps the stored name
    # the one every result names. Every other type stores the name as sent:
    # its readers (the Markdown panel's file basename, the Knowledge tab's
    # typed name or folder path, an app's own label such as a Notes vault's
    # name) can send longer names, and a cut or a refusal would change what
    # they get back. The bedrock_kb name is redacted whole before the cut: a
    # credential clipped at the cap leaves a fragment no redactor recognizes
    # later.
    stored_name = name or uri
    if source_type == "bedrock_kb":
        from kiro_crew.platform import redact_via_context

        stored_name = redact_via_context(stored_name)[:bedrock_name_cap]
    # JSON allows escaped lone surrogates; UTF-8, which SQLite binds the name
    # as, does not. Every path below that answers 2xx inserts it.
    try:
        stored_name.encode("utf-8")
    except UnicodeEncodeError:
        return web.json_response(
            {
                "error": "name contains characters that cannot be encoded",
                "code": "text_not_encodable",
            },
            status=400,
        )

    # Folder sources: discovery walk + pending_confirmation (no auto-scan)
    if source_type in ("local_folder", "obsidian_vault"):
        # The probe above already refused a sensitive path. A folder uri with a
        # remote prefix was never probed, and is not a directory either.
        if probe is None or not probe.is_dir:
            return web.json_response({"error": f"Directory not found: {uri}"}, status=400)
        folder_path = probe.resolved

        # Run discovery walk to count files (no ingestion)
        watcher = request.app.get("knowledge_watcher")
        file_count = 0
        # Scale of the ingestion this source is about to start, so the user sees
        # the cost before it is spent rather than in a credit balance afterwards.
        # Zeroed when no watcher is wired: reporting 0 files is honest there,
        # inventing an estimate is not.
        cost = {"files": 0, "capped": 0, "chunks": 0, "llm_calls": 0}
        budget = folder_chunk_budget(properties)
        if watcher:
            # The same filters the sweep applies, or the count describes a
            # different file set from the one that gets ingested.
            discovered = await asyncio.to_thread(
                watcher._folder_watcher._walk,
                str(folder_path),
                **walk_filters(properties, source_type),
            )
            file_count = len(discovered)
            # The cap the scan applies, so max_files 0 previews every file capped.
            cost = await asyncio.to_thread(
                estimate_scan_cost, discovered, max_files=scan_max_files(properties)
            )

        # Store with pending_confirmation status
        if isinstance(properties, dict):
            properties["sync_status"] = "pending_confirmation"
            # Fold top-level namespace into properties for folder watchers
            if namespace and "namespace" not in properties:
                properties["namespace"] = namespace
        sid, created = await asyncio.to_thread(
            _create_source_audited,
            store,
            source_type,
            name=stored_name,
            uri=uri,
            properties=properties,
            **({"audience": audience} if audience else {}),
        )
        if not created:
            return _source_exists_response(source_type, sid)
        return web.json_response(
            {
                "id": sid,
                "status": "pending_confirmation",
                "file_count": file_count,
                # Files beyond the source's max_files cap, which are discovered
                # but never ingested.
                "capped_file_count": cost["capped"],
                "estimated_chunks": cost["chunks"],
                # One extraction call per chunk plus one summary call per file.
                "estimated_llm_calls": cost["llm_calls"],
                # 0 means unbounded: everything lands in the first sweep.
                "chunk_budget_per_sweep": budget or 0,
            },
            status=201,
        )

    if source_type == "bedrock_kb":
        assert retained is not None  # set on the bedrock_kb path above
        inserted_or_error = await _insert_bedrock_source(
            store, source_type, stored_name, uri, retained, validated_account
        )
        if isinstance(inserted_or_error, web.Response):
            return inserted_or_error
        sid, created = inserted_or_error
    else:
        sid, created = await asyncio.to_thread(
            _create_source_audited,
            store,
            source_type,
            name=stored_name,
            uri=uri,
            properties=properties,
            **({"audience": audience} if audience else {}),
        )
    if not created:
        return _source_exists_response(source_type, sid)

    # Trigger immediate ingestion for local_file sources. The task claims
    # 'syncing' itself, so nothing is written here that a disconnect could
    # commit before the work is scheduled.
    if source_type == "local_file":
        pipeline = request.app.get("knowledge_pipeline")
        if pipeline:
            task = asyncio.create_task(_ingest_local_file_task(pipeline, store, uri, sid))
            app_tasks = _task_registry(request.app, "_bg_tasks")
            app_tasks.add(task)
            task.add_done_callback(app_tasks.discard)

    return web.json_response({"id": sid, "status": "created"}, status=201)


async def delete_source(request: web.Request) -> web.Response:
    """DELETE /api/knowledge/sources/{id} -- remove a source and its items."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.delete")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_source_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    source_id = request.match_info["id"]
    row = await asyncio.to_thread(_source_row, store, source_id)
    if not row:
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    # The registration is the sealed attestation under this id, not the row's
    # ``source_type``: that column lives in the agent-writable knowledge.db,
    # so an agent can re-label a registered row, and a delete that trusted
    # the label would skip the owner gate and the revoke below, leaving the
    # attestation for a row re-minted under the same id and values to
    # inherit. Read strictly (an unreadable store refuses every delete, a
    # re-labelled row being indistinguishable from a local one without it);
    # sync file I/O under the consent lock, so off the loop.
    from kiro_crew import aws_consent as consent_mod

    try:
        registered = await asyncio.to_thread(consent_mod.has_source_attestation, source_id)
    except Exception:
        logger.exception("bedrock_kb attestation read failed at delete: source_id=%s", source_id)
        return web.json_response(
            {
                "error": "Couldn't remove this source. Nothing was deleted. Try again.",
                "code": "bedrock_kb_attestation_revoke_failed",
            },
            status=500,
        )
    if registered or row["source_type"] == "bedrock_kb":
        # Owner action, the mirror of the owner-gated insert: the knowledge
        # owner gate above admits an app token and an internal-secret caller,
        # and removing a registration the owner made (and the approval
        # recorded with it) is the owner's call, like making it was.
        owner_denied = await require_owner_dashboard_request(
            request, "knowledge.delete_source.bedrock_kb"
        )
        if owner_denied is not None:
            return owner_denied
        # The attestation goes FIRST. The two writes are not one transaction,
        # and the safe direction is a row nothing attests (skipped, audited)
        # rather than an attestation with no row, which a later row minted
        # under the same id and values would inherit. A failed revoke leaves
        # both in place and reports; a failed row delete after it leaves a
        # dark row the retry removes. Sync file I/O under the consent lock,
        # so off the loop like the row delete below.
        try:
            await asyncio.to_thread(consent_mod.revoke_source_attestation, source_id)
        except Exception:
            logger.exception("bedrock_kb attestation revoke failed: source_id=%s", source_id)
            return web.json_response(
                {
                    "error": "Couldn't remove this source. Nothing was deleted. Try again.",
                    "code": "bedrock_kb_attestation_revoke_failed",
                },
                status=500,
            )
    try:
        # BEGIN IMMEDIATE takes the write lock eagerly and the connection's
        # busy_timeout is 10s, so a concurrent ingestion writer could park this
        # call for that long -- never on the event loop.
        if request.get(REQ_UNSCANNED_SOURCE_ONLY):
            # A teammate takes back a source nobody confirmed. Asked again under the
            # write lock, and the library's other unreferenced entities are kept.
            def _take_back() -> bool:
                # One worker take for both: a cancelled request drops no audit line.
                deleted = store.delete_source_cascade(
                    source_id,
                    only_if=lambda _row: source_awaits_first_scan(store, source_id),
                    prune="own",
                )
                if deleted:
                    _sel_log("source.delete", source_id=source_id)
                return deleted

            if not await asyncio.to_thread(_take_back):
                return web.json_response(
                    {"error": "this source is in use now", "code": "source_changed"}, status=409
                )
        else:
            await _audited_write(
                partial(store.delete_source_cascade, source_id),
                event="source.delete",
                fields={"source_id": source_id},
            )
    except Exception:
        logger.exception("delete_source failed: source_id=%s", source_id)
        return web.json_response({"error": "internal server error"}, status=500)
    return web.json_response({"status": "deleted"})


async def rename_source(request: web.Request) -> web.Response:
    """PATCH /api/knowledge/sources/{id} -- rename a source, or set a folder
    source's ``ignore_patterns``.

    ``name`` is required unless ``ignore_patterns`` is sent; ``uri`` (the source
    identity) stays immutable. Every field sent is checked before anything is
    written.
    """
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.rename")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_source_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    source_id = request.match_info["id"]
    row = await asyncio.to_thread(_source_row, store, source_id)
    if not row:
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    name = body.get("name")
    patterns = body.get("ignore_patterns")
    if name is not None or patterns is None:
        if not isinstance(name, str):
            return web.json_response({"error": "name must be a string"}, status=400)
        name = name.strip()
        if not name:
            return web.json_response({"error": "name cannot be empty"}, status=400)
        if len(name) > _MAX_SOURCE_NAME_LEN:
            return web.json_response(
                {"error": f"name must be {_MAX_SOURCE_NAME_LEN} characters or fewer"}, status=400
            )
        # JSON allows escaped lone surrogates; UTF-8, which SQLite binds the
        # name as, does not.
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            return web.json_response(
                {
                    "error": "name contains characters that cannot be encoded",
                    "code": "text_not_encodable",
                },
                status=400,
            )
    if patterns is not None:
        if row["source_type"] not in ("local_folder", "obsidian_vault"):
            return web.json_response(
                {
                    "error": "ignore_patterns can only be set on a folder source",
                    "code": "ignore_patterns_not_folder_source",
                },
                status=400,
            )
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            return web.json_response(
                {
                    "error": "ignore_patterns must be a list of strings",
                    "code": "ignore_patterns_invalid",
                },
                status=400,
            )
        limit_error = _ignore_patterns_limit_error(patterns)
        if limit_error is not None:
            return web.json_response(
                {"error": limit_error, "code": "ignore_patterns_too_large"}, status=400
            )
        patterns = [p.strip() for p in patterns if p.strip()]
    result: dict = {"ok": True}
    if name is not None:
        await _audited_write(
            partial(store.update_source, source_id, name=name),
            event="source.rename",
            fields={"source_id": source_id},
        )
        result["name"] = name
    if patterns is not None:
        # The next sweep applies the patterns; what is already indexed stays
        # (FolderWatcher._do_scan keeps a file the patterns alone exclude).
        if not await asyncio.to_thread(_set_ignore_patterns_row, store, source_id, patterns):
            return web.json_response({"error": "not found", "code": "source_not_found"}, status=404)
        result["ignore_patterns"] = patterns
    return web.json_response(result)


def _adopt_source(store, source_id: str, *, event: str):
    """Activate a source and stamp it adopted, in ONE off-loop take.

    Returns ``(outcome, row, props)``: ``"missing"`` when the row is gone,
    ``"denied"`` when its path is restricted, ``"ok"`` when it was activated.

    The ``properties`` mutation goes through ``store.merge_source_properties``,
    which reads and writes the blob under one ``BEGIN IMMEDIATE``. That is what
    closes the lost-update window, not the fact that this helper runs in one
    take: ``properties`` is a whole-column rewrite, so before this the read and
    the write were two statements on an autocommit connection and a concurrent
    pause could be erased by a resume that had read the older blob. On the loop
    that could not happen, because nothing else ran between the two statements;
    off the loop the database has to be the serialization point.

    One take still earns its keep for the rest: it puts the ``resolve()`` and
    sensitive-path check off the loop, which is filesystem I/O the coroutine was
    doing inline, and it keeps the check in front of the write, so a denied
    source is never activated.

    Confirming (or resuming) IS the user adopting this source, so stamp it as
    adopted in the same write that activates it. Without this, a row Kiro Crew
    registered itself would be refused by the scan funnel's gate immediately
    after the user satisfied that very gate, and bounce back to
    pending_confirmation.
    """
    row = _source_row(store, source_id)
    if not row:
        return "missing", None, {}
    # TOCTOU: re-resolve path in case the symlink was swapped since add-time
    if is_sensitive_path(str(Path(row["uri"]).resolve())):
        _sel_log(f"{event}_denied", source_id=source_id, reason="sensitive_path")
        return "denied", row, {}
    props = store.merge_source_properties(
        source_id,
        set_keys={AUTO_REGISTRATION_RETIRED_PROP: True},
        remove_keys=("scan_paused",),
        sync_status="active",
    )
    if props is None:
        # Deleted between the read above and the write. Same answer as a row
        # that was never there: the caller 404s.
        return "missing", None, {}
    _sel_log(event, source_id=source_id)
    return "ok", row, props


def _set_ignore_patterns_row(store, source_id: str, patterns: list[str]) -> bool:
    """Save a folder source's ignore patterns, in ONE off-loop take. False when
    the row is gone (deleted since the handler read it): nothing was written, so
    nothing is audited."""
    if store.merge_source_properties(source_id, set_keys={"ignore_patterns": patterns}) is None:
        return False
    _sel_log("source.ignore_patterns", source_id=source_id)
    return True


def _pause_source_row(store, source_id: str) -> bool:
    """Mark a source paused, in ONE off-loop take. False when the row is gone.

    The blob write goes through ``store.merge_source_properties`` for the reason
    ``_adopt_source`` documents: ``properties`` is a whole-column rewrite, so the
    read and the write happen under one ``BEGIN IMMEDIATE`` and a concurrent
    resume cannot erase this pause.

    The watcher's pre-scan skip reads the sync_status COLUMN, so this write is
    what stops the sweep from walking and delete-reconciling the whole folder;
    the deeper scan_paused gate in folder_watcher stops the ingestion itself.
    """
    if (
        store.merge_source_properties(
            source_id, set_keys={"scan_paused": True}, sync_status="paused"
        )
        is None
    ):
        return False
    _sel_log("source.pause", source_id=source_id)
    return True


async def confirm_source(request: web.Request) -> web.Response:
    """POST /api/knowledge/sources/{id}/confirm -- confirm and start scanning."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.confirm")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_source_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    source_id = request.match_info["id"]
    outcome, row, props = await asyncio.to_thread(
        _adopt_source, store, source_id, event="source.confirm"
    )
    if outcome == "missing":
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    if outcome == "denied":
        return web.json_response({"error": "Path is restricted for security reasons"}, status=403)
    # Trigger scan
    watcher = request.app.get("knowledge_watcher")
    if watcher:
        source = {
            "id": source_id,
            "uri": row["uri"],
            "source_type": row["source_type"],
            "properties": json.dumps(props),
        }
        # Paced like the watcher's own sweeps. This is the burst that costs the
        # most -- nothing is ingested yet, so every discovered file is new -- so
        # skipping the budget here would spend the whole folder before the first
        # sweep ever ran.
        task = asyncio.create_task(
            watcher._folder_watcher.scan_source(source, chunk_budget=folder_chunk_budget(props))
        )
        _track_scan_task(request.app, task)
    return web.json_response({"status": "scanning"})


async def pause_source(request: web.Request) -> web.Response:
    """POST /api/knowledge/sources/{id}/pause -- pause active scan."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.pause")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_source_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    source_id = request.match_info["id"]
    if not await asyncio.to_thread(_pause_source_row, store, source_id):
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    return web.json_response({"status": "paused"})


async def resume_source(request: web.Request) -> web.Response:
    """POST /api/knowledge/sources/{id}/resume -- resume paused scan."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.resume")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_source_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    source_id = request.match_info["id"]
    outcome, row, props = await asyncio.to_thread(
        _adopt_source, store, source_id, event="source.resume"
    )
    if outcome == "missing":
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    if outcome == "denied":
        return web.json_response({"error": "Path is restricted for security reasons"}, status=403)
    # Trigger scan to pick up remaining files
    watcher = request.app.get("knowledge_watcher")
    if watcher:
        source = {
            "id": source_id,
            "uri": row["uri"],
            "source_type": row["source_type"],
            "properties": json.dumps(props),
        }
        task = asyncio.create_task(
            watcher._folder_watcher.scan_source(source, chunk_budget=folder_chunk_budget(props))
        )
        _track_scan_task(request.app, task)
    return web.json_response({"status": "scanning"})


def _folder_file_rows(store, source_id: str) -> list:
    """A source's per-file scan state, in one off-loop take.

    Sync on purpose: the dashboard polls this every few seconds during a scan
    -- exactly the window in which the knowledge DB is contended. The caller
    dispatches this to a worker thread; ``store.db`` is thread-local, so the
    thread gets its own connection.
    """
    return store.db.execute(
        "SELECT file_path, status, error_message, mtime, content_hash, text_hash, item_ids, last_seen "
        "FROM folder_file_state WHERE source_id = ? ORDER BY last_seen DESC",
        (source_id,),
    ).fetchall()


async def list_source_files(request: web.Request) -> web.Response:
    """GET /api/knowledge/sources/{id}/files -- list files with scan status."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.files.read")
    if owner_denied is not None:
        return owner_denied
    # A hidden source lists like an absent one: no files.
    if await caller_hides_source(request, request.match_info["id"]):
        return web.json_response({"files": [], "total": 0, "done": 0, "failed": 0, "skipped": 0})
    store = _store(request)
    source_id = request.match_info["id"]
    rows = await asyncio.to_thread(_folder_file_rows, store, source_id)
    cut = await asyncio.to_thread(partial_documents, store, source_id)
    files = [
        {
            "file_path": r["file_path"],
            "status": r["status"] or "pending",
            "error_message": _redact(r["error_message"]) if r["error_message"] else None,
            "mtime": r["mtime"],
            "item_count": len(json.loads(r["item_ids"] or "[]")),
            # Only on a file the chunker cut: indexed_lines and document_lines.
            **cut.get(r["text_hash"] or r["content_hash"], {}),
        }
        for r in rows
    ]
    # Also count totals. A deduped file was read; its text lives in the copy it
    # matched, so it is finished work and counts as done.
    total = len(files)
    done = sum(1 for f in files if f["status"] in ("done", "deduped"))
    failed = sum(1 for f in files if f["status"] == "failed")
    skipped = sum(1 for f in files if f["status"] == "skipped")
    return web.json_response(
        {"files": files, "total": total, "done": done, "failed": failed, "skipped": skipped}
    )


async def _write_file_state(
    store, source_id: str, file_path: str, status: str, event: str
) -> web.Response:
    """``_set_file_state`` and its audit line in one worker take, as ``_audited_write`` does.

    A refused write audits ``<event>_refused`` and answers 409 ``file_being_read``.
    """

    def _write_and_audit() -> bool:
        written = _set_file_state(store, source_id, file_path, status)
        if written:
            _sel_log(event, source_id=source_id)
        else:
            _sel_log(f"{event}_refused", source_id=source_id, reason="file_being_read")
        return written

    if await asyncio.to_thread(_write_and_audit):
        return web.json_response({"status": status})
    return web.json_response(
        {
            "error": "This file is being read now. Try again once the read ends.",
            "code": "file_being_read",
        },
        status=409,
    )


async def retry_file(request: web.Request) -> web.Response:
    """POST /api/knowledge/sources/{id}/files/retry -- reset file to pending."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.file_retry")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_source_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    source_id = request.match_info["id"]
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    file_path = body.get("file_path", "")
    if not file_path:
        return web.json_response({"error": "file_path required"}, status=400)
    # The path check below runs Path() and is_sensitive_path(), which raise on a
    # number, list, object or bool: caller error, so a 400 rather than a 500.
    if (not_string := string_field_error("file_path", file_path)) is not None:
        return not_string
    try:
        restricted = await _run_path_probe(_file_path_restricted, file_path)
    except _PathProbeBusy:
        return _probe_busy_response(
            resource=str(file_path), operation="knowledge.source.file_retry"
        )
    if restricted:
        _sel_log("source.file.retry_denied", source_id=source_id, reason="sensitive_path")
        return web.json_response({"error": "path is restricted"}, status=403)
    return await _write_file_state(store, source_id, file_path, "pending", "source.file.retry")


async def skip_file(request: web.Request) -> web.Response:
    """POST /api/knowledge/sources/{id}/files/skip -- mark file as skipped."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source.file_skip")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_source_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    source_id = request.match_info["id"]
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    file_path = body.get("file_path", "")
    if not file_path:
        return web.json_response({"error": "file_path required"}, status=400)
    if (not_string := string_field_error("file_path", file_path)) is not None:
        return not_string
    try:
        restricted = await _run_path_probe(_file_path_restricted, file_path)
    except _PathProbeBusy:
        return _probe_busy_response(resource=str(file_path), operation="knowledge.source.file_skip")
    if restricted:
        _sel_log("source.file.skip_denied", source_id=source_id, reason="sensitive_path")
        return web.json_response({"error": "path is restricted"}, status=403)
    return await _write_file_state(store, source_id, file_path, "skipped", "source.file.skip")


# ---------- Config ----------


async def _url_allowed_hosts_or_none() -> list[str] | None:
    """The host list for ``GET /config``, or ``None`` when it cannot be read."""
    try:
        return await asyncio.to_thread(_doc_ingest_hosts)
    except DocIngestHostsUnavailable:
        return None


async def get_config(request: web.Request) -> web.Response:
    """GET /api/knowledge/config -- returns supported formats and status."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.config.read")
    if owner_denied is not None:
        return owner_denied
    pipeline = request.app.get("knowledge_pipeline")
    # ``FileReader.SUPPORTED`` contains '' (the empty suffix) to mark that
    # extensionless files (e.g. ``README``, ``Makefile``) are ingestable as
    # plain text. An empty string is not a valid HTML ``accept`` token, so we
    # keep ``supported_formats`` as the clean extension list and surface the
    # no-extension capability via an explicit boolean instead of stripping the
    # information away entirely.
    return web.json_response(
        {
            "enabled": pipeline is not None,
            "supported_formats": sorted(FileReader.SUPPORTED - {""}),
            "accepts_no_extension": "" in FileReader.SUPPORTED,
            "folder_picker": _folder_picker_available(request),
            # The hosts a web-page source may name; empty on a default config,
            # where the add form says that nothing can be fetched yet. None when
            # the list cannot be read, which the form shows as an error.
            "url_allowed_hosts": await _url_allowed_hosts_or_none(),
            # The bots a source can be for, for the page's audience picker.
            "audience_bots": await asyncio.to_thread(audience_bot_choices),
        }
    )
