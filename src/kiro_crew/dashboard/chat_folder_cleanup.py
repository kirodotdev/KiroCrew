"""Bulk delete of sidebar folders that hold no live session.

``POST /api/chat/folders/cleanup`` is the folder twin of the session cleanup
(``/api/chat/slots/cleanup``): a dry run lists what would go, a second call
deletes it. It exists because agents file their worker sessions into folders
they create on the fly (``<goal>/<agent>``), so a busy sidebar collects dozens
of folders whose sessions have all closed. Deleting them one by one through the
row menu does not scale, and hiding them only moves the clutter out of sight.

A folder is removable when nothing that still runs would notice it going:

* no LIVE session is filed in it or anywhere below it, and no saved cron job
  files its tab into it or anywhere below it (the job keeps the folder's id,
  so recreating the folder by name would not bring the filing back),
* it is not, and does not hold, the folder Settings files new chats into
  (``dashboard.default_session_folder``), which is kept by id the same way,
* none of its rows carries a setting the person chose (project directory,
  default agent, steering directories, tags, color, icon, Chat expiry time), and
* it is not a channel folder: neither one stamped for a channel nor one whose
  name a channel's ``session_folder`` setting names. Inbound channel sessions
  are filed by looking that name up, and only a settings save creates the
  folder again, so deleting it would leave every later channel session
  unfiled.
* it is not a Bot's home folder (``mate_folders``). A folder INSIDE a Bot's
  home goes once it holds no live and no archived session, and a setting on
  it does not keep it: only the Bot writes there, so the person never chose
  that setting.

Archived sessions do not keep a folder, except one inside a Bot's home. Deleting the folder leaves them in
Older Sessions, unfiled, the same as the single-folder delete does: a
``folder_id`` that names no folder is ignored when the history is read. While
the session store cannot be listed in full, those archived sessions are
unknown, so the request deletes nothing, as for an unreadable cron store.

Top-level folders are spared unless the request asks for them. They are the
ones a person usually made by hand, while the deep ones are what agents leave
behind.

A request that names a ``root`` folder (the folder menu's "Close sessions and
delete") covers that folder and every folder under it, and nothing else.
Picking the folder stands in for the top-level opt-in and for the setting rule,
so a configured folder in that tree goes too; every other rule above still
keeps a folder. Its dry run previews the tree as it will be once the sessions
in it are closed, so it does not count them; the delete counts every session
still live. The real run closes the sessions the person saw (``close``) itself,
before that count and as the person's ✕ does, a Bot's sessions included, so the
sessions it closes and the ones it counts come from the same slot table; with
``close_only`` it closes them and deletes no folder. Only the person's browser may
send ``close``: an internal-secret caller is refused 403 ``close_forbidden`` and
closes a session through ``DELETE /api/chat/slots/{slot}`` and its fences instead,
and a root inside a Bot's home refuses ``close`` with 409 ``bot_home_tree``. A root inside a Bot's home
removes nothing: closing that tree's sessions would end the Bot's work, so every
folder there stays.

A dashboard session that is not the owner's (a channel allowlist link) gets 403
``owner_only`` from ``require_owner_for_dashboard_caller`` on every call, the
dry run included, as on ``DELETE /api/chat/folders/{id}``: the folders are the
owner's, and the dry run lists their ids. A Shared Crew teammate passes.
"""

from __future__ import annotations

import asyncio
import logging
import math
from typing import Any, Iterable

from aiohttp import web

from kiro_crew.chat_list_pool import chat_list_pool_off_loop
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.dashboard import tab_waits
from kiro_crew.dashboard.channel_folders import CHANNEL_CONFIG_SECTIONS
from kiro_crew.dashboard.chat_folders import (
    _CHAT_FOLDER_ICON_EPOCHS,
    _CHAT_FOLDER_PENDING_ICON_TASKS,
    _audit_origin,
    _effective_request_app,
    _prune_icon_tasks_from_other_loops,
    _refuse_unattributable_caller,
    archived_folder_counts,
)
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.mate_folders import is_mate_home, mate_home_subtree_ids
from kiro_crew.dashboard.mate_subfolder_delete import is_person_browser
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.token_auth import MEMBER_CHAT_PRINCIPAL_KEY
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: Folder fields that mean the person configured the folder on purpose. A row
#: carrying any of them is kept even when it is empty: deleting it would throw
#: the setting away along with the row. ``pinned`` is one: a folder the person
#: pinned is a folder they asked to keep seeing.
_KEEP_FIELDS = (
    "project_dir",
    "default_agent",
    "default_destination_crew",
    "default_prompt",
    "chat_expiry_hours",
    "steering_dirs",
    "tags",
    "color",
    "icon",
    "pinned",
    "skip_sessions_badge",
)


