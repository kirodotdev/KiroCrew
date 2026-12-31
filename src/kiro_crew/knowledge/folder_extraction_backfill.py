"""Select folder files whose chunks all lack extraction for a one-time re-read.

The source records a cutoff time. Each sweep selects only never-edited active
chunks created before it, so re-read files leave the selection even when their
extraction is empty again. The source is stamped once nothing remains to select.

A selection carries each chunk's ``updated_at`` as it was read. The pipeline
compares against it before deleting the old group, so an edit or archive saved
after the selection keeps the user's chunk.

Each sweep also reads again the files whose ``failed`` row holds a harness
refusal's text (:func:`refused_rows`).
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime

from .extractor import _is_harness_refusal
from .ingestion import run_to_completion

logger = logging.getLogger(__name__)

#: Set on a folder source's properties once no eligible files remain.
EXTRACTION_BACKFILL_KEY = "extraction_backfill"
EXTRACTION_BACKFILL_SINCE_KEY = "extraction_backfill_since"
_EXTRACTION_BACKFILL_VERSION = 1

# SQLite's default host-parameter limit is 999 on older builds.
_ID_BATCH = 500


def needs_extraction_backfill(props: dict) -> bool:
    """Whether this source's files have not been checked yet."""
    return not props.get(EXTRACTION_BACKFILL_KEY)


async def backfill_for_scan(
    store, source_id: str, props: dict, pipeline, existing: dict, walked: list, capped: list
) -> tuple[dict[str, dict[str, str]], set[str], set[str]]:
    """The selected files this sweep can read, with their stamps, those it must force, and the refused.

    Runs only with an extraction pool, off the loop, from the file rows the sweep
    already loaded, so the stamps name the ids the sweep replaces. Item state is
    read now, each sweep: an archive or an edit is never queued on disk.

    ``walked`` is the sweep's ``(path, mtime)`` list and ``capped`` the part of it
    under the file cap. A selected file in ``capped`` whose mtime moved past its
    row's is a changed file: the sweep reads it in its own place, with its stamps.
    Every other selected file is forced and read last.

    The refused are :func:`refused_rows` of ``capped``, with or without a pool.
    """
    refused = refused_rows(existing, capped)
    if not needs_extraction_backfill(props) or not getattr(
        getattr(pipeline, "extractor", None), "_pool", None
    ):
        return {}, set(), refused
    paths = {fp for fp, _ in walked}
    selected = await asyncio.to_thread(select_backfill, store, source_id, existing, paths) or {}
    changed = {
        fp for fp, mtime in capped if fp in selected and mtime > existing[fp].get("mtime", 0)
    }
    return selected, set(selected) - changed, refused


def backfill_last(discovered: list, repairs: set, refused: set, existing: dict) -> list:
    """Move the files read only for repair behind every other file of the sweep, keeping each order.

    The backfill's are forced like the stale rows, but read last: a sweep's chunk
    budget is spent on new and changed files before it repairs old ones, so a large
    backfill never delays what the user just wrote. The refused files whose mtime
    is still their row's (*existing*) come before the backfill's, so a sweep reads
    them before it repairs old files; an edited one keeps its newest-first place,
    as any changed file. A refused read of one ends the scan's reads, and after a
    refused backfill re-read they are read only if they changed on disk
    (:func:`put_back`).
    """
    waiting = {
        fp for fp, mtime in discovered if fp in refused and mtime == existing[fp].get("mtime", 0)
    }
    if not repairs and not waiting:
        return discovered
    rest = [f for f in discovered if f[0] not in repairs and f[0] not in waiting]
    return (
        rest
        + [f for f in discovered if f[0] in waiting]
        + [f for f in discovered if f[0] in repairs]
    )


