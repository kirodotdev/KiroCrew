from __future__ import annotations

import logging
import weakref
from typing import TYPE_CHECKING, Any, Callable

from aiohttp import web

from kiro_crew.sel import sel
from kiro_crew.sel_off_loop import write_off_loop

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

FOLDER_KEY = "skip_sessions_badge"
ROW_KEY = "sessions_badge_skipped"
OPERATION = "chat.folder_skip_sessions_badge"


def skip_folder_ids(state: Any) -> frozenset[str]:
    from kiro_crew.dashboard.chat_folders_records import chat_folder_subtrees_ids

    folders = getattr(state, "_folders", None)
    if not isinstance(folders, list):
        return frozenset()
    flagged = [
        f["id"]
        for f in folders
        if isinstance(f, dict) and isinstance(f.get("id"), str) and f.get(FOLDER_KEY) is True
    ]
    return chat_folder_subtrees_ids(state, flagged)


def note_committed_folders(state: DashboardState) -> frozenset[str]:
    folders = getattr(state, "_folders", None)
    skipped = skip_folder_ids(state)
    state._badge_skip_committed = (state.folders_generation(), folders, skipped)
    return skipped


def committed_skip_ids(state: DashboardState) -> frozenset[str]:
    cached = getattr(state, "_badge_skip_committed", None)
    if (
        cached is not None
        and cached[0] == state.folders_generation()
        and cached[1] is getattr(state, "_folders", None)
    ):
        return cached[2]
    return note_committed_folders(state)


def folder_skips_badge(state: DashboardState, folder_id: str) -> bool:
    return bool(folder_id) and folder_id in committed_skip_ids(state)


class PendingFolder(str):
    __slots__ = ()


class OwedFolder(PendingFolder):
    slot: weakref.ref[Any]

    def __new__(cls, folder: str, slot: Any) -> OwedFolder:
        owed = super().__new__(cls, folder)
        owed.slot = weakref.ref(slot)
        return owed


def pending_moves(state: DashboardState) -> dict[str, str]:
    moves = getattr(state, "_badge_pending_moves", None)
    if moves is None:
        moves = {}
        setattr(state, "_badge_pending_moves", moves)
    return moves


def settle_hold(moves: dict[str, str], key: str, pending: str, owed: str, *, owe: bool) -> None:
    held = moves.get(key)
    if held is pending or held is owed:
        if owe:
            moves[key] = owed
        else:
            moves.pop(key, None)


def committed_folder_of(slot: Any, moves: dict[str, str]) -> str:
    key = str(getattr(slot, "key", ""))
    before = moves.get(key)
    if isinstance(before, OwedFolder) and (
        before.slot() is not slot or not getattr(slot, "_dirty", False)
    ):
        moves.pop(key, None)
        before = None
    if before is not None:
        return before
    return str(getattr(slot, "folder_id", "") or "")


def badge_skip_stamper(state: DashboardState) -> Callable[[Any, dict[str, Any]], None] | None:
    skipped = committed_skip_ids(state)
    if not skipped:
        return None
    moves = pending_moves(state)

    def stamp(slot: Any, row: dict[str, Any]) -> None:
        if committed_folder_of(slot, moves) in skipped:
            row[ROW_KEY] = True

    return stamp


def _audit_refusal(caller: str, source: str, fid: str) -> None:
    try:
        sel().log_api_access(
            caller=caller,
            operation=OPERATION,
            outcome="denied",
            source=source,
            resources=f"folder={fid}",
            error="skip_sessions_badge may be set only by the person",
        )
    except Exception:
        logger.warning("Could not audit a refused %s change", FOLDER_KEY, exc_info=True)


def refuse_badge_flag(
    request_app: str, origin: tuple[str, str], fid: str, value: object
) -> web.Response | None:
    source, caller = origin
    if request_app or source != "dashboard":
        write_off_loop(
            lambda: _audit_refusal(
                request_app or caller, "app_isolation" if request_app else source, fid
            )
        )
        return web.json_response(
            {
                "error": "skip_sessions_badge may be set only from the person's own session",
                "code": "skip_sessions_badge_forbidden",
            },
            status=403,
        )
    if not isinstance(value, bool):
        return web.json_response(
            {
                "error": "skip_sessions_badge must be a boolean",
                "code": "skip_sessions_badge_invalid",
            },
            status=400,
        )
    return None
