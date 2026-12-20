"""The recent and favourite project lists."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _MAX_RECENT_PROJECTS,
        _favorite_projects_lock,
        _recent_projects_lock,
        atomic_write,
        config_dir,
        deny_non_dashboard_caller,
        is_sensitive_canonical_path,
        is_sensitive_path,
        read_bounded_json,
        read_bytes_with_retry,
        sel,
    )


def _recent_projects_path() -> Path:
    return config_dir() / "recent_projects.json"


def _load_recent_projects() -> list:
    """The stored recents payload, for the save to edit; the caller holds the lock.

    An absent file is an empty list, and so is a file that is not valid UTF-8 JSON: the
    recents window rebuilds as the user switches projects, so a damaged file is
    replaced rather than refused. Any other `OSError` propagates. That is a file that
    exists but could not be read, such as the Windows sharing violation that outlasts
    `read_bytes_with_retry`, and writing back an empty snapshot then would replace
    the whole stored list with one entry.
    """

    fp = _recent_projects_path()
    try:
        raw = read_bytes_with_retry(fp)
    except FileNotFoundError:
        return []
    try:
        stored = json.loads(raw.decode("utf-8"))
    except ValueError:
        return []
    return stored if isinstance(stored, list) else []


def _save_recent_project(path: str) -> None:
    """Prepend path to recent projects list (deduped, capped).

    The read-modify-write runs under `_recent_projects_lock`, and the file is
    replaced through the shared `atomic_write`, whose rename retries the Windows
    sharing-violation window a handle from outside this process can open. A read
    that fails raises to the caller and leaves the stored list as it was.
    """

    fp = _recent_projects_path()
    fp.parent.mkdir(parents=True, exist_ok=True)
    with _recent_projects_lock:
        existing = [p for p in _load_recent_projects() if p != path]
        existing.insert(0, path)
        atomic_write(fp, json.dumps(existing[:_MAX_RECENT_PROJECTS]), mode=0o600)


def _hidden_from_display(d: str) -> bool:
    """Whether the recents and favourites lists withhold stored entry `d`; worker only.

    An entry stored in its canonical spelling, as the favourites add, the project pick
    and the `set_project` directive write it, is judged by the canonical gate, which
    answers inline here, so a resolver stall cooldown cannot hide a healthy directory.
    Any other spelling, and an entry whose `realpath` fails, keeps the bounded gate,
    which also judges the spelling as written: an entry spelled under a protected
    folder stays hidden wherever it links.
    """

    try:
        canonical = os.path.realpath(d) == d
    except OSError:
        canonical = False
    return is_sensitive_canonical_path(d) if canonical else is_sensitive_path(d)


async def api_recent_projects(request: web.Request) -> web.Response:
    """GET /api/recent-projects — list recently used project directories."""

    def _read_recent_projects() -> list[str]:
        # The file loads under the lock the save holds, so no read in this process is
        # open while a save renames its new list into place. The filesystem probes run
        # after the lock is released: they can stall on a network mount and must not
        # hold up a save.
        try:
            with _recent_projects_lock:
                dirs = _load_recent_projects()
        except OSError:
            dirs = []
        return [
            d
            for d in dirs
            if isinstance(d, str) and os.path.isdir(d) and not _hidden_from_display(d)
        ]

    dirs = await asyncio.to_thread(_read_recent_projects)
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="recent_projects",
        outcome="allowed",
        resources=f"count={len(dirs)}",
    )
    return web.json_response({"dirs": dirs})


def _favorite_projects_path() -> Path:
    return config_dir() / "favorite_projects.json"


class FavoritesUnreadable(Exception):
    """`favorite_projects.json` exists but is not a JSON list we can read."""


def _load_favorite_projects(*, strict: bool = False) -> list[str]:
    """The stored favourites, de-duplicated, with NO filesystem probing.

    This is the list the write paths edit, so it keeps entries whose directory is
    currently unreachable: a favourite on a detached volume or a not-yet-cloned
    worktree must survive a round trip through add or remove rather than being
    deleted as a side effect of someone else's write. `_read_favorite_projects`
    applies the display filter instead.

    An absent file is an empty list. A file that exists but cannot be read or is not
    a JSON list (a hand edit with a typo, a permission change) reads as empty for
    DISPLAY, but `strict=True` raises `FavoritesUnreadable` instead: the write paths
    pass it, because writing back an empty snapshot would silently replace the
    user's whole list, which unlike the recents window cannot be rebuilt.

    The read goes through `read_bytes_with_retry`, as the recents load does, so a
    Windows sharing violation from a handle outside this process (an indexer or an
    AV scanner on the file a write just renamed into place) is retried rather than
    read as an unreadable list.
    """

    fp = _favorite_projects_path()
    if not fp.is_file():
        return []
    try:
        stored = json.loads(read_bytes_with_retry(fp).decode("utf-8"))
    except Exception as exc:
        if strict:
            raise FavoritesUnreadable(str(exc)) from exc
        return []
    if not isinstance(stored, list):
        if strict:
            raise FavoritesUnreadable("not a JSON list")
        return []
    out: list[str] = []
    for entry in stored:
        if isinstance(entry, str) and entry and entry not in out:
            out.append(entry)
    return out


def _read_favorite_projects() -> list[str]:
    """Favourites for display: existing, non-sensitive directories, stored order kept.

    Insertion order is the answer, not recency or the alphabet -- the list is one the
    user curates by hand, so a favourite stays where they put it. The sensitive-path
    filter matches the recents read: a path that became sensitive after it was
    favourited is withheld from the response, and removing it stays possible because
    the delete path reads `_load_favorite_projects` instead of this.

    The file is loaded under `_favorite_projects_lock`, the lock the write transaction
    holds. On Windows a rename cannot replace a file another handle has open, so a
    read open while an add or remove renamed its new list into place failed that
    write with `PermissionError` and lost its change. The filesystem probes run after
    the lock is released: they can stall on a network mount and must not hold up a
    write.
    """

    with _favorite_projects_lock:
        stored = _load_favorite_projects()
    return [d for d in stored if os.path.isdir(d) and not _hidden_from_display(d)]


def _write_favorite_projects(paths: list[str]) -> None:
    """Replace the favourites file atomically.

    Through the shared `atomic_write`: a unique temp, the temp removed on any exit,
    and a rename that retries the Windows sharing-violation window a handle from
    outside this process (an indexer, an AV scanner) can open on either path. The
    explicit owner-only mode is the one the hand-rolled `mkstemp` write always
    published, kept wherever the file lives.
    """

    atomic_write(_favorite_projects_path(), json.dumps(paths), mode=0o600)


def _probe_favorite_candidate(path: str) -> tuple[str, bool, bool]:
    """Resolve `path` and answer (resolved, is a directory, is sensitive).

    One function so the add handler can hand every filesystem probe to a worker thread
    in a single call: `realpath` walks the symlink chain and the sensitivity check
    resolves too, and on a stalled network mount either would freeze the event loop.

    The path is already canonical here, so the sensitivity check is the canonical-path
    gate: off the loop it answers inline with the same gate list, where
    `is_sensitive_path` would resolve again on the resolver pool and read a stall
    cooldown over a healthy directory as a match.
    """

    try:
        resolved = os.path.realpath(os.path.expanduser(path))
    except ValueError:  # a NUL byte or a lone surrogate in the path
        return path, False, False
    return resolved, os.path.isdir(resolved), is_sensitive_canonical_path(resolved)


def _add_favorite_project(path: str) -> list[str]:
    """Append `path` to the favourites; returns the display list.

    Appends rather than prepends so the order the user built stays put. Already
    favourited is a no-op success -- the button is a toggle whose "on" state can be
    requested twice (two tabs, a double click) and neither caller should see an error
    for a list that already says what they asked it to say.
    """

    with _favorite_projects_lock:
        stored = _load_favorite_projects(strict=True)
        if path not in stored:
            stored.append(path)
            _write_favorite_projects(stored)
    return _read_favorite_projects()


def _remove_favorite_project(path: str) -> list[str]:
    """Drop `path` from the favourites; returns the display list.

    Both the path as given and its resolved form are dropped. The add path stores the
    resolved form, but an entry can sit in the file unresolved -- a hand-edited file, or
    a spelling whose symlink chain has since moved -- and a remove that matched only one
    spelling would leave a row the user cannot get rid of. Missing is a no-op.
    """

    try:
        resolved = os.path.realpath(os.path.expanduser(path))
    except ValueError:  # a NUL byte or a lone surrogate in the path
        resolved = path
    with _favorite_projects_lock:
        stored = _load_favorite_projects(strict=True)
        kept = [p for p in stored if p != path and p != resolved]
        if len(kept) != len(stored):
            _write_favorite_projects(kept)
    return _read_favorite_projects()


def _favorites_unreadable_response() -> web.Response:
    """409 for a write refused because the stored list could not be read.

    Refused rather than written: the write would replace a list the user may have
    spent months curating with a single entry. The message names the file so the
    user can repair it, and nothing on disk is touched.
    """

    return web.json_response(
        {
            "error": (
                (
                    f"{_favorite_projects_path().name} could not be read and was left as it "
                    "is. Fix or remove it, then try again."
                )
            ),
            "code": "favorites_unreadable",
        },
        status=409,
    )


async def api_favorite_projects(request: web.Request) -> web.Response:
    """GET /api/favorite-projects — list the favourited project directories."""

    dirs = await asyncio.to_thread(_read_favorite_projects)
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="favorite_projects",
        outcome="allowed",
        resources=f"count={len(dirs)}",
    )
    return web.json_response({"dirs": dirs})


async def api_favorite_project_add(request: web.Request) -> web.Response:
    """POST /api/favorite-projects — favourite one project directory.

    Validated the way setting a slot's project is (`api_chat_slot_project`): a real
    directory, resolved, and not a sensitive path. Storing the resolved form is what
    lets the picker's star compare a row against this list by string.

    Owner-gated, unlike the GET beside it: the favourites file is the owner's own
    config, so an installed app whose manifest covers this path may read the list but
    must not edit it. The gate goes BEFORE the body is read and before any filesystem
    probe, so a refused caller gets no directory-existence oracle out of it.
    """

    denied = deny_non_dashboard_caller(request, "favorite_project_add")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    path = body.get("path", "")
    if not isinstance(path, str):
        return web.json_response(
            {"error": "path must be a string", "code": "path_not_a_string"}, status=400
        )
    # Kept as sent: a folder name can end in a space.
    if not path.strip():
        return web.json_response({"error": "path is required", "code": "path_required"}, status=400)
    path, is_dir, sensitive = await asyncio.to_thread(_probe_favorite_candidate, path)
    if not is_dir:
        return web.json_response(
            {"error": "Not a directory", "code": "not_a_directory"}, status=400
        )
    if sensitive:
        sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="favorite_project_add",
            outcome="denied",
            resources=f"path={path}",
            error="sensitive path",
        )
        return web.json_response({"error": "Access denied", "code": "denied"}, status=403)
    try:
        dirs = await asyncio.to_thread(_add_favorite_project, path)
    except FavoritesUnreadable as exc:
        sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="favorite_project_add",
            outcome="denied",
            resources=f"path={path}",
            error=f"favorites file unreadable: {exc}",
        )
        return _favorites_unreadable_response()
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="favorite_project_add",
        outcome="allowed",
        resources=f"path={path} count={len(dirs)}",
    )
    return web.json_response({"dirs": dirs})


async def api_favorite_project_remove(request: web.Request) -> web.Response:
    """DELETE /api/favorite-projects?path=… — un-favourite one project directory.

    The path comes from the query string, not a body, because a DELETE body is not
    carried reliably by every client. None of the add path's filesystem checks run
    here: a favourite whose directory was deleted, or which became sensitive after it
    was stored, is exactly the row a user needs to be able to remove, and demanding it
    still be a listable directory would strand it.

    Owner-gated for the same reason as the add above.
    """

    denied = deny_non_dashboard_caller(request, "favorite_project_remove")
    if denied is not None:
        return denied
    path = request.query.get("path") or ""
    if not path.strip():
        return web.json_response({"error": "path is required", "code": "path_required"}, status=400)
    try:
        dirs = await asyncio.to_thread(_remove_favorite_project, path)
    except FavoritesUnreadable as exc:
        sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="favorite_project_remove",
            outcome="denied",
            resources=f"path={path}",
            error=f"favorites file unreadable: {exc}",
        )
        return _favorites_unreadable_response()
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="favorite_project_remove",
        outcome="allowed",
        resources=f"path={path} count={len(dirs)}",
    )
    return web.json_response({"dirs": dirs})
