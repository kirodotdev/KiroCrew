"""FolderWatcher -- recursive directory scanner for folder-type knowledge sources."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import math
import os
import stat
import traceback
from datetime import datetime
from fnmatch import fnmatch, fnmatchcase
from pathlib import Path
from typing import Callable, Collection

from kiro_crew import _sqlite_compat
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.embeddings import PRIORITY_NORMAL
from kiro_crew.platform_compat_links import strip_extended_length_prefix
from kiro_crew.security import as_written_refusal, is_sensitive_path
from kiro_crew.sel import sel

from .chunker import CHUNK_TOKEN_SIZE, MAX_CHUNKS_PER_FILE
from .dedup import dedup_document
from .folder_extraction_backfill import backfill_for_scan, backfill_last, put_back, refused_read
from .folder_extraction_backfill import write_if_failed as _write_if_failed
from .ingestion import FileTooLargeError, run_to_completion
from .kiroignore import KIROIGNORE_FILENAME
from .kiroignore import load as load_kiroignore
from .readers import FileReader, open_shared
from .store import is_auto_registered

# Paths are logged with %r: a name read from disk may hold a line break, and %s
# would write the text after it as a log record of its own.
logger = logging.getLogger(__name__)

# Build-output dirs are excluded because a rebuild deletes/recreates hundreds of
# hashed chunk files at once; indexing that churn drives a bulk delete pass whose
# per-file graph reload runs on the event loop and can stall it past the loop
# watchdog (dist/assets/*.js was the motivating case). Dot-dirs (.cache, .next,
# .venv) are already pruned separately by the startswith(".") rule in _walk.
# ``cdk.out`` is the same churn with a cost attached rather than a stall: AWS CDK
# rewrites hashed asset bundles and template JSON on every synth, so each build
# presents megabytes of generated JSON as changed content and the scan pays a
# fresh extraction call per chunk. Its name only CONTAINS a dot, so the
# dot-prefix rule never prunes it, and the bare ``out`` entry does not match it.
HARD_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv",
                  "dist", "build", "out", "target", "cdk.out"}
DEFAULT_MAX_FILES = 5000

# How many times a file left in 'scanning' is retried before its row is retired to
# 'failed'. The marker means "an attempt started and never reached a terminal state",
# so retrying it is the whole point of crash recovery -- but a retry is not free: it
# re-chunks the file and pays for one model extraction call per chunk plus a document
# summary. A file that interrupts the sweep every time (an input the reader hangs or
# dies on, a kill that always lands in the same place) would therefore be billed
# again on every sweep, forever, with nothing recording that it keeps losing. The cap
# turns that unbounded loop into a bounded one and leaves a 'failed' row the user can
# see and act on.
MAX_SCAN_ATTEMPTS = 3

# How many discovered files a scan processes between ``scan_paused`` re-reads.
# Running the check per file would be one on-loop sqlite SELECT against ``sources``
# for every discovered file (up to ``max_files``); re-reading on this interval
# instead keeps a mid-scan pause responsive while bounding the query count at
# ceil(files / _PAUSE_RECHECK_FILES) + 1.
_PAUSE_RECHECK_FILES = 100

# Extra skip dirs per source type
SOURCE_TYPE_SKIP_DIRS: dict[str, set[str]] = {
    "obsidian_vault": {".obsidian", ".trash"},
}

# Files that are never real documents, matched case-insensitively against the
# file basename for every folder source type in addition to any per-source
# ignore_patterns. Entries must therefore be lowercase.
#
# Two classes, for two different reasons:
#
# OS-generated temp / lock / junk files carry an otherwise-supported extension,
# so they are discovered, fail ingestion, and -- since failed files are never
# auto-retried -- leave a source permanently stalled below 100%. macOS
# AppleDouble sidecars (``._<name>.docx``) are the common case.
#
# Dependency lock files ingest successfully, which is worse: they are large,
# fully machine-generated, and answer no question a human would ask, yet every
# chunk costs one extraction call and a regenerated lock file is billed again on
# the next sweep. Several of them carry an extension no reader supports today,
# so the glob is what keeps them out regardless of what ``FileReader.SUPPORTED``
# accepts.
DEFAULT_IGNORE_GLOBS: tuple[str, ...] = (
    "._*",            # macOS AppleDouble resource forks
    ".ds_store",      # macOS Finder metadata
    "~$*",            # Microsoft Office lock / owner files
    ".~lock.*",       # LibreOffice lock files
    "thumbs.db",      # Windows thumbnail cache
    "desktop.ini",    # Windows folder settings
    "*.tmp",          # generic temp files
    "*.temp",
    "*.swp",          # vim swap files
    "*.swo",
    "*~",             # editor backup files
    ".#*",            # emacs lock files
    "*.crdownload",   # incomplete browser downloads
    "*.part",
    "*.partial",
    # Dependency lock files: generated resolution output, not documentation.
    "package-lock.json",     # npm
    "npm-shrinkwrap.json",
    "yarn.lock",             # Yarn
    "pnpm-lock.yaml",        # pnpm
    "bun.lockb",             # Bun (binary and text forms)
    "bun.lock",
    "poetry.lock",           # Python
    "uv.lock",
    "pipfile.lock",
    "cargo.lock",            # Rust
    "gemfile.lock",          # Ruby
    "composer.lock",         # PHP
    "packages.lock.json",    # NuGet
    "gradle.lockfile",       # Gradle
    "flake.lock",            # Nix
)


def _prop_str_set(value: object) -> set[str]:
    """Coerce a source property to a set of non-empty strings.

    Source ``properties`` are user-editable JSON, so anything may be in there;
    a bad value must degrade to "no extra entries", never raise mid-scan.
    """
    if not isinstance(value, list):
        return set()
    return {v.strip() for v in value if isinstance(v, str) and v.strip()}


def _prop_patterns(value: object) -> list[str]:
    """Coerce the ``ignore_patterns`` property to a list of non-empty strings.

    The add-source route stores ``properties`` as sent. A bare string would be
    walked character by character, so its ``*`` ignored every file, and a
    non-string entry raised inside the walk; either degrades to "no pattern",
    as the other list properties do. A string entry is kept exactly as stored.
    """
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and v]


def _prop_extensions(value: object) -> set[str] | None:
    """Coerce the ``include_extensions`` property to a lowercased ``.ext`` set.

    ``None`` (property absent, or not a list) means "no allowlist" -- today's
    behaviour for every source that does not set it. A list means an allowlist,
    INCLUDING an empty one, which allows nothing. Getting that distinction
    backwards would silently change what every existing source ingests.
    """
    if not isinstance(value, list):
        return None
    return {
        e.strip().lower() if e.strip().startswith(".") else f".{e.strip().lower()}"
        for e in value
        if isinstance(e, str) and e.strip()
    }


def _within(candidate: str, base: str) -> bool:
    """True when *candidate* is *base* or lives underneath it.

    Both sides are normalised (and case-folded where the platform is
    case-insensitive) before comparison, because ``commonpath`` returns a path in
    the platform's own separator form: on Windows a ``/``-separated input comes
    back ``\\``-separated and would never compare equal to the string it was
    derived from. Normalising both is also what keeps a sibling like
    ``/repo-evil`` from passing a naive ``startswith`` test against ``/repo``.
    """
    if not base:
        return True
    norm = os.path.normcase(os.path.normpath(base))
    try:
        return os.path.normcase(
            os.path.commonpath([os.path.normpath(candidate), norm])) == norm
    except ValueError:
        # Different drives on Windows -- definitionally not contained.
        return False


def _is_restricted(resolved: str, walked: str) -> bool:
    """Whether the file the walk found at *walked*, which resolves to *resolved*, is protected.

    The walk goes into a Windows folder junction, so a store in a moved application data
    folder can resolve to a path no rule names: it is judged by *walked* too.
    """
    if is_sensitive_path(resolved):
        return True
    walked = os.path.abspath(walked)
    return as_written_refusal(resolved, pre_resolved=True, handed=walked) is not None


def _resolve_at_ingest(file_path: str, root: str, confined: bool) -> tuple[str, str]:
    """Resolve *file_path* and, when *confined*, the source *root*.

    Both resolutions stat the disk, which a knowledge folder on a slow or network
    mount can hold for seconds, so ``_ingest_file`` runs this in a worker thread.
    The second value is ``""`` when unconfined, when *root* is unset, or when it
    cannot be resolved; a failure resolving *file_path* propagates to the caller.
    """
    resolved = str(Path(file_path).resolve())
    if not confined:
        return resolved, ""
    try:
        root_real = str(Path(root).resolve()) if root else ""
    except OSError:
        root_real = ""
    return resolved, root_real


#: Statuses whose bytes hash a retired stale includer keeps: 'failed'/'skipped'
#: name the version that failed, and 'scanning' keys its retry budget.
_KEEPS_BYTES_HASH = frozenset({"failed", "skipped", "scanning"})

#: Statuses no later sweep has to move: the terminal set ``spend.py`` counts as finished.
_SETTLED_STATUSES = frozenset({"done", "deduped", "failed", "skipped"})


def _prop_int(value: object) -> int:
    """Coerce a non-negative integer source property; 0 when absent or unusable.

    Floats are accepted because a source may already carry one, but a non-finite
    one is not: ``inf`` (which is what ``1e309`` parses to) survives a ``> 0``
    test and then raises in ``int()``.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    return int(value) if value > 0 else 0


