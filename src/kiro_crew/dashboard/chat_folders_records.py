"""Chat folder records and who may write them.

The folder cap and tag check, what a folder holds (history counts, filed slots,
archived sessions), the creator mark, caller attribution and the member and
channel refusals, the create errors and ``create_folder_record``, the store-side
create the folder routes and the scaffold share. New rules about a folder record
or its writer go here.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig, config_dir
from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.dashboard.chat_folder_order import next_folder_order
from kiro_crew.dashboard.chat_folders_icons import _is_single_emoji, _is_valid_folder_color
from kiro_crew.dashboard.chat_folders_paths import (
    _folder_project_overlap_denied,
    _resolve_project_dir,
    _validate_project_dir,
    _validate_steering_dirs,
)
from kiro_crew.dashboard.chat_tags import tags_write_lock, validate_folder_tag_ids
from kiro_crew.dashboard.folder_ownership import _folder_owner_app, _is_descendant
from kiro_crew.dashboard.handlers import agent_catalog
from kiro_crew.dashboard.slot_ownership import slot_not_found
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.token_auth import (
    KNOWN_INTERNAL_CALLERS,
    MEMBER_CHAT_PRINCIPAL_KEY,
    refuse_unattributable_caller,
    request_origin,
)
from kiro_crew.executors import discovery_executor
from kiro_crew.instances.crew_ref import clean_crew_ref
from kiro_crew.messaging.link import is_channel_session_key
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE
from kiro_crew.search_folder_scope import FolderScope
from kiro_crew.sel import sel
from kiro_crew.slack.features import folder_project_dir

logger = logging.getLogger("kiro_crew.dashboard.chat_folders")


#: The ceiling on chat folders, the folder-tree counterpart to
#: :data:`~kiro_crew.dashboard.state.MAX_LIVE_SLOTS`. Folder creation had no bound
#: at all: every other create path in the dashboard tests a ceiling, so an
#: automated caller looping on this one was the single way to grow durable
#: on-disk state without limit.
#:
#: Chosen to sit far above any hand-built tree -- a person organizing chats works
#: in tens of folders, not hundreds -- so the only thing that ever reaches it is a
#: runaway loop. Tested under ``mutate_folders``, not before it: the count is only
#: authoritative while the lock is held, which is the same reason the parent is
#: re-checked and ``order`` recounted there.
MAX_CHAT_FOLDERS = 500

#: PATCH fields that change how the sidebar draws a folder rather than what the
#: folder is. A person changing only these has not claimed the folder:
#: collapsing it to look past it, or a drag that renumbers its siblings. They are
#: also the only fields a mate's home folder takes from anyone.
LAYOUT_ONLY_FIELDS = frozenset({"collapsed", "order"})

#: The longest ``default_prompt`` a folder keeps. Every slots frame carries the
#: whole folder list, so this bounds what each folder adds to every frame.
MAX_FOLDER_DEFAULT_PROMPT_CHARS = 4000

#: The longest Chat expiry time a folder takes, in hours: 3650 days, the most
#: ``dashboard.idle_slot_sweep_days`` takes.
MAX_FOLDER_CHAT_EXPIRY_HOURS = 3650 * 24

#: The data-home file :func:`migrate_folder_member_labels` writes once it has run.
#: Builds v0.12.1 and lts-v0.1.0 wrote it too, after rewriting each such label to
#: the crewmate's key.
FOLDER_MEMBER_LABELS_MARKER = "folder_member_labels_migrated"

#: The data-home file :func:`migrate_folder_member_labels` writes once it has also
#: checked, on a home that ran that rewrite, the folders it may have moved.
FOLDER_MEMBER_KEYS_CHECKED_MARKER = "folder_member_keys_checked"


def clean_folder_default_prompt(raw: object) -> str:
    """A folder's ``default_prompt`` as stored, kept as typed: ``None`` or blank is ``""``.

    Raises:
        FolderCreateError: a non-string, or one longer than
            :data:`MAX_FOLDER_DEFAULT_PROMPT_CHARS`.
    """
    if raw is None:
        return ""
    if not isinstance(raw, str) or len(raw) > MAX_FOLDER_DEFAULT_PROMPT_CHARS:
        raise FolderCreateError(
            f"default_prompt must be text of at most {MAX_FOLDER_DEFAULT_PROMPT_CHARS} characters",
            "default_prompt_invalid",
        )
    return raw if raw.strip() else ""


def clean_folder_chat_expiry_hours(raw: object) -> int:
    """A folder's ``chat_expiry_hours`` as stored; ``None`` or ``""`` is ``0``, not set.

    ``0`` is refused rather than read as "never": a subfolder set to it would
    still follow its parent's expiry.

    Raises:
        FolderCreateError: anything but a whole number of hours from 1 to
            :data:`MAX_FOLDER_CHAT_EXPIRY_HOURS`.
    """
    if raw is None or raw == "":
        return 0
    if (
        isinstance(raw, bool)
        or not isinstance(raw, int)
        or not 1 <= raw <= MAX_FOLDER_CHAT_EXPIRY_HOURS
    ):
        raise FolderCreateError(
            "chat_expiry_hours must be a whole number of hours from 1 to"
            f" {MAX_FOLDER_CHAT_EXPIRY_HOURS}",
            "chat_expiry_hours_invalid",
        )
    return raw


def _validate_folder_tags(state: DashboardState, raw: Any) -> tuple[list[str] | None, str | None]:
    """Validate a folder ``tags`` payload against the tag vocabulary.

    Returns ``(clean_ids, None)`` on success or ``(None, error)`` on rejection.
    Only the payload SHAPE is rejected (``tags`` must be an array) — matching
    ``api_chat_slot_tags``, the sibling this endpoint mirrors, unknown ids and
    non-string entries are silently FILTERED, not 400ed. That leniency is
    load-bearing: a dangling id can legitimately exist on a folder (the
    acknowledged best-effort strip failure in ``api_chat_tag_delete``), and a
    strict endpoint would make every subsequent save of that folder fail —
    the "permanently uneditable folder" class. Filtering at the write means a
    stale reference is shed on the next save instead of bricking it.
    ``clean_ids`` is deduped preserving first-seen order, with no count cap
    (vocabulary membership plus dedupe already bounds the list). An empty list
    is valid — it means "no tags", the same way an absent ``color`` means
    "default color".

    Only the payload SHAPE is owned here (``tags`` must be an array → 400,
    matching the sibling ``api_chat_slot_tags``); everything after the shape
    check DELEGATES to ``validate_folder_tag_ids`` — the single definition of
    a usable folder tag id — so the filter-not-400 leniency, dedupe, string
    guard, and the authority-gated fail-open vocabulary intersection cannot
    drift from the inheritance paths that read these same ids back. See that
    helper's docstring for why filtering (not 400) and failing open (not
    intersecting an unknown vocabulary) are both load-bearing.
    """
    if not isinstance(raw, list):
        return None, "tags must be an array"

    return validate_folder_tag_ids(raw, state), None


def _folder_history_counts(state: DashboardState) -> dict[str, int]:
    """Count on-disk (history) sessions filed in each folder, keyed by folder_id.

    Authoritative per-folder archived-session count computed from the full
    session list, NOT the paginated client history window. The sidebar uses it
    to decide whether an empty folder can be hidden (it has an archived session
    that can revive it) or must be deleted instead (nothing could revive it).
    """
    counts: dict[str, int] = {}
    if not state.conversation_log:
        return counts
    for session in state.conversation_log.list_sessions_indexed():
        fid = session.get("folder_id")
        if fid:
            counts[fid] = counts.get(fid, 0) + 1
    return counts


def archived_folder_counts(state: DashboardState) -> tuple[dict[str, int], bool]:
    """Archived sessions per folder id, and whether the session store was listed in full.

    The folder deletes that keep a folder holding closed chats count them here:
    the person's delete of a folder inside a Bot's home, the empty-folder
    cleanup and an agent's ``if_empty`` delete. Both come from one listing, so a
    zero is judged by the scan that made it: a scan that could not read the
    store, or a transcript in it, leaves an unknown archive, not an empty one,
    as for the cron store. Blocking (a scan of the store), so callers run it
    off the loop.
    """
    log = state.conversation_log
    if not log:
        return {}, True
    rows, complete = log.list_sessions_status()
    return dict(Counter(row["folder_id"] for row in rows if row.get("folder_id"))), complete


def _folders_with_history_counts(state: DashboardState) -> list[dict]:
    """Folders enriched with a computed, non-persisted `history_count` field."""
    counts = _folder_history_counts(state)
    return [{**f, "history_count": counts.get(f["id"], 0)} for f in state._folders]


def chat_folder_subtree_ids(state: DashboardState, folder_id: str) -> frozenset[str]:
    """*folder_id* and every chat folder nested under it, or empty when it is unknown.

    The sidebar is a tree, so a folder holds the chats filed in its sub-folders
    too. An id that names no folder in the tree yields an empty set, never the
    whole tree.
    """
    folders = getattr(state, "_folders", None)
    if not folder_id or not isinstance(folders, list):
        return frozenset()
    rows = [f for f in folders if isinstance(f, dict) and isinstance(f.get("id"), str)]
    if not any(f["id"] == folder_id for f in rows):
        return frozenset()
    return frozenset(
        f["id"] for f in rows if _is_descendant(rows, ancestor_id=folder_id, folder_id=f["id"])
    )


def live_slot_names_in_folders(state: DashboardState, folder_ids: frozenset[str]) -> set[str]:
    """Names of the open chat slots filed in any of *folder_ids*, and their linked sessions.

    A slot whose turns run on a linked session (a scheduled job's ``cron-<id>``
    tab runs on ``cron:<id>``) saves under that key, so it is listed too.

    Reads the live slot table, so it runs on the event loop that mutates it.
    """
    slots = getattr(state, "_slots", None)
    if not folder_ids or not isinstance(slots, dict):
        return set()
    names: set[str] = set()
    for name, slot in list(slots.items()):
        if _slot_home_folder_id(slot) in folder_ids:
            names.add(str(name))
            if linked := getattr(slot, "linked_session_key", ""):
                names.add(linked)
    return names


def folder_search_scope(
    state: DashboardState, folder_id: str, names_of: Callable[[Any], Iterable[str]]
) -> FolderScope:
    """The scope of a session search asked for *folder_id*: it and every folder under it.

    An open tab is judged by the folder it is filed in now, which reaches its
    transcript only on the tab's next save; *names_of* gives every transcript key
    and stem a tab could be reading. An unknown folder gives an empty scope, which
    matches nothing. Reads the live slot table, so it runs on the event loop that
    mutates it.
    """
    return FolderScope.with_open_tabs(
        chat_folder_subtree_ids(state, folder_id),
        list(state._slots.values()),
        names_of,
        _slot_home_folder_id,
    )


def archived_session_names_in_folders(
    state: DashboardState, folder_ids: frozenset[str]
) -> set[str]:
    """Slot names of the on-disk sessions filed in any of *folder_ids*.

    A dashboard transcript is stored as ``dashboard_<slot>`` (stacked prefixes
    from resume round-trips fold to one), so ``ledger_key`` drops the prefix to
    get the slot name an artifact's provenance records. A channel transcript's
    stem is already the folded channel key that provenance compares against, so
    it passes through unchanged. Scans the transcript directory: call it off the
    event loop.
    """
    from kiro_crew.session_ledger import ledger_key

    log = getattr(state, "conversation_log", None)
    if not folder_ids or not log:
        return set()
    names: set[str] = set()
    for session in log.list_sessions_indexed():
        if session.get("folder_id") not in folder_ids:
            continue
        key = ledger_key(str(session.get("key") or ""))
        if key:
            names.add(key)
    return names


def note_folder_filed(state: DashboardState, folder_id: str) -> None:
    """Record a durable folder placement by a person or a committed app chat.

    Occupancy evidence for :func:`arrival_folders.discard_arrival_folders`, whose
    own guard reads LIVE slots: a person files a session into a folder, the tab
    closes, the slot is popped out of that mapping, and the row it points at then
    looks unoccupied to a concurrent import's rollback. That import created the
    row moments earlier, so the rollback would delete a placement an archived
    session still names, leaving a dangling ``folder_id``. This set is what the
    rollback consults instead, and it is written HERE -- past the durable save, so
    a placement that was refused records nothing. App-chat creation records adoption
    after its conversation commits, before the next await or publication. Its rollback
    checks this same evidence under the folder lock.

    Held in memory on *state* rather than stamped on the folder. An arrival row is
    deliberately indistinguishable from a hand-made one, so a flag on the row
    would have to be written for EVERY destination and would leave bookkeeping on
    ordinary folders that a successful import is supposed to leave clean. Memory
    is also the right lifetime: the rollback this protects runs seconds later in
    this same process, and a restart has no in-flight import to roll back. The set
    holds ids, so it is bounded by the number of distinct folders filed into
    rather than by how often they are filed.

    An id is never dropped. Moving the session out again leaves the row spared,
    which errs toward keeping a folder the person can delete themselves over
    deleting one something still points at.

    Attached to *state* lazily, with the same defensive pair the rollback's own
    live-slot read uses, so the attribute costs nothing on a state that never
    files a session anywhere.
    """
    if not folder_id:
        return
    ids = getattr(state, "_folders_filed_into", None)
    if not isinstance(ids, set):
        ids = set()
        setattr(state, "_folders_filed_into", ids)
    ids.add(str(folder_id))


def folder_ids_filed_into(state: DashboardState) -> set[str]:
    """Folder ids a session was durably filed into during this process's life.

    A copy, so a caller reading it inside its own store transaction cannot edit
    the record by accident. Empty when nothing has been filed.
    """
    ids = getattr(state, "_folders_filed_into", None)
    return set(ids) if isinstance(ids, set) else set()


#: The folder field naming the agent session that created it. Present only on a
#: folder an agent's MCP call created and the person has not touched since: a
#: person renaming, moving, restyling or hiding it, filing a session into it, or
#: nesting a folder under it removes the field, and nothing ever puts it back.
#: ``chat_folder_delete`` deletes only a folder that still carries the CALLER's
#: own session key here, so a folder the person made or reused is never removed
#: by an agent. A row from before this field existed has none, and reads as the
#: person's.
CREATED_BY_SESSION = "created_by_session"


def agent_creator_key(state: DashboardState, request: web.Request) -> str:
    """The live session key an agent create is attributed to, or ``""``.

    Only an internal (MCP) request names an agent: the browser never carries
    ``X-Internal-Secret``, so a person's create is never stamped. The key must
    name a live dashboard slot, the same key ``chat_folder_delete`` later sends
    for the same session.
    """
    if request_origin(request, what="folder write", log=logger)[0] == "dashboard":
        return ""
    key = str(request.headers.get("X-Session-Key") or "").strip()
    if not key.startswith("dashboard:"):
        return ""
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict) or key[len("dashboard:") :] not in slots:
        return ""
    return key


async def _unhide_folder(
    state: DashboardState, folder_id: str, *, claim_for_person: bool = False
) -> bool:
    """Clear a folder's `hidden` flag when a session re-engages it.

    Model-B semantics: reviving or moving a session into a folder un-hides it so
    it stays visible until the user hides it again. Persists on change; the
    caller is responsible for pushing the slots update.

    Returns whether the folder EXISTS. Existence is reported from inside the
    store lock, which is the only place it can be checked without a race: a
    caller that validated against ``state._folders`` beforehand and then assigned
    can have the folder deleted in between, and would persist a placement into a
    folder that is gone.

    ``claim_for_person`` is set when the PERSON filed the session: the folder is
    then theirs, so its :data:`CREATED_BY_SESSION` mark is removed in the same
    locked step.
    """
    if not folder_id:
        return True

    def _clear(folders: list[dict[str, Any]]) -> tuple[bool, bool]:
        for f in folders:
            if f["id"] == folder_id:
                claimed = bool(claim_for_person and f.pop(CREATED_BY_SESSION, None))
                if f.get("hidden"):
                    f["hidden"] = False
                    return True, True
                if claimed:
                    return True, True
                # Present and already visible: report no change so the store is
                # not rewritten. This runs on every session move, so a needless
                # write here would be a write per move.
                return False, True
        return False, False

    return await state.mutate_folders(_clear)


# The internal callers this module recognizes on ``X-Internal-Caller`` — the
# shared set, ratcheted in ``test_chat_folder_audit_origin.py`` under this name.
_KNOWN_INTERNAL_CALLERS = KNOWN_INTERNAL_CALLERS


def _audit_origin(request: web.Request) -> tuple[str, str]:
    """SEL ``(source, caller)`` for a folder mutation.

    The rule is :func:`token_auth.request_origin`, shared with the tag routes so
    a new internal caller is classified once. The warning for an unrecognized
    caller is emitted under this module's logger, where the folder audit tests
    listen for it.
    """
    return request_origin(request, what="folder write", log=logger)


def _refuse_unattributable_caller(
    state: DashboardState, request: web.Request
) -> web.Response | None:
    """403 when the caller NAMES a dashboard slot that is gone, else None.

    The rule and its rationale are :func:`token_auth.refuse_unattributable_caller`,
    shared with the tag routes; this wrapper fixes the audit ``operation`` for the
    folder-tree writes and keeps the name the folder routes call.
    """
    return refuse_unattributable_caller(state, request, "chat.folder_write")


def member_slot_write_refused(
    state: DashboardState, request: web.Request, slot: Any, operation: str
) -> web.Response | None:
    """403/404 when a crew-MEMBER caller may not file/tag *slot*, else ``None``.

    The member analogue of the ``_app`` / ``app_owns_transcript`` fence the two
    slot-write handlers (``api_chat_slot_folder`` and
    ``chat_tags.api_chat_slot_tags``) apply to APP callers, and it MUST run
    beside that app fence: a member carries NO app claim, so
    ``effective_request_app`` returns ``""`` for it and the app fence's
    ``if request_app`` guard is falsy -- without this a member would reach the
    handler (the gate admits it) and file or tag ANY session. Shared by both
    handlers so filing and tagging cannot drift on which sessions a member owns.

    A member is recognised by the principal the chat gate stamped on the
    VERIFIED scope (``token_auth.MEMBER_CHAT_PRINCIPAL_KEY``); a non-member
    caller (person, app) makes this a no-op and the app fence beside it decides.
    An admitted member may write ONLY a slot it owns for filing:
    :func:`session_control.member_owns_slot` -- its own session or one it
    created. Anything else is the same indistinguishable 404 the app fence
    returns, so the route is not an existence oracle for sessions the member
    cannot see.
    """
    principal = str(request.get(MEMBER_CHAT_PRINCIPAL_KEY) or "")
    if not principal.startswith("member:"):
        return None
    caller_key = request.headers.get("X-Session-Key", "").strip()
    from kiro_crew.dashboard import session_control as sc

    if sc.member_owns_slot(state, slot, caller_key):
        return None
    sel().log_api_access(
        caller=principal,
        operation=operation,
        outcome="denied",
        source="member_isolation",
        resources=f"slot={getattr(slot, 'key', '')}",
        error="member can only file or tag its own or created sessions",
    )
    return slot_not_found()


def caller_home_slot(state: DashboardState, request: web.Request, principal: str) -> Any:
    """The calling session's OWN slot, when a non-person *principal* may nest from it.

    A conductor running as an app or a crew member often sits in a folder the
    person filed it in. Its workers belong under that folder, so the tree fence
    lets the principal create a child directly under the folder its own calling
    session is filed in (its "home" folder), and nowhere else in the person's
    tree. This returns the slot whose ``folder_id`` names that home, or ``None``.

    The slot must BE the caller's, bound to the same principal, or a caller
    naming someone else's session in ``X-Session-Key`` would borrow that
    session's folder:

    * an app caller: the slot's ``_app`` must be the app itself;
    * a crew member: the chat gate stamped this principal from THIS request's
      verified session key (``MEMBER_CHAT_PRINCIPAL_KEY``), so the key's slot is
      the member's own session.

    The slot object is returned, not its folder id, so the create reads
    ``folder_id`` under the folder-store lock at the moment it decides.
    """
    if not principal:
        return None
    key = str(request.headers.get("X-Session-Key") or "").strip()
    if not key.startswith("dashboard:"):
        return None
    slots = getattr(state, "_slots", None)
    slot = slots.get(key[len("dashboard:") :]) if isinstance(slots, dict) else None
    if slot is None:
        return None
    if principal.startswith("member:"):
        if str(request.get(MEMBER_CHAT_PRINCIPAL_KEY) or "") != principal:
            return None
    elif str(getattr(slot, "_app", "") or "") != principal:
        return None
    return slot


def _slot_home_folder_id(slot: Any) -> str:
    """The folder *slot* is filed in, or ``""`` for none (or no slot)."""
    folder_id = getattr(slot, "folder_id", "") if slot is not None else ""
    return folder_id if isinstance(folder_id, str) else ""


class FolderCreateError(ValueError):
    """A folder could not be created because the request was refused.

    Carries the two halves of the folder API's 400 body: ``str(exc)`` is the
    advisory prose a surface renders, ``code`` the machine-readable id it
    branches on (empty for the refusals the folder API answers without one).
    """

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class FolderOwnershipError(FolderCreateError):
    """Refused because an app tried to nest under a folder it does not own.

    Split from :class:`FolderCreateError` because the folder API answers it
    differently (403 plus a denied SEL entry, not a plain 400), and the
    response shape belongs to the caller — so the caller must be able to tell
    this refusal apart without string-matching the message.
    """

    def __init__(self) -> None:
        super().__init__(
            "cannot create a folder inside one this app does not own",
            "folder_not_owned",
        )


class FolderNameExistsError(FolderCreateError):
    """Refused because the parent already holds a folder of this name.

    Raised only for callers that opt in with ``refuse_duplicate_name`` (an
    agent writing through the internal transport). Split out because the
    folder API answers it with 409, which the MCP path walk reads as "someone
    else made this segment first" and resolves by re-reading the tree, rather
    than as a plain validation 400.
    """

    def __init__(self) -> None:
        super().__init__(
            "a folder with this name already exists under that parent",
            "folder_name_exists",
        )


class FolderCapError(FolderCreateError):
    """Refused because the folder store is at its ceiling.

    Split from :class:`FolderCreateError` for the same reason
    :class:`FolderOwnershipError` is: the folder API answers it differently
    (409, a capacity refusal that clears only when a folder is deleted, so a
    retry cannot help; not a plain 400), and a caller must be able to tell it
    apart without string-matching the message.
    """

    def __init__(self) -> None:
        super().__init__(
            f"folder cap reached ({MAX_CHAT_FOLDERS})",
            "folder_cap_reached",
        )


class FolderMateHomeLockedError(FolderOwnershipError):
    """Refused because the parent sits in a mate's home and the caller is not that mate.

    A subclass of :class:`FolderOwnershipError` so a caller that already treats
    an ownership refusal as a denied security decision (the scaffold audits it
    as one) does the same here; the folder API answers it with its own code.
    """

    def __init__(self) -> None:
        FolderCreateError.__init__(
            self, "this folder belongs to a Bot and is managed for you", "mate_home_locked"
        )


# Named by the path callers import them from: a traceback or a log line renders a raised
# class as ``module.qualname``, so the owner module must not leak into it.
FolderCreateError.__module__ = "kiro_crew.dashboard.chat_folders"
FolderOwnershipError.__module__ = "kiro_crew.dashboard.chat_folders"
FolderNameExistsError.__module__ = "kiro_crew.dashboard.chat_folders"
FolderCapError.__module__ = "kiro_crew.dashboard.chat_folders"
FolderMateHomeLockedError.__module__ = "kiro_crew.dashboard.chat_folders"


async def create_folder_record(
    state: DashboardState,
    *,
    name: str,
    parent_id: str = "",
    project_dir: str = "",
    default_agent: str = "",
    default_destination_crew: str = "",
    default_prompt: object = "",
    chat_expiry_hours: object = None,
    color: str = "",
    icon: str = "",
    request_app: str = "",
    tags: list[str] | None = None,
    steering_dirs: list[str] | None = None,
    unique_project_dir: bool = False,
    require_resolved_project_dir: bool = False,
    project_dir_resolved: bool = False,
    refuse_duplicate_name: bool = False,
    reuse_own_name: bool = False,
    home_slot: Any = None,
    created_by_session: str = "",
    claim_parent_for_person: bool = False,
) -> dict[str, Any]:
    """Validate one folder and append it to the store under the folders lock.

    The single create path, so every caller gets the same path validation,
    ``parent_id`` check, app-ownership isolation and serialized store write.
    The caller keeps the response shape, the audit entry and the slots push.

    ``request_app`` is the calling app's identity (empty for a person), stamped
    as ``owner_app``. Never take it from a request body: a caller that could
    name its own owner could name someone else's (see ``_folder_owner_app``).

    ``tags`` is shape-checked by the caller; the vocabulary intersection runs
    here under ``tags_write_lock``, so a tag deleted between the check and this
    write is not persisted (the deletion's strip pass cannot see this folder
    yet). ``tags`` and ``icon`` are stored only when non-empty, like ``color``;
    an absent icon never triggers generation.

    Returns:
        The created folder, exactly as it was appended to the store.

    ``unique_project_dir`` and ``refuse_duplicate_name`` run their check inside
    the locked append, so two racing creators cannot both persist. Names compare
    trimmed and case-folded, as the MCP path walk does; a name collision with a
    folder the caller's own principal owns returns that folder with
    ``"reused": True``. Both are off by default because a person may hold two
    folders on one directory or with one name. ``reuse_own_name`` returns, the same
    way, the first folder under ``parent_id`` that ``request_app`` owns with this name,
    and appends one only when there is none; other principals' folders are ignored.

    ``require_resolved_project_dir`` refuses a ``project_dir`` that resolves
    elsewhere than named (``folder_project_dir_moved``): for the scaffold, a moved
    resolution means a component was swapped (often for a symlink) after its scan.
    It implies ``project_dir_resolved``, which marks a ``project_dir`` the gateway
    resolved itself or stored earlier: it is checked again without the Windows
    network-share refusal a typed or sent value gets (a mapped drive resolves to
    its share).

    ``home_slot`` (see :func:`caller_home_slot`) lets a non-person principal nest
    under the folder its own session is filed in; its ``folder_id`` is read under
    the lock. ``created_by_session`` is stored as :data:`CREATED_BY_SESSION` on a
    NEW folder only. ``claim_parent_for_person`` removes the parent's mark under
    the same lock as the append.

    Raises:
        FolderCreateError: if the folder was refused (unusable name, missing
            parent, unusable ``project_dir``, unknown color, non-emoji
            ``icon``, an unusable ``default_prompt`` or ``chat_expiry_hours``,
            or a ``unique_project_dir`` collision).
        FolderOwnershipError: if an app tried to nest under a folder it does
            not own.
        FolderMateHomeLockedError: if the parent is a mate's home folder, or
            inside one, and ``request_app`` is not that mate.
        FolderNameExistsError: if ``refuse_duplicate_name`` is set and the
            parent already holds a folder of this name.
    """

    # Function-local: ``mate_folders`` imports this module for the folder cap.
    from kiro_crew.dashboard.mate_folders import refuses_write_into

    name = name.strip()[:100]
    if not name:
        raise FolderCreateError("name required")
    if parent_id and not any(f["id"] == parent_id for f in state._folders):
        raise FolderCreateError("parent folder not found")
    requested_dir = project_dir.strip()
    # Off-loop: realpath + isdir + the sensitive-path scan touch the filesystem,
    # and the scaffold calls this once per folder in a loop, so a slow or
    # network-mounted directory would otherwise stall every other request.
    resolved = require_resolved_project_dir or project_dir_resolved
    validate = _resolve_project_dir if resolved else _validate_project_dir
    project_dir, err = await asyncio.to_thread(validate, requested_dir)
    if err:
        raise FolderCreateError(err)
    if require_resolved_project_dir and project_dir != requested_dir:
        # The caller vouched its path was already canonical, so a resolution
        # that lands elsewhere means the directory on disk is not the one
        # the caller confirmed — refuse rather than persist the substitute.
        raise FolderCreateError(
            "That directory was moved or replaced after the scan — re-scan and retry",
            "folder_project_dir_moved",
        )
    if project_dir:
        # Off-loop: the shared scan primes runtime paths on first use.
        conflict = await asyncio.to_thread(_folder_project_overlap_denied, project_dir)
        if conflict is not None:
            raise FolderCreateError(conflict, "workspace_overlaps_data_home")
    color = color.strip().lower()
    if color and not _is_valid_folder_color(color):
        # `code` is the contract, `error` is advisory prose (RFC 9457 3.1.3) —
        # the dashboard renders `error` verbatim into a localized UI, so a new
        # error response without an id is untranslatable by construction.
        raise FolderCreateError("color must be one of the folder palette values", "color_invalid")
    icon = icon.strip()
    if icon and not _is_single_emoji(icon):
        # Same contract shape as ``color``: a stored icon is always a single
        # grapheme-exact emoji, whichever caller created the folder.
        raise FolderCreateError("icon must be a single emoji", "icon_invalid")
    default_prompt = clean_folder_default_prompt(default_prompt)
    chat_expiry_hours = clean_folder_chat_expiry_hours(chat_expiry_hours)
    # Off-loop like project_dir: each entry's realpath + isdir + sensitive-path
    # scan touches the filesystem, and the scaffold calls this once per folder.
    resolved_steering: list[str] = []
    if steering_dirs:
        resolved_steering, steering_err = await asyncio.to_thread(
            _validate_steering_dirs, steering_dirs
        )
        if steering_err:
            raise FolderCreateError(steering_err, "steering_dirs_invalid")
    folder: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "order": next_folder_order(state._folders),
        "collapsed": False,
        "hidden": False,
        "parent_id": parent_id,
        "project_dir": project_dir,
        "default_agent": default_agent,
        "default_destination_crew": clean_crew_ref(default_destination_crew),
        # Epoch seconds, a JSON number, so the sidebar and the MCP tree read it
        # with the same rule they read ``order`` by. It is what the sidebar's
        # ``created`` folder sort orders on; a row from before this key existed
        # has none and sorts as older than every stamped row.
        "created_at": time.time(),
    }
    if color:
        folder["color"] = color
    if icon:
        folder["icon"] = icon
    if default_prompt:
        folder["default_prompt"] = default_prompt
    if chat_expiry_hours:
        folder["chat_expiry_hours"] = chat_expiry_hours
    if resolved_steering:
        # Omitted when empty, like ``color``/``tags``: "absent means none" stays
        # the single on-disk representation.
        folder["steering_dirs"] = resolved_steering
    if request_app:
        folder["owner_app"] = request_app
    if created_by_session:
        folder[CREATED_BY_SESSION] = created_by_session

    reused: list[dict[str, Any]] = []

    def _append(folders: list[dict[str, Any]]) -> tuple[bool, str]:
        # Re-check the parent under the lock. Its existence was validated before
        # the lock was taken, so a concurrent delete of that parent would
        # otherwise land this folder with a dangling parent_id — the same
        # pre-lock/post-lock gap the reparent path re-tests.
        parent = next((f for f in folders if f["id"] == parent_id), None) if parent_id else None
        if parent_id and parent is None:
            return False, "parent_not_found"
        # A mate's home and its subtree take folders from that mate only. Decided
        # under the lock, where the parent's place in the tree is current.
        if parent is not None and refuses_write_into(folders, parent_id, request_app):
            return False, "mate_home_locked"
        # Before the ceiling: a folder the caller already has costs no new row. Under
        # the lock, so two callers naming the same absent folder make it once.
        if reuse_own_name:
            folded = name.casefold()
            own = next(
                (
                    f
                    for f in folders
                    if str(f.get("parent_id") or "") == parent_id
                    and _folder_owner_app(f) == request_app
                    and str(f.get("name") or "").strip().casefold() == folded
                ),
                None,
            )
            if own is not None:
                reused.append(dict(own, reused=True))
                return False, "reused"
        # The ceiling is tested here, under the lock, for the same reason the parent
        # is re-checked here: `len(folders)` is only authoritative while the lock is
        # held, so a pre-lock test lets concurrent creators each pass a cap that is
        # already full.
        if len(folders) >= MAX_CHAT_FOLDERS:
            return False, "folder_cap_reached"
        # Nesting into a folder writes to THAT folder's child list, so an app may
        # only nest under one of its own. The top level is not a folder row and
        # so has no owner to violate — that is where an app's own tree starts.
        # Decided here rather than pre-lock because a reparent racing this
        # request can change who the parent belongs to.
        if (
            request_app
            and parent is not None
            and _folder_owner_app(parent) != request_app
            and parent_id != _slot_home_folder_id(home_slot)
        ):
            return False, "forbidden_parent"
        # Under the lock, not pre-lock: a pre-lock read is exactly the
        # check-then-act gap that lets two concurrent creators both see the
        # directory unclaimed.
        if (
            unique_project_dir
            and project_dir
            and any(str(f.get("project_dir") or "") == project_dir for f in folders)
        ):
            return False, "project_dir_exists"
        # Under the lock for the same check-then-act reason: two agents walking
        # the same path each read a tree without the segment, and only this
        # test, taken while the store is held, sees the other's append.
        if refuse_duplicate_name:
            folded = name.casefold()
            twins = [
                f
                for f in folders
                if str(f.get("parent_id") or "") == parent_id
                and str(f.get("name") or "").strip().casefold() == folded
            ]
            if len(twins) == 1 and _folder_owner_app(twins[0]) == request_app:
                reused.append(dict(twins[0], reused=True))
                return False, "reused"
            if twins:
                return False, "name_exists"
        folder["order"] = next_folder_order(folders)  # recount under the lock
        if claim_parent_for_person and parent is not None:
            parent.pop(CREATED_BY_SESSION, None)
        folders.append(folder)
        return True, ""

    if tags:
        async with tags_write_lock(state):
            refreshed, _ = _validate_folder_tags(state, tags)
            if refreshed:
                folder["tags"] = refreshed
            create_err = await state.mutate_folders(_append)
    else:
        create_err = await state.mutate_folders(_append)
    if create_err == "folder_cap_reached":
        raise FolderCapError()
    if create_err == "parent_not_found":
        # The parent was deleted while this request waited for the lock.
        raise FolderCreateError("parent folder not found", "folder_parent_not_found")
    if create_err == "mate_home_locked":
        raise FolderMateHomeLockedError()
    if create_err == "forbidden_parent":
        raise FolderOwnershipError()
    if create_err == "project_dir_exists":
        raise FolderCreateError(
            "a folder for this directory already exists", "folder_project_dir_exists"
        )
    if create_err == "name_exists":
        raise FolderNameExistsError()
    if create_err == "reused":
        return reused[0]
    return folder


async def _folders_moved_onto_a_crewmate(
    state: DashboardState, cfg: KiroCrewConfig, shown_by: dict[str, list[str]]
) -> list[str]:
    """``name (label)`` of each folder the label rewrite may have moved off a custom agent.

    Its Default agent is a crewmate's key whose label is that crewmate's alone and not
    itself a key, which is exactly what the rewrite turned into that key, and the label
    is a custom agent the folder picker offers in the folder's project (its own
    ``project_dir`` or the nearest ancestor's), so the folder may have held that custom
    agent before the rewrite.
    """

    def _candidates(folders: list[dict[str, Any]]) -> tuple[bool, list[tuple[str, str, str]]]:
        found = []
        for folder in folders:
            key = str(folder.get("default_agent") or "")
            agent = cfg.agents.get(key)
            label = agent.display_name if agent else ""
            if label and shown_by.get(label) == [key]:
                project = folder_project_dir(folders, str(folder.get("id") or "")) or ""
                found.append((str(folder.get("name") or ""), label, project))
        return False, found

    # Through the write path, which re-reads a store whose boot load failed or refuses,
    # so an unread store never marks the check done.
    candidates = await state.mutate_folders(_candidates)
    if not candidates:
        return []

    def _offered() -> dict[str, set[str]]:
        projects = {project for _, _, project in candidates}
        return {
            p: {a.name for a in agent_catalog._templates(Path(p) if p else None)} for p in projects
        }

    offered = await asyncio.get_running_loop().run_in_executor(discovery_executor(), _offered)
    return [f"{name} ({label})" for name, label, project in candidates if label in offered[project]]


async def migrate_folder_member_labels(state: DashboardState, cfg: KiroCrewConfig) -> None:
    """Name, in one notice, each folder whose Default agent holds a crewmate's label.

    The folder picker once listed crewmates by key, so a person who knew a crewmate
    by its label saved the label, and the create route binds a label as a template,
    without the crewmate's model, workspace or memory. The picker now saves that same
    label for a same-named custom agent's row, so the stored value cannot say which
    was meant: it is left as saved, and the notice asks the person to pick the
    crewmate where that was meant. A label that is itself a key, or that two
    crewmates share, is not named.

    A home that already holds :data:`FOLDER_MEMBER_LABELS_MARKER` may have run a
    build that rewrote each such label to the crewmate's key, which moved a folder
    set to a same-named custom agent onto the crewmate. There the notice instead
    names each folder :func:`_folders_moved_onto_a_crewmate` finds and asks the
    person to pick the custom agent again where that was meant. Nothing is rewritten.

    Runs once per data home (:data:`FOLDER_MEMBER_KEYS_CHECKED_MARKER`). A config
    whose crewmates could not be read, a notice call that raises, a notice whose
    write fails, or a failed marker write leaves the marker unwritten, so the next
    start tries again. Never raises.
    """
    marker = config_dir() / FOLDER_MEMBER_LABELS_MARKER
    checked = config_dir() / FOLDER_MEMBER_KEYS_CHECKED_MARKER
    try:
        if {DEGRADED_WHOLE_CONFIG, "agents"} & cfg.degraded_sections:
            return
        if await asyncio.to_thread(checked.exists):
            return
        rewritten = await asyncio.to_thread(marker.exists)
        shown_by: dict[str, list[str]] = {}
        for key, agent in cfg.agents.items():
            if agent.display_name and agent.display_name not in cfg.agents:
                shown_by.setdefault(agent.display_name, []).append(key)

        def _named(folders: list[dict[str, Any]]) -> tuple[bool, list[str]]:
            named = []
            for folder in folders:
                label = str(folder.get("default_agent") or "")
                if len(shown_by.get(label, [])) == 1:
                    named.append(f"{folder.get('name') or ''} ({label})")
            return False, named

        if rewritten:
            named = await _folders_moved_onto_a_crewmate(state, cfg, shown_by)
        else:
            named = await state.mutate_folders(_named)
        if named:
            folders = ", ".join(named)
            if rewritten:
                note_id = "folder_agent_key"
                body = (
                    f"An earlier update may have moved these folders from a custom agent onto "
                    f"the bot of the same name, so new chats there run on that bot: {folders}. "
                    "If you meant the custom agent, pick it again as the Default agent in the "
                    "folder's settings."
                )
            else:
                note_id = "folder_agent_label"
                body = (
                    f"These folders' Default agent has a bot's name, but new chats there do not "
                    f"run on that bot: {folders}. To use the bot, pick it as the Default agent in "
                    "the folder's settings."
                )
            state.notify(
                "agent",
                "Check a folder's Default agent",
                body,
                i18n={"id": note_id, "params": {"folders": folders}},
            )
            # Read before any await: a later note replaces the state-wide future.
            persisted = state.last_notification_persist
            if persisted is not None and not await persisted:
                logger.warning(
                    "folder Default agent notice was not stored; it runs again next start"
                )
                return
        if not rewritten:
            await asyncio.to_thread(marker.touch, mode=OWNER_ONLY_FILE_MODE)
        await asyncio.to_thread(checked.touch, mode=OWNER_ONLY_FILE_MODE)
    except Exception:
        logger.warning(
            "folder Default agent migration failed; it runs again next start", exc_info=True
        )


def _caller_reaches_a_channel(request: web.Request, caller_key: str) -> bool:
    """Whether a channel can deliver turns into the session behind *caller_key*.

    The mirror and Slack-thread reading is the work-ledger gate's own
    ``_reaches_a_channel``, called rather than re-composed, so both gates
    resolve the caller's slot the same way and give one answer per session.
    It fails closed on an unreadable store.

    Two clauses sit on top of it, because the ledger reaches them elsewhere:
    a ``channel:`` key (an agent spawned for a channel thread, which
    ``is_channel_session_key`` does not name) and a channel-born slot
    (``session_control._channel_link_of``). The ledger's entry gate covers a
    channel-born caller through ``caller_admission_with_route``; this endpoint has no
    such gate, so it reads the slot's link here, on the slot found by the
    ledger's normalisation of the key (``session_ledger.ledger_key``).
    """
    # Imported here: session_control (and the handlers that import it) import
    # this module at load.
    from kiro_crew import session_ledger
    from kiro_crew.dashboard import session_control
    from kiro_crew.dashboard.handlers.work_ledger import _reaches_a_channel

    sk = (caller_key or "").strip()
    if not sk:
        return False
    if sk.startswith("channel:") or is_channel_session_key(sk):
        return True
    if _reaches_a_channel(request, sk):
        return True
    state: DashboardState = request.app["state"]
    key = session_ledger.ledger_key(sk)
    for candidate in (sk, key, f"dashboard_{key}"):
        slot = state.get_slot(candidate)
        if slot is not None and session_control._channel_link_of(slot):
            return True
    return False


def _agent_in_channel_reachable_session(request: web.Request) -> bool:
    """A conversation resumed from a channel keeps the session's dashboard: key."""
    return _audit_origin(request)[0] != "dashboard" and _caller_reaches_a_channel(
        request, request.headers.get("X-Session-Key", "").strip()
    )


def refuse_channel_reachable_agent(
    request: web.Request, operation: str, resources: str = ""
) -> web.Response | None:
    """The 403 for an agent reshaping the person's sidebar from a session a channel can
    drive, or ``None``. The person's browser is never refused."""
    if not _agent_in_channel_reachable_session(request):
        return None
    return channel_reachable_refusal(
        request, operation, resources, caller=_audit_origin(request)[1]
    )


def channel_reachable_refusal(
    request: web.Request, operation: str, resources: str = "", *, caller: str
) -> web.Response:
    """The ``channel_reachable_caller`` 403 and its ``channel_containment`` denial row,
    named for *caller*, for an agent already found in a session a channel can drive."""
    sel().log_api_access(
        caller=caller,
        operation=operation,
        outcome="denied",
        source="channel_containment",
        resources=resources,
        error="agent sidebar write from a session a channel can drive",
    )
    return web.json_response(
        {
            "error": (
                "this session can receive turns from a channel conversation, so an "
                "agent cannot change the person's sidebar from it"
            ),
            "code": "channel_reachable_caller",
        },
        status=403,
    )