def _order_key(folder: dict[str, Any]) -> int:
    """A folder's stored position as a sort key; a non-number is 0.

    ``folders.json`` is loaded with only ``id`` checked, so a hand-edited or
    legacy ``order`` reaches this module verbatim. A sort key that raised on
    it would turn the whole cleanup into a 500 for one bad row.
    """
    value = folder.get("order", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    return int(value)


def _name_key(name: object) -> str:
    return str(name or "").strip().lower()


def channel_folder_names() -> set[str]:
    """Folder names some channel's ``session_folder`` setting points at.

    A channel can adopt an existing folder by name without stamping it
    (``ensure_channel_folder``), so the ``channel`` field alone misses it.
    Matched case-insensitively, as the channel lookup does.

    Raises when config cannot be read: unlike the channel lookup, which may
    treat that as "off", a cleanup that cannot tell which folders a channel
    files into must delete nothing.

    Raises as well when the load came back degraded for a channel section or
    for the whole document: the loader then substitutes defaults, which would
    read as "no channel files anywhere".

    Blocking (config I/O): the route runs it off the loop, under the
    folder-store lock for the delete.
    """
    cfg = KiroCrewConfig.load()
    degraded = cfg.degraded_sections
    sections = set(CHANNEL_CONFIG_SECTIONS.values())
    if DEGRADED_WHOLE_CONFIG in degraded or degraded & sections:
        # The loader handed back defaults for what it could not parse, so a
        # channel's folder name would read as empty rather than as unknown.
        raise _ConfigUnreadable(f"degraded config sections: {sorted(degraded)}")
    names = {
        _name_key(getattr(getattr(cfg, section, None), "session_folder", ""))
        for section in sections
    }
    names.discard("")
    return names


def default_session_folder_ids() -> set[str]:
    """The folder new chats are filed into (``dashboard.default_session_folder``).

    An empty folder the person picked as their default is still in use: deleting
    it would leave every later New chat unfiled. It is kept like a folder a live
    session sits in, so its ancestors stay too.

    Raises, like :func:`channel_folder_names`, when the dashboard section or the
    whole document loaded degraded, since a default then reads as unset rather
    than unknown. Blocking (config I/O).
    """
    cfg = KiroCrewConfig.load()
    degraded = cfg.degraded_sections
    if DEGRADED_WHOLE_CONFIG in degraded or "dashboard" in degraded:
        raise _ConfigUnreadable(f"degraded config sections: {sorted(degraded)}")
    configured = getattr(cfg.dashboard, "default_session_folder", "")
    return {configured} if isinstance(configured, str) and configured else set()


def _keeps_itself(
    folder: dict[str, Any],
    kept_names: set[str] | frozenset[str] = frozenset(),
    *,
    settings: bool = True,
) -> bool:
    """Whether *folder* must stay for its own sake, regardless of contents.

    *settings* False drops the setting rule (``_KEEP_FIELDS``); the channel
    rule always holds.
    """
    if folder.get("channel") or _name_key(folder.get("name")) in kept_names:
        return True
    return settings and any(folder.get(field) for field in _KEEP_FIELDS)


def _root_kept_reason(
    folders: list[dict[str, Any]],
    root: str,
    job_folders: set[str],
    default_ids: set[str],
    kept_names: set[str],
) -> str:
    """Why a root the preview leaves out stays: ``cron``, ``default``,
    ``channel``, or ``kept`` for anything else (a Bot home, a folder inside it
    still in use)."""
    if root in job_folders:
        return "cron"
    if root in default_ids:
        return "default"
    folder = next((f for f in folders if str(f.get("id") or "") == root), None)
    kept = {_name_key(n) for n in kept_names} - {""}
    if folder is not None and (folder.get("channel") or _name_key(folder.get("name")) in kept):
        return "channel"
    return "kept"


def removable_folder_ids(
    folders: list[dict[str, Any]],
    occupied: Iterable[str],
    *,
    include_top_level: bool,
    kept_names: Iterable[str] = (),
    root: str = "",
    archived: Iterable[str] = (),
) -> list[str]:
    """Ids of folders with no occupied folder or kept folder at or below them.

    *occupied* is the set of folder ids a live session is filed in.
    *archived* is the set of folder ids an archived session is filed in. It
    keeps only a folder inside a Bot's home, so the cleanup answers as the
    person's single delete of such a folder does; any other folder still goes.
    *kept_names* are folder names a channel files into (see
    :func:`channel_folder_names`); a folder with one of them keeps itself, and
    so does a Bot's home folder. A folder is
    removable when it is not occupied, does not keep itself, and every child is
    removable too, so a whole empty branch goes at once and a branch with one
    live session somewhere inside keeps every ancestor of that session.

    A *root* id limits the answer to that folder and its subtree, the root
    included at any depth, and drops the setting rule (see the module
    docstring); *include_top_level* is then not read.

    Returned in tree order (parents before children) so a preview reads like
    the sidebar. A cycle in ``parent_id`` (a damaged store) is treated as
    keeping every folder on it. So is an ``id`` that more than one row
    carries: a delete removes every row with that id, so one empty row would
    take a configured twin with it. Each such row's parent is kept too.
    """
    occupied_ids = {str(fid) for fid in occupied if fid}
    kept = {_name_key(n) for n in kept_names} - {""}
    seen_ids: set[str] = set()
    duplicated: set[str] = set()
    for folder in folders:
        fid = str(folder.get("id") or "")
        if fid:
            (duplicated if fid in seen_ids else seen_ids).add(fid)
    for folder in folders:
        if str(folder.get("id") or "") in duplicated:
            occupied_ids.add(str(folder.get("id")))
            occupied_ids.add(str(folder.get("parent_id") or ""))
    # A Bot's home keeps itself, empty or not. A folder inside one goes when
    # empty, and the setting rule skips it, because a setting there was the
    # Bot's choice, not the person's. A ``project_dir`` still keeps it: the
    # next worker filed there runs in that repository, so a bulk cleanup must
    # not move the Bot's work out of it. An archived session keeps it too.
    in_bot_home = mate_home_subtree_ids(folders)
    occupied_ids.update(str(fid) for fid in archived if str(fid) in in_bot_home)
    occupied_ids.discard("")
    by_id = {str(f.get("id") or ""): f for f in folders if f.get("id")}
    children: dict[str, list[str]] = {}
    for fid, folder in by_id.items():
        parent = str(folder.get("parent_id") or "")
        if parent in by_id:
            children.setdefault(parent, []).append(fid)

    verdict: dict[str, bool] = {}
    visiting: set[str] = set()

    def _removable(fid: str) -> bool:
        if fid in verdict:
            return verdict[fid]
        if fid in visiting:
            return False
        visiting.add(fid)
        folder = by_id[fid]
        ok = (
            fid not in occupied_ids
            and not is_mate_home(folder)
            and not _keeps_itself(folder, kept, settings=not root and fid not in in_bot_home)
            and not (fid in in_bot_home and folder.get("project_dir"))
        )
        for child in children.get(fid, []):
            # Evaluate every child even after one fails, so each child gets its
            # own verdict: a kept sibling must not hide an empty one.
            ok = _removable(child) and ok
        visiting.discard(fid)
        verdict[fid] = ok
        return ok

    for fid in by_id:
        _removable(fid)

    ordered: list[str] = []

    def _walk(fid: str, depth: int, seen: set[str]) -> None:
        if fid in seen:
            return
        seen.add(fid)
        if verdict.get(fid) and (bool(root) or include_top_level or depth > 0):
            ordered.append(fid)
        for child in sorted(children.get(fid, []), key=lambda c: _order_key(by_id[c])):
            _walk(child, depth + 1, seen)

    if root:
        tops = [root] if root in by_id else []
    else:
        tops = [fid for fid, f in by_id.items() if str(f.get("parent_id") or "") not in by_id]
    seen: set[str] = set()
    for top in sorted(tops, key=lambda r: _order_key(by_id[r])):
        _walk(top, 0, seen)
    return ordered


def confirmed_subset(
    folders: list[dict[str, Any]], removable: Iterable[str], previewed: Iterable[str]
) -> list[str]:
    """The previewed folders that may still go, without orphaning anything.

    A folder is deleted only when the person saw it in the preview AND it is
    still removable now. A folder whose child would stay (a child made after
    the preview, so never shown) is dropped too, and that repeats up the
    chain, so a delete never leaves a folder pointing at a missing parent.
    Keeps the order of *removable*.
    """
    allowed = {str(fid) for fid in previewed if fid}
    picked = [fid for fid in removable if fid in allowed]
    keep = set(picked)
    children: dict[str, list[str]] = {}
    for folder in folders:
        fid = str(folder.get("id") or "")
        parent = str(folder.get("parent_id") or "")
        if fid and parent:
            children.setdefault(parent, []).append(fid)
    changed = True
    while changed:
        changed = False
        for fid in list(keep):
            if any(child not in keep for child in children.get(fid, [])):
                keep.discard(fid)
                changed = True
    return [fid for fid in picked if fid in keep]


def _closed_bot_homes(folders: list[dict[str, Any]], open_: bool, root: str = "") -> set[str]:
    """Every folder in a Bot's home, as occupied, unless *open_* (the person's
    browser). A *root* inside a Bot's home closes them too: that scope closes
    the tree's sessions and drops the setting rule, which would end the Bot's
    live work and remove a sub-folder that carries a ``project_dir``."""
    in_homes = mate_home_subtree_ids(folders)
    return in_homes if not open_ or (root and root in in_homes) else set()


def _live_folder_ids(state: DashboardState) -> set[str]:
    """Folder ids a live session is filed in right now."""
    return {
        str(getattr(slot, "folder_id", "") or "")
        for slot in getattr(state, "_slots", {}).values()
        if getattr(slot, "folder_id", "")
    }


def _refusal(request_app: str, fid_note: str) -> web.Response:
    sel().log_api_access(
        caller=request_app,
        operation="chat.folder_cleanup",
        outcome="denied",
        source="app_isolation",
        resources=fid_note,
        error="agents cannot delete folders",
    )
    return web.json_response(
        {
            "error": "only the person can delete folders",
            "code": "folder_delete_forbidden",
        },
        status=403,
    )


class _ConfigUnreadable(Exception):
    """Channel settings could not be read, or the load was degraded."""


class _CronUnreadable(Exception):
    """The cron store was busy or unreadable."""


class _HistoryUnreadable(Exception):
    """The session store was not listed in full, so archived sessions are unknown."""


def _unreadable(exc: Exception) -> web.Response:
    logger.warning("folder cleanup: refused, %s", type(exc).__name__, exc_info=exc)
    if isinstance(exc, _CronUnreadable):
        return _cron_unreadable()
    if isinstance(exc, _HistoryUnreadable):
        return _history_unreadable()
    return _config_unreadable()


def _cron_unreadable() -> web.Response:
    return web.json_response(
        {
            "error": "Scheduled jobs could not be read. Try again.",
            "code": "cron_unreadable",
        },
        status=503,
    )


def _config_unreadable() -> web.Response:
    return web.json_response(
        {
            "error": "Channel settings could not be read. Try again.",
            "code": "config_unreadable",
        },
        status=503,
    )


def _history_unreadable() -> web.Response:
    return web.json_response(
        {
            "error": "Archived sessions could not be read. Try again.",
            "code": "history_unreadable",
        },
        status=503,
    )


async def api_chat_folders_cleanup(request: web.Request) -> web.Response:
    """POST /api/chat/folders/cleanup — delete folders that hold no live session.

    Body: ``{"dry_run": true, "include_top_level": false}``. Both default to
    false. An optional ``"root": "<folder id>"`` scopes the request to that
    folder's tree (see the module docstring). A dry run answers
    ``{"ids": [...], "archived": {id: n}}`` and changes nothing. A real run
    must send back the ``ids`` the person saw in the preview, and deletes only
    those that are still removable; it answers ``{"deleted": [...]}``. With a
    ``root``, ``"close": [<session key>, ...]`` closes those sessions first and
    adds ``closed`` and ``stayed_open`` to the answer; ``"close_only": true``
    closes them and skips the folder delete (``ids`` is then not read).

    Person only, like the single-folder delete: an app or crew member is
    refused, because the emptiness of a folder cannot be checked in the same
    lock as the session archive, and the person is the one who can see the
    preview before confirming. A dashboard session that is not the owner's is
    refused every call, the dry run included (see the module docstring).
    """
    state: DashboardState = request.app["state"]
    if (refusal := _refuse_unattributable_caller(state, request)) is not None:
        return refusal
    request_app = _effective_request_app(state, request)
    if request_app:
        return _refusal(request_app, "cleanup")
    member = str(request.get(MEMBER_CHAT_PRINCIPAL_KEY) or "")
    if member:
        return _refusal(member, "cleanup")
    # A dashboard session that is not the owner's (a channel allowlist link)
    # carries the same empty app claim as the owner's, so neither refusal above
    # stops it. The folders are the owner's: it deletes none and closes no
    # session, and the dry run is refused too, because it lists their ids.
    denied = await require_owner_for_dashboard_caller(request, "chat.folder_cleanup")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None
    dry_run = body.get("dry_run") is True
    include_top_level = body.get("include_top_level") is True
    root = body.get("root", "")
    if not isinstance(root, str):
        # Never fall back to the whole sidebar for a malformed scope.
        return web.json_response(
            {"error": "root must be a folder id", "code": "invalid_root"}, status=400
        )
    source, caller = _audit_origin(request)
    # Any caller but the person's browser keeps every folder in a Bot's home.
    bot_subfolders_open = is_person_browser("", request)
    close_only = body.get("close_only") is True
    to_close = body.get("close", [])
    if not isinstance(to_close, list) or not all(isinstance(key, str) for key in to_close):
        return web.json_response(
            {"error": "close must list the previewed session keys", "code": "invalid_close"},
            status=400,
        )
    incarnations = body.get("incarnations", {})
    if not isinstance(incarnations, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in incarnations.items()
    ):
        return web.json_response(
            {"error": "incarnations must map session keys to ids", "code": "invalid_close"},
            status=400,
        )
    if (close_only or to_close) and not root:
        # Closing sessions is scoped to one folder's tree, never the whole sidebar.
        return web.json_response(
            {"error": "closing sessions needs a root folder", "code": "invalid_root"}, status=400
        )
    if (close_only or to_close) and not bot_subfolders_open:
        # Only the person's own browser may close sessions through this route. An
        # internal-secret caller (an agent tool, a sandboxed process, a script cron)
        # closes a session through DELETE /api/chat/slots/{slot}, whose own-slot and
        # creator fences then apply to it.
        sel().log_api_access(
            caller=caller,
            operation="chat.folder_cleanup_close",
            outcome="denied",
            source=source,
            error="only the person's browser may close sessions here",
        )
        return web.json_response(
            {"error": "only the person can close sessions here", "code": "close_forbidden"},
            status=403,
        )
    if (close_only or to_close) and root in mate_home_subtree_ids(state._folders):
        # Closing a tree inside a Bot's home would end the Bot's work, and that tree
        # removes no folder either (see the module docstring).
        return web.json_response(
            {"error": "sessions in a Bot's folder are not closed here", "code": "bot_home_tree"},
            status=409,
        )
    previewed = body.get("ids")
    if (
        not dry_run
        and not close_only
        and (not isinstance(previewed, list) or not all(isinstance(fid, str) for fid in previewed))
    ):
        return web.json_response(
            {"error": "ids must list the previewed folder ids", "code": "invalid_ids"},
            status=400,
        )
    # A folder whose chats the startup restore has not brought back yet looks empty.
    if (loading := await tab_waits.hold_for_every_chat(state)) is not None:
        return loading

    async def _referents() -> tuple[set[str], set[str], set[str]]:
        """Folder ids saved jobs file into, the default folder's id, and folder
        names channels file into.

        Both are strict, off-loop reads: an unreadable or busy store is an
        unknown set, not an empty one, so they raise and nothing is deleted.
        """
        try:
            jobs = await state.crons.chat_folder_ids_async()
        except Exception as exc:  # noqa: BLE001 - fail closed, delete nothing
            raise _CronUnreadable() from exc
        try:
            names = await asyncio.to_thread(channel_folder_names)
            default_ids = await asyncio.to_thread(default_session_folder_ids)
        except Exception as exc:  # noqa: BLE001 - fail closed, delete nothing
            raise _ConfigUnreadable() from exc
        return jobs, default_ids, names

    if dry_run:
        # A preview only: the delete below re-reads everything under the lock.
        try:
            job_folders, default_ids, kept_names = await _referents()
        except (_CronUnreadable, _ConfigUnreadable) as exc:
            return _unreadable(exc)
        # The archive scan is a synchronous walk of the session store; keep it
        # off the loop like the folder list read does.
        loop = asyncio.get_running_loop()
        history, listed = await loop.run_in_executor(
            await chat_list_pool_off_loop(), archived_folder_counts, state
        )
        if not listed:
            return _unreadable(_HistoryUnreadable())
        # Read committed folder state under the store lock: an unlocked read
        # could see a mutation whose write is about to be rolled back.
        # A root preview shows the tree once its sessions are closed.
        live: set[str] = set() if root else _live_folder_ids(state)

        def _preview(folders: list[dict[str, Any]]) -> tuple[list[str], str]:
            # The default folder is kept the way a job's folder is: as occupied.
            ids = removable_folder_ids(
                folders,
                live
                | job_folders
                | default_ids
                | _closed_bot_homes(folders, bot_subfolders_open, root),
                include_top_level=include_top_level,
                kept_names=kept_names,
                root=root,
                archived=[fid for fid, n in history.items() if n],
            )
            if not root or root in ids:
                return ids, ""
            return ids, _root_kept_reason(folders, root, job_folders, default_ids, kept_names)

        ids, root_kept = await state.read_folders(_preview)
        sel().log_api_access(
            caller=caller,
            operation="chat.folder_cleanup_dry_run",
            outcome="allowed",
            source=source,
            resources=f"count={len(ids)}",
        )
        return web.json_response(
            {
                "ok": True,
                "dry_run": True,
                "ids": ids,
                "count": len(ids),
                "archived": {fid: history[fid] for fid in ids if history.get(fid)},
                **({"root_kept": root_kept} if root_kept else {}),
            }
        )

    # The server closes the tree's sessions itself, before the folder check below,
    # so the sessions it closes are read from the same slot table that check counts.
    closed, stayed_open = (
        await close_tree_sessions(state, root, to_close, incarnations) if to_close else ([], [])
    )
    if to_close:
        sel().log_api_access(
            caller=caller,
            operation="chat.folder_cleanup_close",
            outcome="allowed",
            source=source,
            resources=f"closed={len(closed)} stayed_open={len(stayed_open)}",
        )
    if close_only:
        return web.json_response(
            {"ok": True, "deleted": [], "count": 0, "closed": closed, "stayed_open": stayed_open}
        )

    referents: dict[str, set[str]] = {}

    async def _prepare() -> None:
        # Awaited UNDER the folder-store lock, so no folder writer lands between
        # these reads and the delete. A channel settings save commits its
        # ``session_folder`` before it takes that lock to adopt the folder, and
        # a job save that names a folder checks and persists it while holding
        # the lock (``_persist_holding_folder``), so each either finished first --
        # and is seen here -- or runs after and finds the folder gone.
        jobs, default_ids, referents["names"] = await _referents()
        loop = asyncio.get_running_loop()
        history, listed = await loop.run_in_executor(
            await chat_list_pool_off_loop(), archived_folder_counts, state
        )
        if not listed:
            raise _HistoryUnreadable()
        referents["archived"] = {fid for fid, n in history.items() if n}
        # The default folder is kept the way a job's folder is: as occupied.
        referents["jobs"] = jobs | default_ids

    def _prune(folders: list[dict[str, Any]]) -> tuple[bool, list[str]]:
        # Occupancy is read inside the store lock so a session filed between the
        # preview and this call keeps its folder (and every ancestor of it), and
        # only previewed folders go, so one emptied after the preview stays.
        removable = removable_folder_ids(
            folders,
            _live_folder_ids(state)
            | referents["jobs"]
            | _closed_bot_homes(folders, bot_subfolders_open, root),
            include_top_level=include_top_level,
            kept_names=referents["names"],
            root=root,
            archived=referents["archived"],
        )
        ids = confirmed_subset(folders, removable, previewed or [])
        if not ids:
            return False, []
        gone = set(ids)
        folders[:] = [f for f in folders if str(f.get("id") or "") not in gone]
        return True, ids

    try:
        removed = await state.mutate_folders(_prune, prepare=_prepare)
    except (_CronUnreadable, _ConfigUnreadable, _HistoryUnreadable) as exc:
        return _unreadable(exc)
    _prune_icon_tasks_from_other_loops(asyncio.get_running_loop())
    for fid in removed:
        _CHAT_FOLDER_ICON_EPOCHS.pop(fid, None)
        pending = _CHAT_FOLDER_PENDING_ICON_TASKS.pop(fid, None)
        if pending is not None and not pending.done():
            pending.cancel()
    if removed:
        state.push_slots_update()
    sel().log_api_access(
        caller=caller,
        operation="chat.folder_cleanup",
        outcome="allowed",
        source=source,
        resources=f"count={len(removed)}",
    )
    logger.info("folder cleanup: deleted %d folder(s)", len(removed))
    return web.json_response(
        {
            "ok": True,
            "deleted": removed,
            "count": len(removed),
            **({"closed": closed, "stayed_open": stayed_open} if to_close else {}),
        }
    )


async def close_tree_sessions(
    state: DashboardState,
    root: str,
    keys: Iterable[str],
    incarnations: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """Close each of *keys* still open and still filed under *root*, as the ✕ does.

    *keys* are the sessions the person saw in the preview, so one filed in the
    tree after it stays open, and one moved out of the tree meanwhile is left
    alone. *incarnations* names the incarnation each key had then, as the row ✕
    sends ``?incarnation=``: a slot that has since been replaced under the same
    key is a session the person never saw, so it stays open and is not reported. Each close is the person's own (:func:`close_as_person`), so a
    conductor's open workers close with it, a Bot's session included. Returns
    ``(closed, stayed_open)`` keys; a worker that would not close with its
    conductor is in ``stayed_open`` too.
    """
    from kiro_crew.dashboard.chat_folders_records import chat_folder_subtree_ids
    from kiro_crew.dashboard.chat_handlers import close_as_person

    closed: list[str] = []
    stayed_open: list[str] = []
    for key in dict.fromkeys(keys):
        slot = state._slots.get(key)
        if slot is None:
            continue
        # Read again per session: each close awaits, and a folder can move meanwhile.
        if str(getattr(slot, "folder_id", "") or "") not in chat_folder_subtree_ids(state, root):
            continue
        expected = (incarnations or {}).get(key, "")
        if expected and getattr(slot, "_dashboard_card_identity", None) != expected:
            continue
        try:
            workers, failed = await close_as_person(state, slot, key)
        except Exception as exc:  # noqa: BLE001 - one refusal must not stop the rest
            logger.warning("folder cleanup: session %s stayed open: %s", key, exc)
            stayed_open.append(key)
            continue
        closed.append(key)
        closed.extend(workers)
        stayed_open.extend(failed)
    # A worker whose close failed with its conductor can close on its own turn
    # later in the list: only a session still unclosed at the end stayed open.
    done = set(closed)
    return closed, [key for key in dict.fromkeys(stayed_open) if key not in done]