def _rel_posix(rel_dir: str, name: str) -> str:
    """Join a walk-relative directory and an entry name into a ``/``-separated path.

    ``.kiroignore`` patterns are written with ``/``, so a Windows ``\\``-separated
    relative path has to be normalised or every pattern carrying a separator
    silently never matches.
    """
    if rel_dir in ("", "."):
        return name
    return f"{rel_dir.replace(os.sep, '/')}/{name}"


#: Per-source property that overrides the configured folder budget. Separate from
#: the config knob so one oversized folder can be paced harder (or, at 0, let run
#: unbounded) without changing the default every other folder gets.
CHUNK_BUDGET_PROP = "chunk_budget"


def walk_filters(props: dict, source_type: str = "local_folder") -> dict:
    """``FolderWatcher._walk`` keyword arguments for a source's properties.

    Shared with any caller that walks a folder outside a scan -- the add-source
    preview does -- so the files it counts are the files a sweep would take. A
    looser set there reports a count for files the scan then skips.
    """
    return {
        "ignore_patterns": _prop_patterns(props.get("ignore_patterns")),
        "extra_skip_dirs": (SOURCE_TYPE_SKIP_DIRS.get(source_type, set())
                            | _prop_str_set(props.get("extra_skip_dirs"))),
        "include_extensions": _prop_extensions(props.get("include_extensions")),
        "min_size": _prop_int(props.get("min_file_bytes")),
        "confine_to_root": bool(props.get("confine_to_root")),
    }


def _source_props(source: dict) -> dict:
    """A source row's properties as a dict, whatever shape the caller passed.

    The sweep hands over a parsed dict; the confirm and resume endpoints hand over the
    JSON text straight from the row. An unreadable or non-object blob reads as ``{}``,
    which is the safe direction here: it cannot make a row look adopted.
    """
    raw = source.get("properties")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def folder_chunk_budget(props: dict) -> int | None:
    """Chunks a hand-added folder source may ingest in one sweep; ``None`` = unbounded.

    Ingestion costs one LLM extraction call per chunk plus one summary call per
    file, on a pool of billed sessions, so an unpaced first scan of a source-code
    repository spends real money in minutes with nobody watching. The budget does
    not drop any file: the scan takes newest-first until the budget is reached and
    the rest resume on the next sweep from their ``folder_file_state`` rows.

    A per-source ``chunk_budget`` of 0 means "no bound" -- the explicit opt-out for
    a user who does want the whole folder in one burst. Absent, the configured
    default applies, and a configured 0 likewise removes the bound.

    ``properties`` is user-editable JSON reachable from the add-source request
    body, so an override of any other shape -- a float (``1e309`` parses to
    ``inf``, whose ``int()`` raises), a bool (an ``int`` subclass, so ``True``
    would read as a budget of 1), a string, a negative -- means "use the
    configured default" rather than an error. Nothing here may raise: this runs
    inside a request handler and inside a sweep, where a raise is a 500 or a
    skipped scan instead of a paced one.
    """
    override = props.get(CHUNK_BUDGET_PROP)
    if isinstance(override, int) and not isinstance(override, bool) and override >= 0:
        return override or None
    try:
        configured = int(KiroCrewConfig.load().knowledge.folder_ingest_chunk_budget)
    except Exception:
        # Read per call so the knob is live, matching the rest of the watcher.
        logger.debug("Could not read folder_ingest_chunk_budget", exc_info=True)
        return None
    return max(0, configured) or None


#: Average bytes per whitespace-separated word, including the separator.
_BYTES_PER_WORD = 6