#: How each harness refusal's text opens, as a folder file's ``failed`` row stores it.
#: Rows that older builds wrote open the same way.
_REFUSAL_OPENINGS = (
    "knowledge_harness_unavailable:",
    "knowledge_spec_unconfirmed:",
    # KnowledgeKasUnstartable: an LTS pool on KAS that boot recorded cannot start.
    "crewmate_harness_unavailable: this session runs on KAS",
    "Knowledge Library extraction needs Kiro CLI signed in",
    "Knowledge Library extraction runs on Kiro Agent, and Kiro is not signed in",
    "Couldn't add the document because Kiro couldn't confirm your sign-in",
    # The same refusal, as rows from 0.18 and earlier hold it.
    "Knowledge Library extraction couldn't renew your Kiro sign-in",
    "Couldn't add the document because your organization's security rules",
    "Couldn't add the document because your organization's security settings",
    "Knowledge Library extraction did not start because this computer is low on memory",
)


def refused_rows(existing: dict, discovered: list) -> set[str]:
    """The files in *discovered* whose ``failed`` row holds a harness refusal's text.

    The refusal said nothing about the file, so the scan reads each one again with
    no Retry: an unchanged one after its new and changed files, an edited one in
    its newest-first place (:func:`backfill_last`). While
    the refusal lasts, that read is refused too and the scan stops there, as at
    any first refusal, so each folder still gets at most one refused read per sweep.
    That read passes empty stamps (:func:`refused_read`): it adds no ingestion job
    and leaves the source's status, as a backfill re-read does.
    """
    return {
        fp
        for fp, _ in discovered
        if (row := existing.get(fp))
        and row.get("status") == "failed"
        and (row.get("error_message") or "").startswith(_REFUSAL_OPENINGS)
    }


def refused_read(exc: BaseException, read_stamps: dict | None, file_path: str) -> str | None:
    """``"refused"`` for a selected file's re-read the pool refused, ``"stopped"`` for any other.

    A selected file's *read_stamps* name its items; a refused file's re-read
    passes empty ones, so the pipeline drops its job row and leaves the source's
    status as a repair, and its refusal still ends the scan.
    :func:`put_back` undoes a refused re-read. Any other refused read keeps the
    ``failed`` row the scan writes with the refusal's text, so the Knowledge page
    shows the step that fixes the harness, and the scan reads no other file this
    sweep: the refusal says nothing about the file, and no file can be extracted
    until the harness is fixed. A later sweep reads the file again
    (:func:`refused_rows`). It is logged here once, with no traceback.
    """
    if not _is_harness_refusal(exc):
        return None
    if read_stamps:
        return "refused"
    logger.warning(
        "Knowledge extraction refused for %s; the scan reads no other file this sweep: %s",
        file_path,
        exc,
    )
    return "stopped"


async def put_back(
    watcher,
    source_id: str,
    file_path: str,
    state: dict,
    now: str,
    stats: dict,
    reread: set[str],
    selected: dict,
    refused: set[str],
) -> None:
    """Undo a refused re-read: the file's row goes back as it was, and the backfill waits.

    The refusal says nothing about the file: no chunk can be extracted until the
    harness is fixed. The row keeps its stored hash, mtime and item group as
    ``done``, so later edits to the file are still indexed, and the other selected
    files and the refused ones (:func:`refused_rows`) are read this sweep only if
    they changed on disk. The source stays unstamped, so the first sweep whose
    pool extracts repairs them all.
    """
    await watcher._persist_state(
        source_id, file_path, state["content_hash"], state["mtime"], state["item_ids"], now, "done"
    )
    stats["changed"] -= 1
    reread.difference_update(selected)
    selected.clear()
    refused.clear()


