"""``GET /api/project/session-files``: the files one chat session edited.

The side panel's Files tab leads with this list. It is derived on the server
from the session's own transcript -- the ``file_changes`` rows the turn runner
attaches to assistant messages -- plus the change snapshots of the turn still
running, so it survives a page reload and reads the same from any browser.

Nothing here admits a path to another route. The list names files; opening
one goes through the file-read route and its own gate, and the tree keeps its
project-only boundary.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils_slots import effective_session_key, slot_history_key
from kiro_crew.dashboard.slot_ownership import deny_app_slot_session_access, slot_not_found
from kiro_crew.security import is_sensitive_path
from kiro_crew.session_environment import session_runs_remotely

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

#: Files one response lists, newest first. The tab shows a short list; a
#: session that edited more says so through ``truncated``; an edit the list
#: cannot name for another reason, through ``withheld``.
MAX_SESSION_FILES = 200

#: Longest path kept, in characters. A longer one is dropped, never shortened:
#: a cut path names a different file.
_MAX_PATH_CHARS = 4096

#: Longest row timestamp served. An ISO-8601 stamp with microseconds and an
#: offset is 32 characters.
_MAX_TS_CHARS = 40


def _served_ts(ts: object) -> str:
    """*ts* when it is an ISO-8601 timestamp, else ``""``. Pure.

    A transcript line is writable by the agent's own shell, so a row's ``ts``
    can hold any text; only a stamp leaves this route, never a string the
    redactor would have to judge.
    """
    if not isinstance(ts, str) or not ts or len(ts) > _MAX_TS_CHARS:
        return ""
    try:
        datetime.fromisoformat(ts[:-1] + "+00:00" if ts.endswith("Z") else ts)
    except ValueError:
        return ""
    return ts


def _sel() -> Any:
    import kiro_crew.dashboard.handlers as _pkg

    return _pkg.sel()


def _change_paths(rows: Iterable[Mapping[str, Any]]) -> Iterable[tuple[str, str]]:
    """``(path, ts)`` for every change an assistant row names, in row order. Pure.

    Only assistant rows count: the runner attaches file changes to those alone,
    so metadata on another role is not the agent's work. A write whose outcome
    could not be proven (``omitted_reason: unverified_write``) is skipped, as
    the Git tab's transcript seed skips it.
    """
    for row in rows:
        if not isinstance(row, Mapping) or row.get("role") != "assistant":
            continue
        meta = row.get("meta")
        changes = meta.get("file_changes") if isinstance(meta, Mapping) else None
        if not isinstance(changes, list):
            continue
        ts = row.get("ts")
        for change in changes:
            if not isinstance(change, Mapping):
                continue
            if change.get("omitted_reason") == "unverified_write":
                continue
            path = change.get("path")
            if isinstance(path, str) and path:
                yield path, ts if isinstance(ts, str) else ""


def rows_omit_files(rows: Iterable[Mapping[str, Any]]) -> bool:
    """Whether an assistant row records changed files its turn left out. Pure.

    The turn runner caps one turn's ``file_changes`` and counts the rest in
    ``meta.file_changes_omitted_files``; those files are edits this list cannot
    name, so the response says it is incomplete.
    """
    for row in rows:
        if not isinstance(row, Mapping) or row.get("role") != "assistant":
            continue
        meta = row.get("meta")
        omitted = meta.get("file_changes_omitted_files") if isinstance(meta, Mapping) else None
        if isinstance(omitted, int) and not isinstance(omitted, bool) and omitted > 0:
            return True
    return False


def newest_first(
    persisted: Iterable[tuple[str, str]], pending: Iterable[str], now: str
) -> list[tuple[str, str]]:
    """Distinct paths, the most recently changed first. Pure.

    *persisted* is in transcript order (oldest first); *pending* are the paths
    of the running turn, which are newer than anything persisted and stamped
    *now*. A path changed twice is listed once, at its latest change.
    """
    latest: dict[str, str] = {}
    for path, ts in persisted:
        latest.pop(path, None)
        latest[path] = ts
    for path in pending:
        latest.pop(path, None)
        latest[path] = now
    return list(reversed(latest.items()))


def _resolve(path: str, project: str) -> str | None:
    """The absolute form of a recorded *path*, or None when it has none."""
    if len(path) > _MAX_PATH_CHARS or "\0" in path:
        return None
    expanded = os.path.expanduser(path)
    if os.path.isabs(expanded):
        return os.path.normpath(expanded)
    if not project:
        return None
    return os.path.normpath(os.path.join(os.path.expanduser(project), expanded))


def _describe(entries: list[tuple[str, str]], project: str) -> tuple[list[dict], bool, bool]:
    """``(rows, capped, withheld)`` for *entries*. Worker thread only: it stats paths.

    *capped*: more files than :data:`MAX_SESSION_FILES`, the oldest left out.
    *withheld*: a path left out for what it is -- a sensitive path, one the
    credential redactor would mask (the masked string opens nothing, so its
    row could only fail), or one with no absolute form. The two are reported
    apart because the tab explains them differently.
    """
    # Through the handlers facade, which binds the redactor's own helpers.
    from kiro_crew.dashboard.handlers.files import _redact_project_path

    rows: list[dict] = []
    capped = withheld = False
    seen: set[str] = set()
    for raw, ts in entries:
        # The turn runner redacts a credential-shaped path before it is
        # recorded; the placeholder opens nothing, so it is withheld, not
        # shown as a file that is gone.
        if "[REDACTED" in raw:
            withheld = True
            continue
        path = _resolve(raw, project)
        if path is None or path in seen:
            withheld = withheld or path is None
            continue
        seen.add(path)
        if is_sensitive_path(path) or _redact_project_path(path) != path:
            withheld = True
            continue
        if len(rows) >= MAX_SESSION_FILES:
            capped = True
            break
        rows.append({"path": path, "ts": _served_ts(ts), "exists": os.path.lexists(path)})
    return rows, capped, withheld


def _read_rows(clog: Any, key: str, *, whole: bool = False) -> list[Mapping[str, Any]]:
    """Every file-change row of the tab's transcript chain, oldest first.

    Per chain member, in chain order: the rows size-rotation archived out of
    that member's file, then its live rows. Rotation keeps only the newest
    rows in the live file, and an edit in the archived head is still this
    chat's. Only ``rotate`` segments are read (``read_rotated_messages``),
    never content a rewind or compaction discarded. Each member's live rows
    are read before its archive: a rotation landing between the two reads can
    then only list a row twice, which ``newest_first`` folds, never drop it.

    A read that fails raises: an unreadable transcript is not an empty one,
    and the route answers it as an error the tab can retry.

    The list reads the cached path-only projection; *whole* reads the full live
    rows instead, which carry each change's ``before``/``after`` texts.
    """
    chained = getattr(clog, "chained_keys", None)
    keys = (chained(key) if callable(chained) else None) or [key]
    rotated = getattr(clog, "read_rotated_messages", None)
    rows: list[Mapping[str, Any]] = []
    for each in keys:
        live = clog.read_messages(each) if whole else clog.read_file_change_messages(each)
        if callable(rotated):
            rows.extend(rotated(each))
        rows.extend(live)
    return rows


def latest_change(
    rows: Iterable[Mapping[str, Any]],
    target: str,
    project: str,
    *,
    same: Callable[[str], bool] | None = None,
    change_id: str | None = None,
    now: Callable[[], str | None] | None = None,
) -> Mapping[str, Any] | None:
    """The newest recorded change to the file *target* names, or None. Pure but for *now*.

    *target* is an absolute, normalized path; a row's recorded path is resolved
    against *project* the way the list resolves it, so the two name one file.
    A write that could not be proven is skipped, as the list skips it. *same*,
    when given, decides whether a resolved recorded path names that file, for a
    caller that knows more spellings of it than the one in *target*.

    *change_id*, when given, names one recorded change the way the client's
    ``recordedChangeId`` spells it: ``ts|before_blob|after_blob``.
    Stored sides name the change when it has any (the client read them from the
    edit lookup, so its ``ts`` may come from a list one poll older); only a change
    with no stored side is named by its row time. A view opened on one edit never
    reads another edit of the same file. None when that change is not on record.

    *now*, when given, says which file *target* leads to at this moment
    (:func:`file_key_now`). It is asked only when an older spelling would leave a
    change out: a link in that spelling can have been switched since.
    """
    want_ts, want_blobs = _parse_change_id(change_id)
    if want_blobs not in (None, ("", "")):
        want_ts = None  # the sides pin the edit; a stale row time must not unpin it
    matches: list[Mapping[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping) or row.get("role") != "assistant":
            continue
        meta = row.get("meta")
        changes = meta.get("file_changes") if isinstance(meta, Mapping) else None
        if not isinstance(changes, list):
            continue
        if want_ts is not None and _served_ts(row.get("ts")) != want_ts:
            continue
        for change in changes:
            if not isinstance(change, Mapping):
                continue
            if change.get("omitted_reason") == "unverified_write":
                continue
            path = change.get("path")
            if not isinstance(path, str) or not path:
                continue
            resolved = _resolve(path, project)
            if resolved is None or not (same(resolved) if same else resolved == target):
                continue
            if (
                want_blobs is not None
                and (
                    str(change.get("before_blob") or ""),
                    str(change.get("after_blob") or ""),
                )
                != want_blobs
            ):
                continue
            matches.append(change)
    # A ".." spelling folds to this path by its text alone. When a plainly spelled
    # match names another file under the same signing key, that one is this path.
    plain = [k for c in matches if not climbs(c["path"]) and (k := file_key_of(c))]

    def another_file(change: Mapping[str, Any]) -> bool:
        key = file_key_of(change)
        if key is None or not climbs(change["path"]):
            return False
        same_signer = {other for other in plain if other[:8] == key[:8]}
        return bool(same_signer) and key not in same_signer

    ours = [change for change in matches if not another_file(change)]
    if len(ours) != len(matches):
        # An id that names no stored side pins only the row time. Where two files share
        # it, which one was asked for is not known.
        if want_blobs == ("", ""):
            return None
        today = now() if now is not None else None
        ours = [c for c in matches if not another_file(c) or file_key_of(c) == today]
    return ours[-1] if ours else None


def _parse_change_id(
    change_id: str | None,
) -> tuple[str | None, tuple[str, str] | None]:
    """``(ts, blobs)`` a client change id names; ``(None, None)`` for no id. Pure.

    Only the three-part form (``recordedChangeId``: row time, then the stored sides,
    ``("", "")`` for a change that names none) pins an edit. A bare ``ts``
    (``SessionChangesBody``) is the Edited list's own stamp, which for a path the
    running turn is still editing is the time of the list request and matches no
    recorded row, so it pins nothing and the newest edit is read.
    """
    if change_id is None:
        return None, None
    parts = change_id.split("|")
    if len(parts) == 3:
        return parts[0], (parts[1], parts[2])
    return None, None


class ExistingEmptyText(str):
    """The empty text of a file the turn read at its end and found empty.

    A record spells a deleted file, an unreadable one and an emptied one all as an
    empty ``after``. ``after_read`` (set by the turn runner) tells the last from the
    others, and this marker carries that to the diff engine, which would otherwise
    take every empty side for a file that is not there (``file_diff.sides.stage_text``).
    """

    existing_empty = True
    __slots__ = ()


EXISTING_EMPTY = ExistingEmptyText("")

#: A ``file_key``: which signing key made it, then the keyed name of the file.
_FILE_KEY_SHAPE = re.compile(r"[0-9a-f]{8}\.[0-9a-f]{64}")


def file_key_of(change: Mapping[str, Any]) -> str | None:
    """The identity *change* carries for its file, or None. Pure.

    Only its own shape counts: anything else is none. A value a redactor replaced
    would be alike for two files and make them one. The first eight digits name
    the signing key, so two values compare only when those agree.
    """
    key = change.get("file_key")
    return key if isinstance(key, str) and _FILE_KEY_SHAPE.fullmatch(key) else None


def file_key_now(path: str) -> str | None:
    """The identity of the file *path* leads to at this moment, made as capture makes it.

    None when it leads to none that can be told: the file is gone, may not be looked
    at or is a sensitive one, or its links run in a circle. Worker threads only.
    """
    # The runner's names, which capture itself runs on.
    from kiro_crew.dashboard.chat_runner import _file_key, _share_as_drive, validate_file_path

    canonical = validate_file_path(_share_as_drive(path))
    if canonical is None or not os.path.exists(_share_as_drive(canonical)):
        return None
    return _file_key(canonical)


def climbs(path: str) -> bool:
    """Whether *path* has a ``..`` part, which its text alone cannot fold. Pure.

    A link before the ``..`` makes it lead elsewhere than the folded text says.
    """
    return ".." in Path(path).parts


def change_pair(change: Mapping[str, Any]) -> tuple[str, str] | None:
    """``(before, after)`` when *change* holds its whole texts, else None. Pure.

    A snapshot the turn cut (``truncated``) or left without content
    (``content_omitted``: an older turn, the turn budget) would diff wrong
    lines, so it is no pair at all. Nor is one whose before is not known to be
    the whole file: ``before_fragment`` is True for the replaced span alone,
    which against the whole after reads as nearly every line added, and absent
    on an entry written before the turn runner recorded it, which is either.
    """
    if change.get("truncated") or change.get("content_omitted"):
        return None
    if change.get("before_fragment") is not False:
        return None
    before, after = change.get("before"), change.get("after")
    if not isinstance(before, str) or not isinstance(after, str) or not (before or after):
        return None
    return before, after


def pair_is_excerpt(change: Mapping[str, Any]) -> bool:
    """True when *change*'s inline pair is windows around the edit, not whole sides. Pure.

    The turn runner cuts a large edit's sides to the lines around each change
    (``_excerpt_pair``) and marks the entry ``excerpt: True``. A record written
    before that marker existed carries the same windows with no marker, so it
    is read as an excerpt when both inline sides hold a whole line that is the
    excerpt placeholder (``... (N lines not shown)``). A whole file that holds
    such a line on both sides is read as an excerpt too; that only costs it the
    paged view, and the recorded pair is still shown.
    """
    from kiro_crew.dashboard.file_change_gap import has_excerpt_gap_line

    if change.get("excerpt") is True:
        return True
    before, after = change.get("before"), change.get("after")
    if not isinstance(before, str) or not isinstance(after, str):
        return False
    return has_excerpt_gap_line(before) and has_excerpt_gap_line(after)


def change_blobs(change: Mapping[str, Any]) -> tuple[str, str] | None:
    """``(before_blob, after_blob)`` when *change* names both stored whole sides, else None. Pure.

    The turn runner records the pair when it cut a side of the change and
    stored both sides whole (``chat_turn/file_change_blobs.py``); it records
    both or neither. A failed write's entry never carries them.
    """
    from kiro_crew.dashboard.file_diff.blob_store import is_blob_id

    if change.get("omitted_reason") == "unverified_write":
        return None
    before, after = change.get("before_blob"), change.get("after_blob")
    if not is_blob_id(before) or not is_blob_id(after):
        return None
    return before, after  # type: ignore[return-value]


#: Seconds a request waits for a side the turn runner is still storing.
_BLOB_WAIT_SECS = 10.0


def _open_blob_pair(
    blobs: tuple[str, str], *, wait: float = _BLOB_WAIT_SECS
) -> tuple[tuple[Path, Path] | None, bool]:
    """``(sides, storing)``: both stored sides of *blobs*, and whether one is still being stored.

    Worker thread only. *sides* is None when either is not there after *wait*
    seconds in all; *storing* then tells a side the turn runner's capture has
    not written yet (it will be there) from one that has expired.
    """
    from kiro_crew.dashboard.file_diff.blob_store import is_pending, open_blob

    def opened(left: float) -> tuple[Path, Path] | None:
        end = time.monotonic() + left
        before = open_blob(blobs[0], wait=left)
        after = open_blob(blobs[1], wait=max(0.0, end - time.monotonic()))
        return None if before is None or after is None else (before, after)

    was_storing = is_pending(blobs[0]) or is_pending(blobs[1])
    sides = opened(max(0.0, wait))
    if sides is not None:
        return sides, False
    if is_pending(blobs[0]) or is_pending(blobs[1]):
        return None, True
    # The capture finished between the wait and the check above: read once more.
    return (opened(0.0) if was_storing else None), False


def change_is_storing(change: Mapping[str, Any]) -> bool:
    """Whether a stored side *change* names is still being written. Worker thread only."""
    from kiro_crew.dashboard.file_diff.blob_store import is_pending

    blobs = change_blobs(change)
    return blobs is not None and (is_pending(blobs[0]) or is_pending(blobs[1]))


def change_is_expired(change: Mapping[str, Any]) -> bool:
    """Whether a stored side *change* names is gone and not being written. Worker thread only."""
    blobs = change_blobs(change)
    if blobs is None:
        return False
    sides, storing = _open_blob_pair(blobs, wait=0.0)
    return sides is None and not storing


def snapshot_sides(
    slot_key: str,
    path: str,
    *,
    state: DashboardState,
    change: Mapping[str, Any] | None = None,
) -> tuple[Path | str | None, Path | str | None, str]:
    """``(before, after, reason)``: the two sides of this chat's newest change to *path*.

    For the diff engine's ``base=snapshot``. Worker thread only: it reads the
    transcript and the snapshot store. *path* is absolute. The two sides are
    the turn runner's capture-time redacted texts: the stored whole sides as
    files when the change names them, else the record's own whole pair as two
    strings. Stored sides win, and an inline pair that is excerpt windows
    around a large edit (``pair_is_excerpt``) is never served as the file. An
    inline pair is never routed through the store, so a zero store budget
    still serves an ordinary small edit. The caller applies
    its audience's redaction as it serves them. ``reason`` is ``"ok"`` with
    both files, else, with both None: ``"not_edited"`` (no such slot, a path
    the Files list withholds, a remote session, or no recorded change),
    ``"still_changing"`` (the running turn has the file), ``"no_snapshot"``
    (the change holds no stored sides and no whole pair: none at all, or only
    excerpt windows),
    ``"snapshot_storing"`` (the turn runner's capture has not finished writing
    a stored side) or ``"snapshot_expired"`` (its stored sides are gone).
    The caller has already admitted the request (owner-only route). A *change*
    the caller already read is served as it is once the slot and path checks
    pass, instead of the newest change, so its sides are the ones it named.
    """
    from kiro_crew.dashboard.handlers.files import _redact_project_path

    slot = state.get_slot(slot_key) if slot_key else None
    target = os.path.normpath(path) if path and os.path.isabs(path) else None
    if slot is None or target is None or "[REDACTED" in path:
        return None, None, "not_edited"
    if is_sensitive_path(target) or _redact_project_path(target) != target:
        return None, None, "not_edited"
    if session_runs_remotely(effective_session_key(slot)):
        return None, None, "not_edited"
    project = slot.project or ""
    held = getattr(slot, "_file_changes", None)
    # Copied in one step (a list copy holds the GIL throughout): the running
    # turn appends to the original on the event loop.
    pending = _held_paths(list(held) if isinstance(held, list) else None)
    # A change the caller already read is a finished record: the turn that is editing the
    # file now cannot change its stored sides, so only a lookup of the newest change waits.
    if change is None and any(_resolve(p, project) == target for p in pending):
        return None, None, "still_changing"
    clog = getattr(state, "conversation_log", None)
    if change is None:
        rows = _read_rows(clog, slot_history_key(slot), whole=True) if clog is not None else []
        change = latest_change(rows, target, project, now=lambda: file_key_now(target))
    if change is None:
        return None, None, "not_edited"
    # The stored whole sides first. A large edit's inline pair can be windows
    # around the change (``_excerpt_pair``): diffing those as the file shows the
    # placeholder lines as content and puts each hunk at the window's line
    # numbers, so such a pair is no snapshot.
    blobs = change_blobs(change)
    if blobs is not None:
        sides, storing = _open_blob_pair(blobs)
        if sides is None:
            return None, None, "snapshot_storing" if storing else "snapshot_expired"
        # Regenerate can keep a run's stored pair for a file the rerun removed.
        return sides[0], "" if change.get("after_read") is False else sides[1], "ok"
    pair = change_pair(change)
    if pair is None or pair_is_excerpt(change):
        return None, None, "no_snapshot"
    after = pair[1]
    if after == "" and change.get("after_read") is True:
        after = EXISTING_EMPTY  # the turn read the file at its end and it was empty: not a deletion
    return pair[0], after, "ok"


def _pending_paths(slot: Any) -> list[str]:
    """Paths the running turn has snapshotted so far. Event loop only.

    A snapshot whose write failed or was refused is marked ``unverified_write``
    and persists as ``omitted_reason: unverified_write``, which the transcript
    read skips; it is skipped here too, so a failed write never shows as edited.
    """
    return _held_paths(getattr(slot, "_file_changes", None))


def _held_paths(held: object) -> list[str]:
    """The paths of a turn accumulator *held*, failed writes left out. Pure."""
    if not isinstance(held, list):
        return []
    return [
        c["path"]
        for c in held
        if isinstance(c, dict) and isinstance(c.get("path"), str) and not c.get("unverified_write")
    ]


def _gated_slot(
    request: web.Request, state: DashboardState, key: str, operation: str
) -> tuple[Any, web.Response | None]:
    """The slot *key* names, or the refusal: no key, an app token's foreign slot, none."""
    if not key:
        return None, web.json_response(
            {"error": "slot required", "code": "slot_required"}, status=400
        )
    slot = state.get_slot(key)
    denied = deny_app_slot_session_access(request.get("app", ""), slot, key, operation)
    if denied is not None:
        return None, denied
    if slot is None:
        return None, slot_not_found()
    return slot, None