def _estimated_chunks(size: int) -> int:
    """Chunks the chunker would produce for a file of *size* bytes.

    Derived from the chunker's own target rather than measured: a chunk targets
    ``CHUNK_TOKEN_SIZE`` tokens, ``_word_count`` approximates 1.3 tokens per word,
    and prose averages roughly ``_BYTES_PER_WORD`` bytes per word including its
    separator. Reading and chunking every file to be exact would cost the walk
    what the scan itself costs, and this number exists to show a user the order of
    magnitude before they commit -- so it is an estimate, never a bound the scan
    enforces.
    """
    words_per_chunk = max(1, int(CHUNK_TOKEN_SIZE / 1.3))
    chunks = -(-max(size, 1) // (words_per_chunk * _BYTES_PER_WORD))
    return min(chunks, MAX_CHUNKS_PER_FILE)


def max_files_prop(props: dict) -> int:
    """A source's ``max_files`` cap, falling back to :data:`DEFAULT_MAX_FILES`.

    Coerced because ``properties`` is user-editable JSON and the value is used in
    arithmetic; a non-positive, non-numeric or non-finite entry means "unset", not
    "cap at 0". ``inf`` has to be excluded explicitly -- it passes a ``> 0`` test
    and then raises in ``int()``.
    """
    value = props.get("max_files", DEFAULT_MAX_FILES)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return DEFAULT_MAX_FILES
    if isinstance(value, float) and not math.isfinite(value):
        return DEFAULT_MAX_FILES
    # A positive fraction below 1 truncates to 0, which would cap every file.
    return int(value) or DEFAULT_MAX_FILES


def scan_max_files(props: dict) -> int:
    """The ``max_files`` cap a folder scan applies, shared with the add-source preview.

    A non-negative, non-bool int is used as stored, ``0`` included, so ``0`` caps
    every file. Any other value reads through :func:`max_files_prop`: a string,
    float or null would raise in the scan's comparison or slice, and a negative int
    would slice from the end and drop the oldest files.
    """
    value = props.get("max_files", DEFAULT_MAX_FILES)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return max_files_prop(props)


def estimate_scan_cost(discovered: list[tuple[str, float]], *,
                       max_files: int = DEFAULT_MAX_FILES) -> dict:
    """What a first full scan of *discovered* would cost, in files and LLM calls.

    Mirrors the sweep's own newest-first ordering and file cap so the numbers
    describe the files that would actually be ingested, not everything the walk
    saw. ``llm_calls`` counts one extraction call per chunk plus the per-file
    source-summary call.
    """
    ordered = sorted(discovered, key=lambda f: f[1], reverse=True)
    capped = max(0, len(ordered) - max_files)
    ordered = ordered[:max_files]
    chunks = 0
    for path, _ in ordered:
        try:
            chunks += _estimated_chunks(os.path.getsize(path))
        except OSError:
            # A file that vanished between the walk and this stat contributes
            # nothing; the scan will not find it either.
            continue
    return {"files": len(ordered), "capped": capped, "chunks": chunks,
            "llm_calls": chunks + len(ordered)}


def _note_returned(not_found: Collection[str], unlisted: set[str],
                   unlisted_real: set[str]) -> None:
    """Add each path in *not_found* that exists again to the walk's unseen sets."""
    for path in not_found:
        if os.path.exists(path):
            unlisted.add(path)
            unlisted_real.add(
                os.path.normcase(strip_extended_length_prefix(os.path.realpath(path))))


def _dir_identity(path: str) -> tuple[int, int] | None:
    """``(st_dev, st_ino)`` of the directory at *path*, or ``None`` if it is not one."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino) if stat.S_ISDIR(st.st_mode) else None


class FolderWatcher:
    """Recursively scans a directory source, tracks file state, triggers ingestion."""

    def __init__(self, store, pipeline):
        self.store = store
        self.pipeline = pipeline
        self._locks: dict[str, asyncio.Lock] = {}

    def scanning_source_ids(self) -> set[str]:
        """Snapshot the source ids whose scans are running now.

        The per-file ingests inside a scan stamp the row's ``sync_status``
        'synced' after the first file, so the column reads finished while the
        rest of the folder is still queued. The scan lock is held for the
        whole walk-and-ingest, which makes it the signal that the row's counts
        are still moving.
        """
        return {source_id for source_id, lock in self._locks.items() if lock.locked()}

    async def scan_source(
        self,
        source: dict,
        *,
        chunk_budget: int | None = None,
        embed_priority: int = PRIORITY_NORMAL,
    ) -> dict:
        """Scan a folder source. Returns {new, changed, deleted, skipped, capped}.

        ``chunk_budget`` stops the scan once that many chunks have been ingested
        in THIS sweep, leaving the rest for later sweeps. ``None`` is unbounded.
        Callers resolve the value with :func:`folder_chunk_budget`, capped by the
        watcher's global ``knowledge.sweep_chunk_budget``.

        ``embed_priority`` is forwarded per scan. Scheduled sweeps choose the
        bulk pool while dashboard-triggered scans retain the normal default.

        **A source Kiro Crew registered itself is refused here, not scanned.** The two
        paths that registered folders on their own are gone, and with them the
        containment re-validation that made such a row safe to walk; a row can still
        exist, from a database written before the removal or from ``import_bundle``
        restoring a bundle's rows verbatim. The refusal lives in this method because
        this is the ONE funnel every scan goes through -- the watcher's sweep and both
        dashboard endpoints -- so no caller can reach a walk without passing it.
        Retirement moves the row to ``pending_confirmation``, which is what puts the
        Confirm control in front of the user; the refusal stands even when that write
        cannot take the lock, and the next attempt retries it.
        """
        source_id = source["id"]
        props = _source_props(source)
        if is_auto_registered(props):
            moved = await asyncio.to_thread(
                self.store.retire_auto_registered_folder, source_id)
            logger.info(
                "Refusing to scan knowledge source %s: it was registered "
                "automatically by a feature that no longer exists and needs "
                "confirmation first (retired now: %s)", source_id, moved)
            # Refusing to walk a tree is a permission decision, so it belongs in the
            # audit log next to this file's other two refusals -- and the paths this
            # replaced logged both their auto-add and their auto_scan_denied
            # decisions. `retired=` records whether the row also moved to
            # pending_confirmation, because a refusal that could not take the write
            # lock leaves the row for the next attempt and reads identically here
            # otherwise.
            sel().log_tool_invocation(
                session_key="watcher", agent="folder-watcher",
                tool_name="knowledge.source.scan_denied",
                outcome="denied",
                resources=(f"source_id={source_id} reason=auto_registered_unconfirmed "
                           f"retired={moved}"),
            )
            return {"new": 0, "changed": 0, "deleted": 0, "skipped": 0, "capped": 0,
                    "failed": 0, "chunks_ingested": 0, "unconfirmed": True}
        if source_id not in self._locks:
            self._locks[source_id] = asyncio.Lock()
        async with self._locks[source_id]:
            return await self._do_scan(
                source,
                chunk_budget=chunk_budget,
                embed_priority=embed_priority,
            )

    async def _do_scan(
        self,
        source: dict,
        *,
        chunk_budget: int | None = None,
        embed_priority: int = PRIORITY_NORMAL,
    ) -> dict:
        source_id = source["id"]
        uri = source["uri"]
        props = json.loads(source.get("properties") or "{}") if isinstance(
            source.get("properties"), str) else (source.get("properties") or {})

        # A knowledge folder can sit on a slow or network mount, so even this
        # existence check runs in a worker thread.
        root_identity = await asyncio.to_thread(_dir_identity, uri)
        if root_identity is None:
            logger.warning("Folder source %s path missing: %r", source_id, uri)
            return {"error": f"Directory not found: {uri}"}

        max_files = scan_max_files(props)
        source_type = source.get("source_type", "local_folder")
        filters = walk_filters(props, source_type)

        # 1. Load existing state, then discover files. Every ``folder_file_state``
        # read and write in this sweep is offloaded: ``store.db`` holds a per-thread
        # autocommit connection whose busy_timeout is 10s, and a query that waits on
        # the writer lock (a concurrent import_bundle, a dedup collapse) blocks the
        # whole event loop for that wait -- past the loop-stall watchdog on a slow
        # disk. The store's on-loop guard names this exact frame. The state comes
        # first because the walk reports which TRACKED files only the ignore
        # patterns exclude (step 4 keeps those).
        existing = await asyncio.to_thread(self._load_state, source_id)
        screened: set[str] = set()
        pattern_ignored: set[str] = set()
        unlisted: set[str] = set()
        unseen_real: set[str] = set()
        not_found: set[str] = set()
        discovered = await asyncio.to_thread(
            self._walk, uri, screened_out=screened, tracked=set(existing),
            pattern_ignored=pattern_ignored, unlisted=unlisted,
            unlisted_real=unseen_real, not_found=not_found, **filters)
        # A root that vanished during the walk (a drive unplugged, a share
        # dropped, the folder renamed) reads as not found for every directory
        # still to be listed, which the walk takes as gone. Checked again here,
        # the scan ends as one that starts without its root does, and keeps
        # every row and item. The identity is compared, not only the existence:
        # an unmount leaves the empty mount-point directory behind at the same
        # path. shortcut: a nested volume that vanishes while the root stays is
        # not covered; re-list the parent of each not-found directory if that
        # case is reported.
        if await asyncio.to_thread(_dir_identity, uri) != root_identity:
            logger.warning("Folder source %s path vanished during the scan: %r", source_id, uri)
            return {"error": f"Directory not found: {uri}"}
        # A path the walk found missing that is there now (its root moved away
        # and back mid-walk) was not deleted: it counts as unseen, as an
        # unlistable one does. ``exists`` follows links, so a symlink whose
        # target is gone is still removed.
        if not_found:
            await asyncio.to_thread(_note_returned, not_found, unlisted, unseen_real)

        # Capture all discovered paths before cap (for accurate deletion detection)
        all_discovered_paths = {fp for fp, _ in discovered}
        # An AsciiDoc ``include::`` may inline only a file this walk selected, so
        # every walk rule holds for included text at the time the includer is
        # read; an includer whose recorded targets are not all in a later walk
        # is read again (step 4). Built from the
        # FULL walk (not the capped list) and handed to every file; only the
        # AsciiDoc reader uses it.
        # The members are the resolved strings the walk itself screened, never a
        # second resolution: a name re-pointed after the walk cannot admit a file
        # the walk rejected. They are normcased once here so the reader can look
        # a candidate up without copying the set per document, and lose Windows'
        # extended-length prefix the same way: a ``\\?\`` root keeps it through
        # ``realpath``, while the kernel's path of an opened include never has it.
        include_paths = frozenset(
            os.path.normcase(strip_extended_length_prefix(r)) for r in screened)

        # Newest first, unconditionally: it is the order both the file cap and the
        # chunk budget need, so the most recently touched documents are the ones
        # that land when either bound truncates the sweep.
        discovered.sort(key=lambda f: f[1], reverse=True)
        walked = discovered

        # 2. Enforce cap
        capped = 0
        if len(discovered) > max_files:
            capped = len(discovered) - max_files
            discovered = discovered[:max_files]
            logger.warning("Source %s: capped at %d files (%d skipped)", source_id, max_files, capped)

        # 3. Load the include records, off the loop like the state above.
        records = await asyncio.to_thread(self._load_include_records, source_id)
        now = datetime.now().isoformat()

        stats: dict[str, int] = {"new": 0, "changed": 0, "deleted": 0, "skipped": 0, "capped": capped, "failed": 0}
        ingested_paths: list[str] = []  # files (re)ingested this scan, for targeted dedup
        chunks_ingested = 0  # against chunk_budget

        # 4. Detect deleted files (use full set, not capped set, to avoid false deletions).
        # A file that only the source's ignore patterns now exclude, and whose row still
        # holds indexed items, is kept as it is with no further updates: editing the
        # patterns never removes indexed content. Deleting the file, or any other rule
        # excluding it, still does.
        # A file this walk could not see -- its directory failed to list, or the
        # file failed to stat (a permission change, a network mount that dropped
        # out mid-walk) -- is not known to be deleted, so its row and items stay.
        unlisted_dirs = tuple(os.path.join(d, "") for d in unlisted)

        def _unseen(fp: str) -> bool:
            return fp in unlisted or fp.startswith(unlisted_dirs)

        removed = [fp for fp in existing if fp not in all_discovered_paths
                   and not _unseen(fp)
                   and not (fp in pattern_ignored
                            and json.loads(existing[fp].get("item_ids") or "[]"))]
        # An includer's indexed text holds every target its record names. One that
        # left this walk (deleted, newly excluded, or now rejected by a walk rule;
        # the walk set is pre-cap, so a capped part still counts while it exists)
        # makes the includer stale. Recomputed every sweep from the record and the
        # walk, with nothing marked, so a stopped or cancelled sweep loses nothing.

        # Targets are recorded resolved and normcased, the form the walk gave the
        # unseen paths in: an unseen target is not a gone one either.
        unseen_real_dirs = tuple(os.path.join(d, "") for d in unseen_real)

        def _target_present(target: str) -> bool:
            return (target in include_paths or target in unseen_real
                    or target.startswith(unseen_real_dirs))

        def _targets_gone(fp: str) -> bool:
            targets = records.get(fp, [])
            return targets is None or not all(_target_present(t) for t in targets)

        gone = sorted(fp for fp in existing if fp in all_discovered_paths and _targets_gone(fp))
        if gone:
            # The stale text leaves now, in this sweep, as the removed file's own
            # items do below, whatever the chunk budget, a pause or a failed
            # re-read later does.
            await run_to_completion(
                lambda: self._retire_stale_include_text(source_id, gone, removed))
            for fp in gone:
                existing[fp].update(item_ids="[]", text_hash=None)
                if existing[fp].get("status") not in _KEEPS_BYTES_HASH:
                    existing[fp]["content_hash"] = ""
        # Each stale row the scan can read is read first, past the file cap; a 'failed'/'skipped'
        # one only as step 5's gate allows. So is an includer an earlier sweep retired but did not
        # reach (empty bytes hash), even if its target came back, and one left 'scanning', which may
        # hold a newer group than its record names. Both have a record: retirement keeps it, and a
        # group is never named before its record is written.
        reread = {
            fp for fp in records
            if fp in existing and fp in all_discovered_paths
            and existing[fp].get("status") not in ("failed", "skipped")
            and (existing[fp].get("status") == "scanning"
                 or not existing[fp].get("content_hash"))}
        reread.update(fp for fp in gone if existing[fp].get("status") not in ("failed", "skipped"))
        selected, repairs, refused = await backfill_for_scan(self.store, source_id, props, self.pipeline, existing, walked, discovered)
        reread.update(repairs)
        if reread:
            discovered = ([f for f in walked if f[0] in reread]
                          + [f for f in discovered if f[0] not in reread])
        discovered = backfill_last(discovered, repairs, refused, existing)
        for file_path in removed:
            await self._handle_deleted(source_id, file_path, existing[file_path])
            stats["deleted"] += 1
        # A kept pattern-ignored row never reaches step 5, so one left 'pending' (a
        # Retry) or 'scanning' (an interrupted re-ingest) would never settle. It is
        # written 'done', as it holds items, with an empty bytes hash: those items
        # may predate the file's current content, so a later sweep that walks the
        # file again re-reads it instead of trusting the row.
        for fp in sorted(pattern_ignored.difference(removed)):
            kept = existing.get(fp)
            if kept is None or kept.get("status") in _SETTLED_STATUSES:
                continue
            await self._persist_state(
                source_id, fp, "", kept.get("mtime") or 0, kept.get("item_ids") or "[]",
                now, "done", commit=False)

        # 5. Process discovered files
        namespace = props.get("namespace", "default")
        # Pause is a user-driven cancel, so it must still land mid-scan — but
        # re-reading ``sources.properties`` once per file cost one on-loop sqlite
        # SELECT per discovered file (up to max_files, 10,000 by default). Check
        # once up front, then only every _PAUSE_RECHECK_FILES files: a pause
        # still takes effect within a bounded number of files instead of costing
        # a query per file.
        paused = await asyncio.to_thread(self._is_paused, source_id)
        # ``last_seen`` touches for unchanged files are accumulated and flushed
        # as a single executemany instead of one UPDATE per file. They carry no
        # per-row logic and were already committed in the batch commit below, so
        # deferring them to the flush changes nothing an in-scan reader can see.
        last_seen_batch: list[tuple[str, str, str]] = []
        stopped_by_pause = False
        for idx, (file_path, mtime) in enumerate(discovered):
            if idx and idx % _PAUSE_RECHECK_FILES == 0:
                paused = await asyncio.to_thread(self._is_paused, source_id)
            if paused:
                # Leaves through the common tail, not a return: the files this
                # sweep already ingested still count against the sweep's chunk
                # budget and still get their targeted dedup.
                stopped_by_pause = True
                break

            state = existing.get(file_path)

            # 'skipped' waits for the user, and so does an unchanged 'failed' row the pool did not refuse.
            if state and (state.get("status") == "skipped" or (state.get("status") == "failed" and file_path not in refused and mtime == state.get("mtime", 0))):
                stats["skipped"] += 1
                continue

            # 'deduped' means the content was already in the Library when this file
            # was last seen -- a statement about that content, not a defect in the
            # file, so it is gated on mtime exactly like 'done'. An unchanged file
            # costs nothing; an edited one is reconsidered and lands if its new
            # content is unique. Skipping it unconditionally would strand it: the
            # marker outlives the copy that caused it, so the file could never be
            # indexed again even after the other copy was deleted.
            forced = file_path in reread
            if (state and not forced and state.get("status") in ("done", "deduped")
                    and state.get("content_hash")
                    and mtime == state.get("mtime", 0)):
                # Unchanged — just update last_seen
                last_seen_batch.append((now, source_id, file_path))
                continue

            # mtime changed or new/interrupted file — check content hash
            content_hash = await asyncio.to_thread(self._hash_file, file_path)
            if not content_hash:
                stats["skipped"] += 1
                continue

            # A row still holding 'scanning' belongs to an attempt that never reached
            # a terminal state -- the sweep was interrupted (process exit, task
            # cancellation) between the marker below and the write that would have
            # replaced it. Retrying is correct, but each retry re-ingests the file at
            # full cost, so the retries are counted and the row is retired once the
            # budget is spent.
            #
            # The budget belongs to the VERSION that kept failing, not to the path:
            # the hash on the interrupted row identifies what was being ingested.
            # Equal hashes mean the same attempt is about to be repeated, so the cap
            # applies. A DIFFERENT hash is a document that has never been tried, and
            # it starts with a full budget -- retiring it would strand new content
            # behind a retirement earned by content the user has already replaced.
            # This is why the hash is read first: the decision cannot be made without
            # it, and it costs one read on the single sweep that retires the row
            # (later sweeps take the 'failed' gate above until the file changes).
            prior_attempts = int(state.get("attempts") or 0) if state else 0
            if state and state.get("status") == "scanning":
                if content_hash != state.get("content_hash"):
                    prior_attempts = 0
                elif prior_attempts >= MAX_SCAN_ATTEMPTS:
                    # Retirement is terminal, so it clears the count like every other
                    # terminal write: what keeps the file out of later sweeps is the
                    # 'failed' gate above, not a spent budget. Carrying the exhausted
                    # count onto the row would make the user's retry -- which clears
                    # the status but not the count -- re-enter the scan already over
                    # budget and be retired again by the very next sweep.
                    await self._persist_state(
                        source_id, file_path, content_hash, mtime,
                        state.get("item_ids", "[]") or "[]", now, "failed",
                        f"ingestion did not complete after {MAX_SCAN_ATTEMPTS} attempts",
                        commit=False)
                    stats["failed"] += 1
                    continue

            if state and not forced and state.get("status") in ("done", "failed") and file_path not in refused and content_hash == state.get("content_hash"):
                if state["status"] == "done":  # touched but content unchanged
                    await self._persist_state(source_id, file_path, content_hash, mtime, state.get("item_ids", "[]"), now, "done", commit=False)
                else:  # a 'failed' row keeps its reason, unless a Skip or Retry replaced it
                    await _write_if_failed(self, source_id, file_path, content_hash, mtime, now, "failed", state.get("error_message"))
                continue

            # A row that owned nothing holds a claim for its PREVIOUS content. The
            # file has changed, so that claim now points at the wrong document and
            # has to go before the new content lands.
            if state:
                await asyncio.to_thread(
                    self.store.release_stale_claim,
                    source_id,
                    state.get("content_hash"),
                    content_hash,
                    json.loads(state.get("item_ids", "[]") or "[]"),
                    state.get("text_hash"),
                )

            # New or changed file — ingest
            if state and state.get("status") == "done":
                old_ids = json.loads(state.get("item_ids", "[]"))
                stats["changed"] += 1
            else:
                old_ids = json.loads(state.get("item_ids", "[]")) if state else []
                if not state:
                    stats["new"] += 1

            # Mark scanning before processing (crash recovery: scanning = interrupted).
            # The incremented attempt count rides along, so the row itself carries how
            # much of its retry budget is left even though nothing else in this sweep
            # survives an abrupt exit.
            if not state or state.get("status") != "failed":
                await self._persist_state(source_id, file_path, content_hash, mtime, json.dumps(old_ids), now, "scanning", attempts=prior_attempts + 1)
            elif not await _write_if_failed(self, source_id, file_path, content_hash, mtime, now, "scanning", attempts=prior_attempts + 1):
                stats["skipped"] += 1  # a Skip or Retry pressed since the sweep loaded the row stands
                continue

            # For every file, not only an AsciiDoc name: the reader is picked by
            # the resolved suffix, so a `.md` link to an `.adoc` file inlines too.
            included: set[str] = set()
            # Chunks the pipeline reached, so a failed ingest is charged for the
            # extraction calls it spent before failing.
            attempted = [0]

            def _count_extracted(stage: str, done: int, _total: int,
                                 _attempted: list[int] = attempted) -> None:
                if stage == "extracting":
                    _attempted[0] = done

            item_ids, outcome = await self._ingest_file(
                file_path, source_id, namespace, props, old_ids, root=uri,
                embed_priority=embed_priority, include_paths=include_paths, included=included,
                on_progress=_count_extracted, read_stamps=selected.get(file_path, {} if file_path in refused else None),
                on_duplicate=lambda text_hash: self._record_deduped_state(
                    source_id, file_path, content_hash, mtime, now, text_hash, included))
            if outcome == "refused":
                await put_back(self, source_id, file_path, existing[file_path], now, stats, reread, selected, refused)
            elif item_ids is None:
                # Ingestion failed. The 'scanning' marker above is only a crash hint,
                # so it has to be replaced with a terminal status here rather than
                # left to whichever branch inside _ingest_file returned: a row that
                # keeps the marker is re-ingested, at full cost, on every later sweep.
                # Writing it from the caller also restores the content hash and mtime
                # the marker carried, which is what lets the UI say WHICH version of
                # the file failed. The reason recorded by _ingest_file is preserved:
                # read and re-written inside ONE worker hop, so the read cannot be
                # split from the write by a cancellation between two awaits.
                def _fail_preserving_reason(
                        _sid=source_id, _fp=file_path, _ch=content_hash, _mt=mtime,
                        _ids=json.dumps(old_ids), _now=now) -> None:
                    self._update_state(
                        _sid, _fp, _ch, _mt, _ids, _now, "failed",
                        self._current_error(_sid, _fp), commit=False)

                await run_to_completion(_fail_preserving_reason)
                stats["failed"] += 1
                if chunk_budget and attempted[0]:
                    chunks_ingested += attempted[0]
                    if chunks_ingested >= chunk_budget:
                        stats["chunks"] = chunks_ingested
                        stats["budget_reached"] = 1
                        break
                if outcome == "stopped":
                    break
            elif outcome == "deduped":
                # Refused by the pre-ingest gate: this exact content is already in
                # the Library under another source. 'deduped' -- the same status the
                # dedup sweep writes -- records WHY the file has no item group, so a
                # later scan can tell it apart from an ingest that produced nothing.
                # The row itself was written by the ``on_duplicate`` finalizer above,
                # inside the gate's own run-to-completion hop, because the gate has
                # already committed by the time it reports back and a cancellation
                # here would leave that commit unrecorded.
                stats["skipped"] += 1
            else:
                kept_group = bool(item_ids) and set(item_ids) <= set(old_ids)
                # Only lands when the commit callback's own write did not: see
                # _settle_done. Drained like _persist_state.
                await run_to_completion(functools.partial(
                    self._settle_done, source_id, file_path, content_hash, mtime,
                    list(item_ids), now, None if kept_group else included))
                if not kept_group:
                    # A kept group ingested nothing new; dedup could collapse its edit.
                    ingested_paths.append(file_path)
                if chunk_budget:
                    # A kept old group (an item edited during the read) still cost the extraction.
                    chunks_ingested += attempted[0] if kept_group else len(item_ids)
                    if chunks_ingested >= chunk_budget:
                        # Stop this sweep. Files not reached simply have no state
                        # row (or keep their old one), so the next sweep resumes
                        # from them -- the existing status column already carries
                        # the resume point and no extra bookkeeping is needed.
                        stats["chunks"] = chunks_ingested
                        stats["budget_reached"] = 1
                        break

        await asyncio.to_thread(
            self._flush_last_seen_and_commit, last_seen_batch)
        # Always report chunks consumed so the caller can track global budget.
        stats["chunks_ingested"] = chunks_ingested
        # Targeted cross-source dedup for each newly ingested/changed file, so a folder
        # copy collapses any matching one-shot upload. O(k*n) over the k changed files
        # rather than a full O(n^2) corpus sweep (knowledge/dedup.py).
        if getattr(self.pipeline, "_dedup_enabled", True):
            # Offloaded in ONE hop for all k files: dedup_document rebuilds the entire
            # entity graph per collapse (_load_graph), so the cost scales with the
            # corpus AND the number of duplicates found. Run inline it stalls the loop
            # past the loop-stall watchdog on a large KB and the supervisor respawns
            # straight into the same scan -- a crash loop. Mirrors the already-offloaded
            # dedup sites in ingestion.py and watcher.py; the RLock-guarded graph plus
            # thread-local sqlite connections make this thread-safe.
            await asyncio.to_thread(self._dedup_ingested, source_id, ingested_paths)
        if stopped_by_pause:
            return {**stats, "status": "paused"}
        return stats

    def _dedup_ingested(self, source_id: str, paths: list[str]) -> None:
        """Targeted cross-source dedup for each freshly ingested path.

        Synchronous by design and always reached through ``asyncio.to_thread`` --
        it is the blocking half of the scan and must never run on the event loop.
        One path's failure must not abandon the rest, so each is guarded.
        """
        for fpath in paths:
            try:
                dedup_document(self.store, source_id, file_path=fpath, apply=True)
            except Exception:
                logger.debug("Per-file dedup skipped for %r", fpath, exc_info=True)

    def _walk(self, root: str, ignore_patterns: list[str], extra_skip_dirs: set[str],
              include_extensions: set[str] | None = None,
              min_size: int = 0,
              confine_to_root: bool = False,
              screened_out: set[str] | None = None,
              tracked: Collection[str] = (),
              pattern_ignored: set[str] | None = None,
              unlisted: set[str] | None = None,
              unlisted_real: set[str] | None = None,
              not_found: set[str] | None = None) -> list[tuple[str, float]]:
        """Walk directory, return [(file_path, mtime)] for supported files.

        ``unlisted``, when given, receives each directory the walk could not list
        and each file it could not ``stat``. Neither is a deletion: the file may
        still be on disk, so the caller keeps what it already indexed there.
        ``unlisted_real``, when given, receives the same paths resolved,
        normcased and without Windows' extended-length prefix, the form an
        include record names its targets in.

        ``not_found``, when given, receives each directory below *root* whose
        listing and each file whose ``stat`` answered not found. The walk takes
        those as gone; the caller checks them again before deleting, because a
        root moved away and back mid-walk answers not found for a file that is
        still there.

        ``screened_out``, when given, receives the resolved path each returned
        file was screened under (``is_sensitive_path``, ``confine_to_root``).

        ``pattern_ignored``, when given, receives each file in ``tracked`` that
        ``ignore_patterns`` alone excluded. A pattern drops any other file before
        it is resolved or stat'ed, so an ignored tree costs only its listing.

        ``include_extensions`` NARROWS what is taken; it can never widen it. A
        value of ``None`` means "no extension allowlist" -- every reader-supported
        extension is taken, which is the behaviour of every source that does not
        set the property. An EMPTY set means "no extension is allowed", so
        nothing is taken; the two must not be conflated, or setting the property
        would silently change what an existing source ingests.

        ``min_size`` drops files below a byte floor, using the ``stat`` this walk
        already performs for the mtime rather than a second syscall.

        ``confine_to_root`` drops a file whose RESOLVED path lands outside *root*.
        ``os.walk`` does not descend directory symlinks, but a FILE symlink is
        followed on open, so a tracked document that is itself a symlink pointing
        outside the registered root otherwise gets that external file indexed. It is off by default because for a folder the user
        registered by hand, following a link they put there is their choice; it is
        on for an auto-registered source, where nobody confirmed the scope and
        content from outside the registered tree is never what was asked for.
        """
        supported = FileReader.SUPPORTED
        results = []
        skip_dirs = HARD_SKIP_DIRS | extra_skip_dirs
        # Root-level rules only, re-read each sweep so editing the file takes effect
        # without touching the source's properties.
        kiroignore = load_kiroignore(root)
        root_real = ""
        if confine_to_root:
            try:
                root_real = str(Path(root).resolve())
            except OSError:
                return []

        def _note_unseen(path: str) -> None:
            # Resolved here, in the walk's worker thread: realpath touches the
            # filesystem, and a stalled mount must not stall the event loop.
            if unlisted is not None:
                unlisted.add(path)
            if unlisted_real is not None:
                unlisted_real.add(
                    os.path.normcase(strip_extended_length_prefix(os.path.realpath(path))))

        def _unlistable(err: OSError) -> None:
            # A directory that vanished after its parent was listed is gone, not
            # unseen; only a listing that failed for another reason keeps its files.
            # The root has no listed parent: a root that fails to list, for any
            # reason, leaves every file unseen, even if it is back by the time
            # the scan checks the root again.
            if not err.filename:
                return
            failed = os.fspath(err.filename)
            if failed == root or not isinstance(err, (FileNotFoundError, NotADirectoryError)):
                _note_unseen(failed)
            elif not_found is not None:
                not_found.add(failed)

        for dirpath, dirnames, filenames in os.walk(root, onerror=_unlistable):
            rel_dir = os.path.relpath(dirpath, root)
            # Prune skip dirs in-place.
            # Windows: the `.`-prefix hidden check is POSIX-centric — Windows marks
            # hidden via the NTFS hidden attribute, not a dotfile name, so some
            # dirs that are hidden on Windows aren't pruned (benign over-ingestion).
            dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".")]
            if kiroignore is not None:
                # Excluded directories are PRUNED, not filtered per file, so a huge
                # generated tree (cdk.out, coverage output) is never descended.
                dirnames[:] = [
                    d for d in dirnames
                    if not kiroignore.is_ignored(_rel_posix(rel_dir, d), is_dir=True)]

            for fname in filenames:
                # The rule file is configuration, not a document. Its extensionless
                # name is in FileReader.SUPPORTED, so it would otherwise be indexed.
                if rel_dir == "." and fname == KIROIGNORE_FILENAME:
                    continue
                # Skip OS-generated temp/lock/junk files (basename, case-insensitive)
                if any(fnmatch(fname.lower(), pat) for pat in DEFAULT_IGNORE_GLOBS):
                    continue
                rel_path = os.path.join(rel_dir, fname) if rel_dir != "." else fname
                full_path = os.path.join(dirpath, fname)
                # Patterns are written with "/" separators, so the path has to be
                # normalized before matching or every pattern containing a
                # separator silently never matches on Windows.
                #
                # `fnmatchcase`, NOT `fnmatch`: `fnmatch` runs both operands
                # through `os.path.normcase`, which folds case on Windows and is
                # the identity on POSIX. These patterns are persisted source
                # configuration, so a case-folding match makes one stored
                # property select different files depending on which supported
                # host runs the scan -- on Windows `SECURITY.md` would also
                # swallow `security.md`. The pattern is authoritative on every
                # host. The "/" normalization above is what carries separator
                # patterns, since `fnmatchcase` folds neither operand.
                pattern_hit = any(
                    fnmatchcase(rel_path.replace(os.sep, "/"), pat) for pat in ignore_patterns)
                if pattern_hit and full_path not in tracked:
                    continue
                if kiroignore is not None and kiroignore.is_ignored(
                        _rel_posix(rel_dir, fname), is_dir=False):
                    continue
                # Extension filter
                ext = Path(fname).suffix.lower()
                if ext not in supported and ext != ".canvas":
                    continue
                if include_extensions is not None and ext not in include_extensions:
                    continue
                resolved = str(Path(full_path).resolve())
                if _is_restricted(resolved, full_path):
                    continue
                if confine_to_root and not _within(resolved, root_real):
                    logger.debug("Skipping %r: resolves outside %r", full_path, root_real)
                    continue
                try:
                    st = os.stat(full_path)
                except (FileNotFoundError, NotADirectoryError):
                    # Deleted since the listing, or a symlink whose target (or a
                    # directory on its path) is gone.
                    if not_found is not None:
                        not_found.add(full_path)
                    continue
                except OSError:
                    _note_unseen(full_path)
                    continue
                if min_size and st.st_size < min_size:
                    continue
                # Last, so a file reported here is one every other rule would take.
                if pattern_hit:
                    if pattern_ignored is not None:
                        pattern_ignored.add(full_path)
                    continue
                results.append((full_path, st.st_mtime))
                if screened_out is not None:
                    screened_out.add(resolved)

        return results

    def _load_state(self, source_id: str) -> dict[str, dict]:
        """Load folder_file_state rows for this source."""
        rows = self.store.db.execute(
            "SELECT file_path, content_hash, text_hash, mtime, item_ids, last_seen, status, error_message, attempts FROM folder_file_state WHERE source_id = ?",
            (source_id,)).fetchall()
        return {r["file_path"]: dict(r) for r in rows}

    def _current_error(self, source_id: str, file_path: str) -> str | None:
        """The reason already recorded on this row, if any.

        The failure branches inside ``_ingest_file`` write the specific cause; the
        caller then re-writes the row to make the status transition terminal, and
        reads the cause back so replacing the row does not discard it.
        """
        row = self.store.db.execute(
            "SELECT error_message FROM folder_file_state "
            "WHERE source_id = ? AND file_path = ?", (source_id, file_path)).fetchone()
        return row["error_message"] if row else None

    def _update_state(self, source_id: str, file_path: str, content_hash: str, mtime: float, item_ids: str, now: str, status: str = "done", error_message: str | None = None, *, attempts: int = 0, commit: bool = True, included: set[str] | None = None):
        """Write one state row. Synchronous: callers on the event loop use
        :meth:`_persist_state`, which runs this on a worker thread. *included*,
        when given, replaces the file's include record first."""
        if included is not None:
            self._write_include_record(source_id, file_path, included)
        self._write_state_row(source_id, file_path, content_hash, mtime, item_ids, now,
                              status, error_message, attempts=attempts)
        if commit:
            self.store.db.commit()

    async def _persist_state(self, *args, **kwargs) -> None:
        """:meth:`_update_state`, off the event loop and drained under cancellation.

        ``run_to_completion`` rather than a bare ``to_thread``: every row this
        writes is a marker the NEXT sweep reads to decide whether to re-ingest
        (``scanning`` = interrupted, retry; ``done``/``failed`` = terminal). A
        cancellation that dropped the write while it was still queued would
        leave the previous marker standing over data that has already moved on
        -- the same orphan window the ingest finalizers close the same way.
        ``store.db`` is per-thread and autocommit, so the write is complete when
        the hop returns; the ``commit`` flag is honoured but has nothing left to
        flush on that connection.
        """
        await run_to_completion(lambda: self._update_state(*args, **kwargs))

    def _deduped_text_hash(self, content_hash: str) -> str | None:
        """Text hash for a row the pre-ingest gate refused, or ``None``.

        A refused row owns nothing, so it has no items to derive the text hash
        from -- and it is exactly the row that later needs one, because releasing
        its claim is what stops a folder being handed a document whose file is
        gone. Take it from the byte-identical row it was refused against: equal
        bytes through the same reader give equal text, so this is derived rather
        than guessed. ``None`` when there is no sibling to derive from; the
        ownership lookup coalesces to content_hash for such a row, which is the
        right answer wherever it can be reached (the gate can only have refused a
        plaintext file in that situation, and for plaintext the two are equal).
        """
        if not content_hash:
            return None
        sib = self.store.db.execute(
            "SELECT text_hash FROM folder_file_state "
            "WHERE content_hash = ? AND text_hash IS NOT NULL LIMIT 1",
            (content_hash,)).fetchone()
        return sib["text_hash"] if sib else None

    def _surviving_group(self, source_id: str, file_path: str) -> list[str]:
        """This file's group per :meth:`KnowledgeStore.surviving_group_in_txn`.

        Never on the event loop, and only inside the caller's write transaction.

        Returning empty is not proof that this source owns nothing for the
        document. The duplicate finalizer stores the gate's extracted-text hash
        before commit, so a later cascade can adopt a transformed document into
        this exact row. This read preserves an adoption that already landed.
        """
        return self.store.surviving_group_in_txn(
            "folder_file_state", source_id, file_path)

    def _record_deduped_state(self, source_id: str, file_path: str, content_hash: str,
                              mtime: float, now: str,
                              text_hash: str | None = None,
                              included: set[str] | None = None) -> None:
        """Terminal write for a file the pre-ingest gate refused.

        Invoked BY the gate as its ``on_duplicate`` finalizer, from inside the
        gate's own ``BEGIN IMMEDIATE`` and on its worker thread. It therefore takes
        no lock and no transaction of its own: the delete of the previous group, the
        location claim on the holder's items, the terminal job row and this record
        are one atomic unit. Nothing can observe a claim without the row that names
        it, and nothing can interleave between them.

        The group is DERIVED rather than assumed empty, because a
        ``delete_source_cascade`` that committed BEFORE this transaction took the
        lock may already have reassigned the surviving item here and adopted it into
        this row. Predicting ``[]`` would erase that and leave the last copy owned
        by this source but named by no row: unreachable by the deleted-file path,
        and undeletable.
        """
        adopted = self._surviving_group(source_id, file_path)
        if included is not None:
            # The claim names the includer's expanded text, so its targets commit
            # with it.
            self._write_include_record(source_id, file_path, included)
        self._write_state_row(
            source_id, file_path, content_hash, mtime, json.dumps(adopted), now,
            "done" if adopted else "deduped", known_text_hash=text_hash)

    def _mark_committed(self, source_id: str, file_path: str, item_ids: list[str],
                        included: set[str] | None) -> None:
        """Turn the 'scanning' marker into the 'done' row naming *item_ids*.

        A targeted UPDATE: the marker already carries the file's content hash and
        mtime. No transaction control, so the caller decides how it commits.
        """
        text_hash: str | None = None
        if item_ids:
            row = self.store.db.execute(
                "SELECT content_hash FROM items WHERE id = ?",
                (item_ids[0],)).fetchone()
            if row:
                text_hash = row["content_hash"]
        # The targets first: a group whose record is missing could keep a removed
        # target's text unnoticed, while a record ahead of its row only costs a
        # re-read.
        if included is not None:
            self._write_include_record(source_id, file_path, included)
        self.store.db.execute(
            "UPDATE folder_file_state SET item_ids = ?, text_hash = ?, "
            "status = 'done', error_message = NULL, attempts = 0, "
            "last_seen = ? WHERE source_id = ? AND file_path = ?",
            (json.dumps(item_ids), text_hash,
             datetime.now().isoformat(), source_id, file_path))

    def _settle_done(self, source_id: str, file_path: str, content_hash: str,
                     mtime: float, item_ids: list[str], now: str,
                     included: set[str] | None) -> bool:
        """The caller's terminal 'done' write, only over this attempt's own marker.

        The commit callback normally wrote the row already. From that moment the
        row is a 'done' row the dedup sweep enumerates, and a collapse can delete
        the group and mark the row 'deduped' before this runs. Writing the
        captured ids over that verdict would name deleted items, so the write
        lands only while the row is still the 'scanning' marker, which no other
        writer settles. Any other status means the row is already settled: by
        the callback, by the sweep, or by a cascade adopting an item into it.

        Runs inside the scan, under the per-source ``self._locks[source_id]``,
        so no other scan of this source can rewrite the marker meanwhile.
        ``BEGIN IMMEDIATE`` holds the writer lock across the read and the write.
        Returns ``True`` when written.
        """
        self.store.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.store.db.execute(
                "SELECT status FROM folder_file_state "
                "WHERE source_id = ? AND file_path = ?",
                (source_id, file_path)).fetchone()
            pending = row is not None and row["status"] == "scanning"
            if pending:
                self._update_state(source_id, file_path, content_hash, mtime,
                                   json.dumps(item_ids), now, "done",
                                   commit=False, included=included)
            self.store.db.execute("COMMIT")
        except BaseException:
            _sqlite_compat.rollback_if_open(self.store.db)
            raise
        return pending

    def _write_state_row(self, source_id: str, file_path: str, content_hash: str, mtime: float, item_ids: str, now: str, status: str = "done", error_message: str | None = None, *, attempts: int = 0, known_text_hash: str | None = None):
        # Record the EXTRACTED-TEXT hash alongside the file-bytes one. Ownership
        # lookups have to relate this row to items, and items are keyed by the text
        # hash -- for a PDF or HTML file that is a different string from the bytes
        # hash this row stores for change detection. Derived from the row's own items
        # (one document's items share its hash) so nothing has to be plumbed through
        # the ingest path, and left alone when the row owns nothing: there is then
        # nothing to derive it from, and guessing is what makes documents collide.
        text_hash = known_text_hash
        try:
            ids = json.loads(item_ids or "[]")
        except (TypeError, ValueError):
            ids = []
        if ids and text_hash is None:
            row = self.store.db.execute(
                "SELECT content_hash FROM items WHERE id = ?", (ids[0],)).fetchone()
            if row:
                text_hash = row["content_hash"]
        elif status == "deduped" and text_hash is None:
            text_hash = self._deduped_text_hash(content_hash)
        # ``attempts`` defaults to 0, so every terminal write ('done', 'deduped',
        # 'failed') clears the retry budget as a side effect of not passing it: the
        # count only ever accumulates across consecutive 'scanning' markers, which is
        # what it is meant to bound.
        self.store.db.execute(
            "INSERT OR REPLACE INTO folder_file_state (source_id, file_path, content_hash, text_hash, mtime, item_ids, last_seen, status, error_message, attempts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (source_id, file_path, content_hash, text_hash, mtime, item_ids, now, status, error_message, attempts))

    def _load_include_records(self, source_id: str) -> dict[str, list[str] | None]:
        """Each includer's recorded targets; ``None`` for a record that does not
        parse, which the caller treats as stale. Synchronous: run off the loop."""
        out: dict[str, list[str] | None] = {}
        for row in self.store.db.execute(
                "SELECT file_path, targets FROM folder_include_targets WHERE source_id = ?",
                (source_id,)).fetchall():
            try:
                targets = json.loads(row["targets"])
            except (TypeError, ValueError):
                targets = None
            ok = isinstance(targets, list) and all(isinstance(t, str) for t in targets)
            out[row["file_path"]] = targets if ok else None
        return out

    def _write_include_record(self, source_id: str, file_path: str,
                              included: set[str]) -> None:
        """Replace *file_path*'s include record with *included*, or drop it when
        empty. No commit: it belongs to the caller's write."""
        if included:
            self.store.db.execute(
                "INSERT OR REPLACE INTO folder_include_targets "
                "(source_id, file_path, targets) VALUES (?, ?, ?)",
                (source_id, file_path, json.dumps(sorted(included))))
        else:
            self.store.db.execute(
                "DELETE FROM folder_include_targets WHERE source_id = ? AND file_path = ?",
                (source_id, file_path))

    def _retire_stale_include_text(self, source_id: str, file_paths: list[str],
                                   removed: Collection[str] = ()) -> None:
        """Take a removed target's text out of each stale includer's index entry.

        A row with items has them archived (a copy another source holds
        survives, as in ``_handle_deleted``) and keeps its status with no items.
        A row with none may still hold a dedup claim on the holder's copy of its
        expanded text, and its bytes did not change, so ``release_stale_claim``
        cannot see that; the claim is released by text hash. Removed paths and
        the batch's other rows are left out of the claimant count, so a hash
        shared only within this batch is released while a row outside it keeps
        the claim; each of these rows is re-read and re-claims through the dedup
        gate if it is still a duplicate. The record stays, so a sweep stopped
        before the re-read still finds the row stale, except on a 'failed' or
        'skipped' row, which Retry or the 'failed' gate reads. One write transaction,
        then the graph reload. Synchronous: run off the event loop.
        """
        not_claimants = {*removed, *file_paths}
        self.store.db.execute("BEGIN IMMEDIATE")
        try:
            rows = []
            claims: dict[str, str] = {}  # text hash -> one row that claimed under it
            for file_path in file_paths:
                row = self.store.db.execute(
                    "SELECT status, item_ids, text_hash, content_hash FROM folder_file_state "
                    "WHERE source_id = ? AND file_path = ?",
                    (source_id, file_path)).fetchone()
                if row is None:
                    continue
                ids = json.loads(row["item_ids"] or "[]")
                rows.append((file_path, ids, row["status"]))
                if not ids:
                    claims.setdefault(row["text_hash"] or row["content_hash"] or "", file_path)
            # One release per text hash, before any row loses it: once it runs,
            # the claim is gone for every row of the batch that shared it. That
            # row stays counted, so the helper keeps the claim only when a second
            # claimant remains.
            for text_hash, file_path in claims.items():
                not_claimants.discard(file_path)
                self.store.detach_source_location_by_hash(
                    source_id, text_hash, exclude_folder_paths=not_claimants)
                not_claimants.add(file_path)
            for file_path, ids, status in rows:
                if ids:
                    self.store.delete_items_batch_in_txn(ids, owner_source_id=source_id)
                # No text hash: the row names no document any more. An empty
                # bytes hash on a 'done'/'deduped'/'pending' row fails both
                # unchanged checks, so it is read again even if the target comes
                # back first. A 'scanning' row is re-read anyway and its bytes hash
                # carries its retry budget, so it keeps it.
                self.store.db.execute(
                    "UPDATE folder_file_state SET item_ids = '[]', text_hash = NULL"
                    + ("" if status in _KEEPS_BYTES_HASH else ", content_hash = ''")
                    + " WHERE source_id = ? AND file_path = ?", (source_id, file_path))
                if status in ("failed", "skipped"):
                    self._write_include_record(source_id, file_path, set())
            self.store.db.execute("COMMIT")
        except Exception:
            _sqlite_compat.rollback_if_open(self.store.db)
            raise
        self.store.reload_graph()

    def _flush_last_seen(self, batch: list[tuple[str, str, str]]):
        """Apply accumulated ``(now, source_id, file_path)`` last_seen touches.

        One executemany instead of one execute per unchanged file. Clears
        *batch* once applied, so flushing the same list again re-applies
        nothing.
        """
        if not batch:
            return
        self.store.db.executemany(
            "UPDATE folder_file_state SET last_seen = ? WHERE source_id = ? AND file_path = ?",
            batch)
        batch.clear()

    def _flush_last_seen_and_commit(self, batch: list[tuple[str, str, str]]) -> None:
        """Apply the accumulated last-seen touches and commit them.

        Exists so the caller can offload BOTH in a single ``asyncio.to_thread``
        hop. ``store.db`` is a thread-local connection, so two separate hops are
        not equivalent to one: the default executor is free to run them on
        different workers, and the commit would then land on a different
        connection than the ``executemany`` it is meant to commit.

        The commit deliberately does not run in a ``finally``. A failed flush has
        nothing to commit, and the exception propagates to the caller exactly as
        it did when both statements ran inline.
        """
        self._flush_last_seen(batch)
        self.store.db.commit()

    def _is_paused(self, source_id: str) -> bool:
        """Check if source has scan_paused flag set."""
        row = self.store.db.execute(
            "SELECT properties FROM sources WHERE id = ?", (source_id,)).fetchone()
        if not row:
            return False
        props = row["properties"]
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except Exception:
                return False
        return bool((props or {}).get("scan_paused"))

    async def _handle_deleted(self, source_id: str, file_path: str, state: dict):
        """Archive items for a deleted file and remove state row."""
        item_ids = json.loads(state.get("item_ids", "[]"))

        def _archive_and_forget() -> None:
            # ONE off-loop hop: delete_items_batch rebuilds the entity graph and
            # cannot run on the loop, and the folder_file_state removal must
            # travel with it -- a cancellation between the two would leave a
            # state row pointing at item_ids that are already gone.
            if item_ids:
                # The file is gone from THIS folder; a copy another source holds survives.
                self.store.delete_items_batch(item_ids, owner_source_id=source_id)
            else:
                # No group to detach -- which is exactly the case for a file that LOST a
                # dedup: its row is 'deduped' with an empty group, while this source is
                # still recorded as a location of the winner's items. That claim is what
                # would later hand this source a document whose file is gone, so it is
                # released by content hash. Nothing is deleted: the items are the winner's.
                # The TEXT hash, not the bytes one: this resolves items, and for a PDF or
                # HTML file the two differ. A row written before ``text_hash`` existed has
                # none; its bytes hash is the plaintext hash it claimed under.
                self.store.detach_source_location_by_hash(
                    source_id, state.get("text_hash") or state.get("content_hash") or "")
            self.store.db.execute(
                "DELETE FROM folder_file_state WHERE source_id = ? AND file_path = ?",
                (source_id, file_path))
            self._write_include_record(source_id, file_path, set())
            self.store.db.commit()

        await run_to_completion(_archive_and_forget)
        logger.info("Deleted file removed: %r (%d items)", file_path, len(item_ids))

    async def _ingest_file(self, file_path: str, source_id: str, namespace: str, props: dict,
                           old_item_ids: list[str],
                           root: str = "",
                           on_duplicate: Callable[[str], None] | None = None,
                           embed_priority: int = PRIORITY_NORMAL,
                           include_paths: frozenset[str] | None = None,
                           included: set[str] | None = None,
                           on_progress: Callable[[str, int, int], None] | None = None,
                           read_stamps: dict[str, str] | None = None,
                           ) -> tuple[list[str] | None, str]:
        """Ingest one file.

        *include_paths* is forwarded to the pipeline as the normcased set an
        AsciiDoc ``include::`` may expand into; every other reader ignores it.
        *included* collects the targets the read inlined, and is recorded with
        the committed group.

        *on_progress* is forwarded to the pipeline, so the caller can charge a
        failed ingest for the chunks it reached. *read_stamps* is a backfill
        re-read's edit baseline, or empty for a refused file's (:func:`refused_rows`).

        Returns ``(item_ids, outcome)`` where *outcome* is ``"done"``, ``"deduped"``
        (the pre-ingest gate found this exact content in the Library), or, with
        ``item_ids`` ``None``, ``"failed"``, a refusal's ``"stopped"`` (written ``failed``,
        and the scan ends) or a backfill re-read's ``"refused"`` (undone by :func:`put_back`).
        """
        # Defense-in-depth: re-resolve symlinks before reading (TOCTOU protection).
        # _walk validated the resolved path, but a symlink can be retargeted between
        # that walk and this read, so BOTH properties are re-checked here: the path
        # must still not be sensitive, and -- when the source is confined -- must still
        # land inside the registered root. Checking only sensitivity would let a
        # retargeted link pull in any non-sensitive file on the host.
        # The resolutions stat the disk, so they run in a worker thread; the
        # pipeline's read still starts only after this re-check has passed.
        confined = bool(props.get("confine_to_root"))
        resolved, root_real = await asyncio.to_thread(
            _resolve_at_ingest, file_path, root, confined)
        if confined:
            if not root_real or not _within(resolved, root_real):
                logger.warning(
                    "TOCTOU: path escaped the source root at ingest time: %r -> %r",
                    file_path, resolved)
                sel().log_tool_invocation(
                    session_key="watcher", agent="folder-watcher",
                    tool_name="knowledge.source.file.ingest_denied",
                    outcome="denied",
                    resources=(f"source_id={source_id} file_path={file_path} "
                               f"reason=outside_root_toctou"),
                )
                now = datetime.now().isoformat()
                await self._persist_state(source_id, file_path, "", 0,
                                          json.dumps(old_item_ids), now, "failed",
                                          "path resolved outside the source root")
                return None, "failed"
        if _is_restricted(resolved, file_path):
            logger.warning("TOCTOU: sensitive path blocked at ingest time: %r -> %r", file_path, resolved)
            sel().log_tool_invocation(
                session_key="watcher", agent="folder-watcher",
                tool_name="knowledge.source.file.ingest_denied",
                outcome="denied",
                resources=f"source_id={source_id} file_path={file_path} reason=sensitive_path_toctou",
            )
            now = datetime.now().isoformat()
            await self._persist_state(source_id, file_path, "", 0, json.dumps(old_item_ids), now, "failed", "sensitive path blocked")
            return None, "failed"

        # The pipeline reports the items it created through `on_committed`, which
        # it invokes INSIDE its own `run_to_completion` finalize hop -- the same
        # uncancellable unit that commits them (see `_finalize` in ingestion.py).
        # Taking the ids from there, instead of reading them back afterwards, is
        # what makes two separate hazards unreachable:
        #
        # * No query. A before/after diff would read the source's ENTIRE item-id
        #   set twice per file. `idx_items_source_id` keeps that an index scan,
        #   but it still materializes one row per item in the SOURCE (~20k rows
        #   on a large folder source, measured at >1s each) on the event loop,
        #   which trips the loop-stall watchdog and crash-loops the gateway.
        # * No skippable await after the commit. An await between the pipeline's
        #   commit and this function's return that a cancellation can skip past
        #   is an orphan window: a shutdown cancelling there leaves committed
        #   items that no `folder_file_state` row names, so the next scan
        #   re-ingests the file and duplicates them while the first group stays
        #   untracked and undeletable. Offloading those reads with a bare
        #   `to_thread` would open that window; not needing them avoids it.
        #   The failure branches below DO await, but only
        #   `_persist_state` (`run_to_completion`-backed, so the write drains
        #   under cancellation) and only where nothing was committed.
        #   `test_knowledge_ingest_scan_off_loop.py` ratchets both properties.
        #
        # `on_committed` fires only on the fully-successful branch, so it detects
        # a partial rollback per call, rather than reading a `sources.sync_status`
        # column a concurrent ingest on the same source can flip.
        committed: list[str] | None = None

        def _record_committed(item_ids: list[str]) -> None:
            # Runs INSIDE the pipeline's finalize hop, on its worker thread --
            # the same uncancellable unit that commits the group. Persisting the
            # row HERE, not just capturing the ids in memory, is what closes the
            # remaining orphan window: the pipeline awaits again after the
            # finalize hop (`generate_source_summary`), so a shutdown cancelling
            # there would otherwise leave a committed group that only this
            # closure remembers -- the caller's own state write never runs, the
            # 'scanning' marker survives, and the next sweep re-ingests the file
            # alongside the untracked first group.
            #
            # A targeted UPDATE, not `_write_state_row`: the 'scanning' marker
            # the caller wrote before invoking us already carries the file's
            # content hash and mtime, which this frame does not have. Every call
            # site writes that marker first, so the row is always there to hit.
            # `status='done'` also clears the retry budget, matching every other
            # terminal write. Once this write lands the caller writes nothing
            # over it (see `_settle_done`): the row is then visible to the dedup
            # sweep, and its verdict must stand. `store.db` is per-thread and,
            # on this worker, autocommit -- no separate commit hop.
            nonlocal committed
            committed = list(item_ids)
            record = None if committed and set(committed) <= set(old_item_ids) else included
            # Fail-safe, never fail-closed: the write below is a durability
            # UPGRADE over the in-memory capture, not a precondition. Before it
            # existed this callback could not raise; letting a raise escape now
            # would poison the finalize hop AFTER the group has committed and
            # the superseded items are deleted -- the pipeline would report the
            # whole ingest failed, the caller would write a terminal 'failed'
            # row, and the next sweep would re-ingest alongside the committed
            # group: exactly the duplication this write exists to prevent. On
            # a swallowed error the memory path still stands and the caller's
            # own 'done' write persists the group on the uncancelled path; the
            # exposure shrinks back to the cancellation window, never past the
            # pre-write behavior. Writer-lock contention past busy_timeout
            # (e.g. a large concurrent import_bundle) is the realistic raiser,
            # so a failed first write is retried once under ``BEGIN
            # IMMEDIATE``, which waits for the writer lock instead of failing
            # on it.
            try:
                self._mark_committed(source_id, file_path, committed, record)
                self.store.db.commit()
                return
            except Exception:
                logger.warning(
                    "could not persist committed group for %r inside the "
                    "commit callback; retrying under the writer lock",
                    file_path, exc_info=True)
            try:
                self.store.db.execute("BEGIN IMMEDIATE")
                try:
                    self._mark_committed(source_id, file_path, committed, record)
                    self.store.db.execute("COMMIT")
                except BaseException:
                    _sqlite_compat.rollback_if_open(self.store.db)
                    raise
            except Exception:
                logger.warning(
                    "could not persist committed group for %r inside the "
                    "commit callback; deferring to the caller's state write",
                    file_path, exc_info=True)

        # The pre-ingest gate reports a refusal the same way the commit path reports
        # its ids: through a callback invoked INSIDE the gate's own transaction, on
        # its worker thread. Latching it here avoids a `get_job_status` read-back
        # after the pipeline returns -- a synchronous sqlite
        # round-trip on the event loop for every ingested file, which is exactly
        # the class of call the store's on-loop guard flags. The callback is the
        # only place `DUPLICATE_JOB_STATUS` is ever written, so the latch is the
        # status; nothing has to be read back, and no await is added after the
        # commit (the ratchet in `test_knowledge_ingest_scan_off_loop.py`).
        refused = False

        def _record_refused(text_hash: str) -> None:
            nonlocal refused
            refused = True
            if on_duplicate is not None:
                on_duplicate(text_hash)

        try:
            # Hand the pipeline the path that was just validated, not the one that
            # was validated a moment earlier -- re-deriving it there would reopen the
            # window this check closed. The display name still comes from the logical
            # path, so a symlinked document keeps the name the user sees in the folder.
            await self.pipeline.ingest_file(
                resolved, source_id=source_id, namespace=namespace,
                original_name=Path(file_path).name,
                **({"expected_real": resolved} if confined else {}),
                old_item_ids=old_item_ids,
                on_committed=_record_committed,
                on_duplicate=_record_refused,
                embed_priority=embed_priority,
                count_toward_import_budget=False,
                on_progress=on_progress,
                include_paths=include_paths, included=included,
                keep_edited_group=True, read_stamps=read_stamps)

            if refused:
                return [], "deduped"

            # Detect partial failure (pipeline rolls back but doesn't raise): the
            # finalize hop reports a committed group only on the branch that
            # commits one, so an unset `committed` IS the rollback signal.
            if committed is None:
                now = datetime.now().isoformat()
                await self._persist_state(source_id, file_path, "", 0, json.dumps(old_item_ids), now, "failed", "partial ingestion failure")
                return None, "failed"

            return committed, "done"
        except Exception as e:
            from .llm_pool import LLMPoolClosed

            if isinstance(e, LLMPoolClosed):
                # Gateway exit, not a defect in the file: the 'scanning' marker
                # stays, and the next start retries it.
                raise
            if (refusal := refused_read(e, read_stamps, file_path)) == "refused":
                return None, refusal
            # An oversized file and a refusal are logged already. The row reads 'failed', not 'skipped', so the Knowledge page shows why.
            if refusal is None and not isinstance(e, FileTooLargeError):
                # The frames, not exc_info: a stock traceback ends with the error's
                # own text, and a read error quotes the file's name. Each frame is
                # named from memory; a stock one reads its source line from disk.
                # shortcut: a chained cause's frames are not listed; use
                # logger.exception once the log formatter escapes line breaks.
                frames = "\n".join(
                    f'  File "{frame.f_code.co_filename}", line {lineno}, in {frame.f_code.co_name}'
                    for frame, lineno in traceback.walk_tb(e.__traceback__))
                logger.error(
                    "Failed to ingest %r: %s: %r\nTraceback (most recent call last):\n%s",
                    file_path, type(e).__name__, str(e), frames)
            now = datetime.now().isoformat()
            await self._persist_state(source_id, file_path, "", 0, json.dumps(old_item_ids), now, "failed", str(e)[:500])
            return None, refusal or "failed"

    @staticmethod
    def _hash_file(path: str) -> str | None:
        try:
            resolved = str(Path(path).resolve())
            if is_sensitive_path(resolved):
                return None
            h = hashlib.sha256()
            with open_shared(resolved) as f:
                for chunk in iter(lambda: f.read(8192), b""):
                    h.update(chunk)
            return h.hexdigest()
        except (OSError, PermissionError):
            return None