async def write_if_failed(
    watcher,
    source_id: str,
    file_path: str,
    content_hash: str,
    mtime: float,
    now: str,
    status: str,
    error_message: str | None = None,
    attempts: int = 0,
) -> bool:
    """Write the scan's row over a ``failed`` one only while it still reads ``failed``.

    The sweep decides from rows it loaded before its reads, and a Skip or Retry
    may land since; their status then stands. The item group and text hash stay.
    """

    def _write() -> bool:
        cursor = watcher.store.db.execute(
            "UPDATE folder_file_state SET content_hash = ?, mtime = ?, last_seen = ?, "
            "status = ?, error_message = ?, attempts = ? "
            "WHERE source_id = ? AND file_path = ? AND status = 'failed'",
            (content_hash, mtime, now, status, error_message, attempts, source_id, file_path),
        )
        return cursor.rowcount == 1

    return await run_to_completion(_write)


def _unextracted_ids(db, ids: list[str], since: str) -> dict[str, str]:
    """Stamps of never-edited active items before the cutoff with no extraction."""
    eligible: dict[str, str] = {}
    for start in range(0, len(ids), _ID_BATCH):
        batch = ids[start : start + _ID_BATCH]
        marks = ",".join("?" * len(batch))
        for row in db.execute(
            f"SELECT i.id, i.updated_at FROM items i "  # noqa: S608
            f"WHERE i.status = 'active' AND COALESCE(i.summary, '') = '' "
            f"AND NOT EXISTS (SELECT 1 FROM mentions m WHERE m.item_id = i.id) "
            f"AND i.created_at = i.updated_at AND i.created_at < ? "
            f"AND i.id IN ({marks})",
            [since, *batch],
        ).fetchall():
            eligible[row["id"]] = row["updated_at"]
    return eligible


def select_backfill(
    store, source_id: str, existing: dict, walked: set[str]
) -> dict[str, dict[str, str]] | None:
    """Select eligible done files in the walk and their stamps, recording cutoff and completion.

    ``existing`` holds the sweep's groups, so the stamps name the ids it replaces.
    Only files in ``walked`` are considered, so the source is stamped once no
    file this sweep can read is eligible; a kept row the walk excludes (an
    ignore pattern, an unlisted directory) never holds it open.
    ``None`` means the source row is gone or already stamped. Properties are read
    from the row itself, not from the caller's potentially stale copy.

    shortcut: chunks that genuinely name nothing are also re-read once; another
    outage during the re-read is not retried. Per-chunk failure recording and
    retries are needed to distinguish those cases.

    shortcut: a no-extraction file outside the walk when the stamp lands is not
    re-read by the backfill if it returns to the walk later; it is read again
    only on its next change. Record such files with the stamp if users report
    them.
    """
    db = store.db
    src = db.execute("SELECT properties FROM sources WHERE id = ?", (source_id,)).fetchone()
    if src is None:
        return None
    try:
        props = json.loads(src["properties"] or "{}")
    except (ValueError, TypeError, RecursionError):
        props = {}
    if not isinstance(props, dict):
        props = {}
    if not needs_extraction_backfill(props):
        return None
    since = props.get(EXTRACTION_BACKFILL_SINCE_KEY)
    if not since:
        since = datetime.now().isoformat()
        store.merge_source_properties(source_id, set_keys={EXTRACTION_BACKFILL_SINCE_KEY: since})
    groups: dict[str, list[str]] = {}
    for file_path, row in existing.items():
        if file_path not in walked:
            continue
        if row.get("status") != "done" or not row.get("content_hash"):
            continue
        try:
            ids = json.loads(row["item_ids"] or "[]")
        except (ValueError, TypeError, RecursionError):
            continue
        if isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids):
            groups[file_path] = ids
    eligible = _unextracted_ids(db, sorted({i for ids in groups.values() for i in ids}), since)
    selected = {
        fp: {i: eligible[i] for i in ids}
        for fp, ids in groups.items()
        if all(i in eligible for i in ids)
    }
    if not selected:
        store.merge_source_properties(
            source_id,
            set_keys={EXTRACTION_BACKFILL_KEY: _EXTRACTION_BACKFILL_VERSION},
            remove_keys=(EXTRACTION_BACKFILL_SINCE_KEY,),
        )
    return selected