def _not_edited() -> web.Response:
    return web.json_response(
        {"error": "This chat has no recorded change to that file", "code": "not_edited"},
        status=404,
    )


async def api_project_session_file_diff(request: web.Request) -> web.Response:
    """GET /api/project/session-file-diff?slot=...&path=... -- one edit's texts.

    ``{path, available, before, after}`` for the newest change this session's
    transcript records to the absolute *path*: the texts the turn runner already
    redacted and stored with that change, never a disk read. ``available`` is
    false, with both texts empty, when that change holds no whole pair (a cut or
    dropped snapshot) or the running turn is still changing the file; the tab
    then shows the working-tree diff instead. When the turn runner stored both
    whole sides (the inline pair is cut, or only excerpt windows around a large
    edit), the answer adds ``snapshot: true`` and ``before_blob`` /
    ``after_blob``, the ids the paged diff routes read (``snapshot_sides``), so
    a client that can page opens ``base=snapshot``; the record's own pair rides
    beside them as above (``available`` true with the excerpt windows, false
    with both texts empty for a cut pair). A side the capture is still writing
    counts as stored: the ids are served at once and the paged route answers
    ``computing`` until it is there. When those sides have since
    expired, there is no ``snapshot`` and an excerpt pair is served alone;
    without one, ``available`` is false with ``reason: "snapshot_expired"``. A
    path this session did not edit, or one the list withholds, answers 404
    ``not_edited``.
    """
    state: DashboardState = request.app["state"]
    caller = request.get("user", "dashboard")
    key = request.query.get("slot", "").strip()
    slot, refusal = _gated_slot(request, state, key, "project_session_file_diff")
    if refusal is not None:
        return refusal
    raw = request.query.get("path", "")
    # Absolute as sent: the list hands out absolute paths, and expanding a
    # `~user` here would be an account lookup on the event loop.
    target = (
        os.path.normpath(raw)
        if raw and os.path.isabs(raw) and len(raw) <= _MAX_PATH_CHARS and "\0" not in raw
        else None
    )
    if target is None:
        return web.json_response(
            {"error": "absolute path required", "code": "path_required"}, status=400
        )
    from kiro_crew.dashboard.chat_utils_display import _redact_for_display
    from kiro_crew.dashboard.handlers.files import _redact_project_path

    def denied(reason: str) -> web.Response:
        _sel().log_api_access(
            caller=caller,
            operation="project_session_file_diff",
            outcome="denied",
            resources=f"slot={key}",
            error=reason,
        )
        return _not_edited()

    def withheld() -> bool:
        # Worker thread only: the sensitive-path check can resolve the path,
        # which blocks on a stalled mount.
        return is_sensitive_path(target) or _redact_project_path(target) != target

    # What the list withholds is not named here either.
    if "[REDACTED" in raw or await asyncio.to_thread(withheld):
        return denied("withheld_path")
    if await asyncio.to_thread(session_runs_remotely, effective_session_key(slot)):
        return denied("remote_session")
    project = slot.project or ""
    unavailable = {"path": target, "available": False, "before": "", "after": ""}
    # Read on the loop, where the running turn writes it; compared in the
    # worker, since resolving a recorded path can expand a `~user`.
    pending = _pending_paths(slot)
    clog = getattr(state, "conversation_log", None)
    history_key = slot_history_key(slot)

    def work() -> (
        tuple[bool, Mapping[str, Any] | None, tuple[str, str] | None, tuple[str, str] | None, bool]
    ):
        # The running turn's snapshot is still being rebuilt; its stored
        # pair, if any, is older than the file now.
        if any(_resolve(p, project) == target for p in pending):
            return True, None, None, None, False
        rows = _read_rows(clog, history_key, whole=True) if clog is not None else []
        change = latest_change(rows, target, project, now=lambda: file_key_now(target))
        # Stored whole sides win over the inline pair, as in ``snapshot_sides``:
        # a large edit's inline pair can be excerpt windows that read as whole.
        blobs = change_blobs(change) if change is not None else None
        pair = change_pair(change) if change is not None else None
        if pair is not None:
            # Redacted again as served, like every stored text the chat view
            # serves: the turn runner redacted it at capture, but a transcript
            # line is writable by the agent's own shell after that.
            pair = (_redact_for_display(pair[0]), _redact_for_display(pair[1]))
        # A side the capture has not written yet is not expired: the ids are
        # served, and the paged route answers `computing` until it is stored.
        expired = False
        if blobs is not None:
            sides, storing = _open_blob_pair(blobs, wait=0.0)
            expired = sides is None and not storing
        return False, change, pair, blobs, expired

    try:
        still_changing, change, pair, blobs, expired = await asyncio.to_thread(work)
    except (OSError, ValueError) as exc:
        _sel().log_api_access(
            caller=caller,
            operation="project_session_file_diff",
            outcome="error",
            resources=f"slot={key}",
            error=type(exc).__name__,
        )
        return web.json_response(
            {"error": "Transcript could not be read", "code": "transcript_unreadable"},
            status=503,
        )
    if still_changing:
        return web.json_response(unavailable)
    _sel().log_api_access(
        caller=caller,
        operation="project_session_file_diff",
        outcome="allowed" if change is not None else "denied",
        resources=f"slot={key}",
    )
    if change is None:
        return _not_edited()
    served = (
        {"path": target, "available": True, "before": pair[0], "after": pair[1]}
        if pair is not None
        else unavailable
    )
    if blobs is not None and expired:
        # The stored sides are gone. The record's pair still rides along for a
        # client that shows the lines the turn changed, but it can be windows
        # around the edit, not the file, so the answer always says it expired.
        # The record's blobs name it, so a view opened on this edit asks for it
        # and gets the notice, not an earlier edit of the same file.
        return web.json_response(
            {
                **served,
                "reason": "snapshot_expired",
                "before_blob": blobs[0],
                "after_blob": blobs[1],
            }
        )
    if blobs is not None:
        # The whole sides are in the snapshot store; the paged diff routes read
        # them (``base=snapshot``), which ``snapshot`` tells a client that can
        # open them to do. The record's own pair rides beside them, when it has
        # one (excerpt windows around a large edit), for a client that cannot.
        return web.json_response(
            {
                **served,
                "snapshot": True,
                "before_blob": blobs[0],
                "after_blob": blobs[1],
            }
        )
    return web.json_response(served)


async def api_project_session_files(request: web.Request) -> web.Response:
    """GET /api/project/session-files?slot=... -- files this session edited.

    ``{files: [{path, ts, exists}], truncated, withheld}``: absolute paths, newest
    change first, at most :data:`MAX_SESSION_FILES`. ``ts`` is the transcript
    row's timestamp (the current time for the running turn); ``exists`` is
    false for a file deleted since. A relative recorded path is resolved
    against the slot's project directory and dropped without one.
    ``truncated``: the list hit its cap and the oldest files are left out.
    ``withheld``: some edits cannot be named here (a sensitive, masked or
    unresolvable path, or files a turn's own record left out). A transcript
    that cannot be read answers 503 ``transcript_unreadable``.
    """
    state: DashboardState = request.app["state"]
    caller = request.get("user", "dashboard")
    key = request.query.get("slot", "").strip()
    slot, refusal = _gated_slot(request, state, key, "project_session_files")
    if refusal is not None:
        return refusal
    project = slot.project or ""
    # A remote session edits files in its own workspace, not on this gateway.
    if await asyncio.to_thread(session_runs_remotely, effective_session_key(slot)):
        return web.json_response({"files": [], "truncated": False, "withheld": False})
    clog = getattr(state, "conversation_log", None)
    pending = _pending_paths(slot)
    history_key = slot_history_key(slot)

    def work() -> tuple[list[dict], bool, bool]:
        from datetime import timezone

        rows = _read_rows(clog, history_key) if clog is not None else []
        now = datetime.now(timezone.utc).isoformat()
        files, capped, withheld = _describe(
            newest_first(_change_paths(rows), pending, now), project
        )
        # A turn's own record leaving files out is not a cap of this list: those
        # files are edits it cannot name, like a withheld path.
        return files, capped, withheld or rows_omit_files(rows)

    try:
        files, truncated, withheld = await asyncio.to_thread(work)
    except (OSError, ValueError) as exc:
        _sel().log_api_access(
            caller=caller,
            operation="project_session_files",
            outcome="error",
            resources=f"slot={key}",
            error=type(exc).__name__,
        )
        return web.json_response(
            {"error": "Transcript could not be read", "code": "transcript_unreadable"},
            status=503,
        )
    _sel().log_api_access(
        caller=caller,
        operation="project_session_files",
        outcome="allowed",
        resources=f"slot={key}",
    )
    return web.json_response({"files": files, "truncated": truncated, "withheld": withheld})
