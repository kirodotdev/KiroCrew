"""Fork session — copy messages into a new tab."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import web

from kiro_crew.chat_attachments import attachments_dir, persist_source_attachments
from kiro_crew.config.loader import KiroCrewConfig, resolve_agent_identity
from kiro_crew.dashboard import approval_news, late_results, transcript_snapshot
from kiro_crew.dashboard.chat_folders import _unhide_folder
from kiro_crew.dashboard.chat_fork_conductor import conductor_root_fork_template
from kiro_crew.dashboard.chat_fork_memory_mode import fork_child_memory_mode
from kiro_crew.dashboard.chat_fork_pins import carry_pins
from kiro_crew.dashboard.chat_fork_worktree import worktree_maker, worktree_refusal
from kiro_crew.dashboard.chat_persistence import (
    DeleteWitness,
    _coerce_requested_mode,
    save_slot_off_loop,
    session_delete_witness,
)
from kiro_crew.dashboard.chat_regenerate import opens_turn_without_person
from kiro_crew.dashboard.chat_title import (
    _TITLE_ORIGIN_AUTO,
    _TITLE_ORIGIN_USER,
    FORK_TITLE_MARKER,
    _counts_as_user_turn,
)
from kiro_crew.dashboard.chat_utils import (
    _sync_dashboard_slots,
    drained_to_thread,
    effective_session_key,
    history_corpus_unreadable,
    slot_history_key,
)
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_FACE_META_KEY
from kiro_crew.dashboard.handlers._shared import cron_slot_creator, is_cron_creator
from kiro_crew.dashboard.handlers.memory import _store_unavailable_response
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.dashboard.mate_folders import inherited_folder
from kiro_crew.dashboard.relay_archive import is_relay_archive
from kiro_crew.dashboard.slot_buffers import (
    MAX_FORK_PARENT_KEY_CHARS,
    bounded_transcript_created_at,
)
from kiro_crew.dashboard.slot_ownership import deny_app_slot_access, slot_not_found
from kiro_crew.dashboard.slot_persistence.metadata_values import (
    fork_direction,
    fork_point_text,
)
from kiro_crew.dashboard.state import (
    _MAX_SLOT_MESSAGES,
    _TRANSIENT_ROLES,
    MAX_LIVE_SLOTS,
    VALID_MEMORY_MODES,
    DashboardState,
    _safe_folder_tree,
    request_slot_origin,
    row_mid,
)
from kiro_crew.dashboard.token_auth_callers import folder_principal
from kiro_crew.dashboard.transcript_snapshot import (
    FORK,
    SlotView,
    SnapshotUnstable,
    read_consistent_transcript,
)
from kiro_crew.history import carry_provenance
from kiro_crew.history_projection import drop_persisted_tail_prefix as _drop_persisted_tail_prefix
from kiro_crew.preview_text import hidden_invisible_assistant_row
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.session_directive import SECTION_MARKER_ROLE, default_row_cls

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

# Fork direction: "head" copies messages up to and including the fork point
# (the default); "tail" copies only the messages after it.
_FORK_DIRECTION_HEAD = "head"
_FORK_DIRECTION_TAIL = "tail"
_FORK_DIRECTIONS = (_FORK_DIRECTION_HEAD, _FORK_DIRECTION_TAIL)
_MAX_MESSAGE_ID_CHARS = 256


def message_id_refusal(at_message_id: object) -> web.Response | None:
    """The 400 for a present ``at_message_id`` that cannot be a row's ``meta.mid``."""
    if at_message_id is None or (
        isinstance(at_message_id, str)
        and at_message_id.strip()
        and len(at_message_id) <= _MAX_MESSAGE_ID_CHARS
    ):
        return None
    return web.json_response(
        {
            "error": (
                "at_message_id must be a non-empty string of at most "
                f"{_MAX_MESSAGE_ID_CHARS} characters"
            ),
            "code": "invalid_field_type",
        },
        status=400,
    )


# Roles a fork COPIES. Wider than the visible index space above on purpose: a
# section marker is a boundary between turns, so dropping it moves the boundary.
_FORKED_ROLES = ("user", "assistant", SECTION_MARKER_ROLE)


def drop_persisted_tail_prefix(full_disk: list[dict], tail: list[dict]) -> list[dict]:
    """Re-exported from ``history_projection`` (defined in ``history_projection_contract``,
    which owns the identity rule).

    Kept importable from here because this module was its first consumer and is
    where callers and tests reach for it.
    """
    return _drop_persisted_tail_prefix(full_disk, tail)


def _fork_copies(row: dict) -> bool:
    """Whether an ordinary fork copies *row*: a message, or a row that opened a turn."""
    return row.get("role") in ("user", "assistant") or opens_turn_without_person(row)


def _fork_execution_context(
    session_key: str,
    agent: str,
    recorded_store: str,
    memory_mode: str,
    agent_kind: str,
):
    """Capture the parent's execution without opening learned memory."""
    from kiro_crew.execution_context import (
        ExecutionContext,
        MemoryStoreRef,
        read_session_execution,
        resolve_member_execution,
    )
    from kiro_crew.memory_stores import UnknownMemoryStore, require_memory_store

    execution = read_session_execution(session_key)
    if execution is None:
        cfg = KiroCrewConfig.load()
        store = require_memory_store(
            recorded_store or "default", config=cfg, require_directory=False
        )
        if getattr(cfg.memory_stores.get(store), "memory_version", 1) == 2:
            raise UnknownMemoryStore("The fork source's execution identity is unavailable")
        # Record the identity the parent's own turns resolve to with no carrier
        # (``resolve_session_agent_bindings``): a ``config.agents`` alias on a
        # slot not stamped ``template`` runs as that crewmate, with its
        # template, workspace and model pin, so the child gets the same
        # member-kind record the owner's create writes. Stamping the alias as a
        # template id instead made the child ask the backend for an agent
        # called ``default``, which does not exist. Any other name is already a
        # template (possibly one only the parent's project declares) and is
        # kept verbatim. The loader's resolver makes the alias-or-template
        # call, so the fork and the parent's own turns share one rule. Those
        # turns first map a stored skill-view name back to the agent it was
        # built from, so the fork does too before asking whether it is an alias.
        from kiro_crew.session_agent_selection import _source_of_view

        agent = _source_of_view(agent)
        alias = resolve_agent_identity(cfg, agent, selection_kind=agent_kind)[0]
        if alias:
            execution = resolve_member_execution(cfg, alias, validate_memory_files=False)
            # The V2 refusal above covers the RECORDED store only. A parent
            # with no recorded store whose crewmate holds private V2 memory
            # has no carrier to prove it ran on that store, so it is refused
            # the same way rather than bound to the crewmate's memory.
            resolved = cfg.memory_stores.get(execution.store.store_id)
            if getattr(resolved, "memory_version", 1) == 2:
                raise UnknownMemoryStore("The fork source's execution identity is unavailable")
        else:
            execution = ExecutionContext(
                None, MemoryStoreRef(store), "template", agent or "kirocrew"
            )
    if recorded_store and (recorded_store or "default") != execution.store.store_id:
        raise UnknownMemoryStore("The fork source's recorded memory binding has changed")
    return execution.with_mode(memory_mode)


def _bind_fork_execution(
    source,
    child_key: str,
    execution,
    promote: bool = False,
    to_template: str = "",
    memory_mode: str = "",
) -> None:
    from kiro_crew.execution_context import bind_session_execution, source_vouch_agrees
    from kiro_crew.memory_stores import UnknownMemoryStore

    if _fork_execution_context(*source) != execution:
        raise UnknownMemoryStore("The fork source's execution changed")
    if to_template:  # A conductor mode root's fork: chat_fork_conductor.
        execution = execution.with_template(to_template, to_template)
    # The child's identity is copied from the source's own record, which the
    # source can write, so the fork never vouches on that record's word. It
    # carries own-store authority only when the gateway already vouches the source
    # for the same member and store; otherwise a fork of a member conversation
    # could never open a worker on its own memory.
    # A promotion binds the child as persistent, so its metadata reads back as a
    # regular session. It changes only the memory mode, never the member or store
    # the vouch compares, and so does a fork asked to be more private (``with_mode``).
    if promote:
        execution = execution.promoted_to_persistent()
    elif memory_mode:
        execution = execution.with_mode(memory_mode)
    bind_session_execution(child_key, execution, vouch=source_vouch_agrees(source[0], execution))


def _forget_fork_child_binding(child_key: str) -> None:
    """Withdraw what the memory bind published for a fork child that failed.

    The bind writes the live execution carrier and, for a persistent child, the
    identity fields of a transcript record that holds no message yet. The child
    key is freshly minted, so a record with no message row is the bind's own and
    goes with the child. A record that holds messages is left alone. File IO, so
    callers run it off the loop.

    Best-effort: the caller is already answering a failure, and its structured
    response and audit record must still go out if this cleanup raises too.
    """
    from kiro_crew.execution_context import clear_session_execution
    from kiro_crew.history import ConversationLog

    clear_session_execution(child_key)
    try:
        # The same log the bind wrote through (``bind_session_execution``).
        log = ConversationLog()
        if log.has_log(child_key) and not log.has_messages(child_key):
            log.delete_session(child_key)
    except Exception:
        logger.warning(
            "chat_fork: removing the failed fork child's record for %s raised",
            child_key,
            exc_info=True,
        )


def _own_stored_pictures(
    log: ConversationLog, key: str, source_key: str, texts: list[str]
) -> list[str]:
    """*texts* with each picture its source stored copied into *key*'s own folder.

    A channel picture a copied user row names sits in the attachments folder of
    the transcript the row came from: the source's own, or another file of its
    chain. Each of those transcripts' delete purges its folder, and a fork
    outlives its source. The birth save copies only the other rows' pictures.
    Under *key*'s lock, which ``delete_session`` reclaims attachments under, and
    nothing is stored while a delete of *key* is in flight. File IO, so callers
    run it off the loop.
    """
    path = log._path(key)
    # A chain file this missed would lose its pictures, so no saved tab id decides it.
    log._read_projection.forget_saved_tab_ids()
    sources = [log._path(k) for k in {source_key, *log.chained_keys(source_key)}]
    source_dirs = [attachments_dir(p.parent, p.stem) for p in sources]
    with log._locked(key):
        if log.delete_in_flight(key):
            return texts
        return [
            persist_source_attachments(
                t, sessions_dir=path.parent, stem=path.stem, source_dirs=source_dirs
            )
            for t in texts
        ]


async def _withdraw_fork_child(
    state: DashboardState, new_slot: "_ChatSlot", *, announced: bool
) -> None:
    """Undo a fork child whose fork is answered with a failure.

    One rollback for every failure path (bind, shape, stamp, the destination
    save, a source deleted during that save), so none of them can leave a
    memory identity under a key that the live slot table does not list. The slot
    and its restricted key leave synchronously, before any await, so nothing on
    the loop sees the child half withdrawn. ``announced`` is true once the mint
    block has exited and its flush listed the child; the withdrawal is then
    pushed too, or other sidebars keep the row until the next frame. Never
    raises, so the caller's response and audit always run.
    """
    from kiro_crew.members import note_session_backend_pick

    child_key = effective_session_key(new_slot)
    state._slots.pop(new_slot.key, None)
    state._restricted_keys.discard(child_key)
    # The harness pick the shape published for the child goes with it.
    note_session_backend_pick(new_slot.key, "")
    if announced:
        state.push_slots_update()
    try:
        await drained_to_thread(_forget_fork_child_binding, child_key)
    except Exception:
        # ``clear_session_execution`` raised, or the worker hand-off failed.
        logger.warning(
            "chat_fork: withdrawing the failed fork child %s raised",
            new_slot.key,
            exc_info=True,
        )


#: SEL operation name the human fork route records under. The session-control
#: route passes its own so the two entry points stay distinguishable in the audit.
FORK_AUDIT_OPERATION = "chat.slot_fork"


@dataclass(frozen=True)
class ForkSource:
    """A fork parent with its memory identity frozen at the moment it was checked.

    ``identity`` is the seven-tuple :func:`fork_slot` re-compares the live slot
    against before binding and again before copying, so a parent whose agent,
    store, mode or WORKSPACE moved under the fork is refused rather than copied.
    Workspace is in the tuple because the child is born in ``slot.workspace``
    read live: an agent caller's containment check (``authorize_target``) ran
    against the workspace the source had at the time, and a concurrent owner
    switch of the source (``api_chat_slot_workspace``) would otherwise carry the
    transcript into a workspace that check never admitted. The slot's
    ``agent_kind`` closes it because a parent with no execution record forks to
    the crewmate or the template that stamp selects.
    """

    slot: "_ChatSlot"
    execution: Any
    identity: tuple[str, str, str, str, str, str, str]


class _ForkRefused(Exception):
    """Carries a finished refusal out of a snapshot callable to :func:`fork_slot`.

    The snapshot propagates whatever its callables raise, so a refusal decided
    inside one -- with the code clients match on -- reaches the handler unchanged
    and is returned there like every other refusal in this module.
    """

    def __init__(self, response: web.Response) -> None:
        super().__init__(response.status)
        self.response = response


def _source_refusal(witness: DeleteWitness) -> tuple[str, web.Response]:
    """The log cause and the 409 for a source the fork must not copy.

    An UNVERIFIABLE read refuses too, but it proves no delete, so it says the check
    failed and can be retried. The code stays ``fork_source_deleted`` for both
    because clients match on it.
    """
    if witness is DeleteWitness.DELETED:
        cause, error = "was permanently deleted", "the source session was permanently deleted"
    else:
        cause, error = (
            "could not be checked",
            "the source session could not be checked; retry the fork",
        )
    return cause, web.json_response({"error": error, "code": "fork_source_deleted"}, status=409)


@dataclass(frozen=True)
class ForkResult:
    """What :func:`fork_slot` hands back once the child is persisted and acknowledged."""

    slot: "_ChatSlot"
    messages: int
    direction: str
    openers_omitted: int


async def resolve_fork_source(
    slot: "_ChatSlot", *, audit_caller: str, audit_operation: str = FORK_AUDIT_OPERATION
) -> "ForkSource | web.Response":
    """Freeze the source's memory identity before anything else is read.

    The first half of a fork, split from :func:`fork_slot` so the human route
    keeps its refusal precedence (a source refused here is refused before the
    request body is even parsed) and the session-control route can run the same
    check without a request. A refusal is returned as the finished response,
    which is the shape every refusal in this module has; callers that are not
    HTTP handlers translate it (``session_control.fork_session``).
    """
    # A relay archive -- a slot bound to a peer crew (``executor == "remote"``)
    # -- is READ-ONLY: there is no relay to run its turns on, and every send /
    # turn-restarting path refuses it (see ``relay_archive``). Forking must
    # refuse it too: ``fork_slot`` builds the child with ``get_or_create_slot``,
    # which does not carry ``executor`` / ``instance_id`` / ``remote_slot``, so
    # the child would be born LOCAL and runnable -- and then run the peer crew's
    # agent on THIS machine, failing with ``agent "<peer default>" not found``
    # because that agent is not configured here. Refuse the fork for the same
    # reason the run paths do, with the same code, so the user is told to open
    # the crew's own session instead. Earliest check and fail closed: a
    # half-written binding is an archive too (``is_relay_archive`` keys on
    # ``executor`` alone), and must never be laundered into a local run through
    # a copy.
    if is_relay_archive(slot):
        sel().log_api_access(
            caller=audit_caller,
            operation=audit_operation,
            outcome="denied",
            source="dashboard",
            resources=f"slot={slot.key},executor={getattr(slot, 'executor', '')!r}",
            error="source slot is a read-only relay archive",
        )
        # Literal body (not ``RELAY_ARCHIVE_ERROR`` / ``RELAY_ARCHIVE_CODE``): the
        # error-code contract scanner reads only a string-literal ``code``, and
        # every refusal in this module is a literal for that reason. The literals
        # mirror ``relay_archive`` and ``test_relay_archive`` asserts they match
        # ``RELAY_ARCHIVE_CODE`` so the two cannot drift apart.
        return web.json_response(
            {
                "error": (
                    "this chat ran on a remote crew and is read-only now; "
                    "open the crew's own session to keep going"
                ),
                "code": "relay_archive_read_only",
            },
            status=409,
        )
    # The child inherits the parent's mode, so the parent's value is what the
    # slot constructor validates against ``VALID_MEMORY_MODES``. The API checks
    # the field on the way in, but rehydration copies the transcript header's
    # ``memory_mode`` onto the slot as written, so a hand-edited or partially
    # written header can leave an unrecognised value on a live parent. That
    # value is refused HERE, with a code and before any child exists, rather
    # than raising out of ``_ChatSlot.__init__`` as a 500. Fail closed: a mode
    # this code cannot read is a memory boundary it cannot honour.
    inherited_memory_mode = slot.memory_mode
    if inherited_memory_mode not in VALID_MEMORY_MODES:
        sel().log_api_access(
            caller=audit_caller,
            operation=audit_operation,
            outcome="denied",
            source="dashboard",
            resources=f"slot={slot.key},memory_mode={inherited_memory_mode!r}",
            error="source slot memory_mode is not a recognised mode",
        )
        return web.json_response(
            {
                "error": "the source session's memory mode is not recognised",
                "code": "fork_source_memory_mode_invalid",
            },
            status=409,
        )

    source_memory_identity = (
        effective_session_key(slot),
        slot.agent,
        slot.memory_store,
        slot.memory_mode,
        slot_history_key(slot),
        str(getattr(slot, "workspace", "default") or "default"),
        str(getattr(slot, "agent_kind", "") or ""),
    )

    try:
        inherited_execution = await asyncio.to_thread(
            _fork_execution_context, *source_memory_identity[:4], source_memory_identity[6]
        )
    except (OSError, ValueError) as exc:
        return _store_unavailable_response(source_memory_identity[2], exc)
    return ForkSource(slot=slot, execution=inherited_execution, identity=source_memory_identity)


def _inherit_pin(parent: "_ChatSlot") -> "Callable[[_ChatSlot], None]":
    """Return a ``fork_slot`` stamp that copies *parent*'s sidebar pin."""

    def _stamp(child: "_ChatSlot") -> None:
        child.pinned = bool(parent.pinned)

    return _stamp


def _with_forker(
    stamp: "Callable[[_ChatSlot], None] | None", request: web.Request
) -> "Callable[[_ChatSlot], None]":
    """Record who forked, as ``slot_create`` records who opened a chat. The copied user
    rows would else leave the child with no creator for good (``stamp_creator_if_fresh``)."""
    from kiro_crew.shared_crew.attribution import stamp_creator
    from kiro_crew.shared_crew.identity import actor_of

    def _stamp(child: "_ChatSlot") -> None:
        if stamp is not None:
            stamp(child)
        stamp_creator(child, actor_of(request))

    return _stamp


def _with_cron_creator(
    stamp: "Callable[[_ChatSlot], None] | None", cron_creator: str
) -> "Callable[[_ChatSlot], None] | None":
    """Add the creator a cron's fork of a slot it opened carries, so the cron keeps
    reaching the child the way ``slot_create`` stamps a slot a cron opens."""
    if not cron_creator:
        return stamp

    def _stamp(child: "_ChatSlot") -> None:
        if stamp is not None:
            stamp(child)
        child._created_by = cron_creator

    return _stamp


async def api_chat_slot_fork(
    request: web.Request, *, _promote_from_ephemeral: bool = False
) -> web.Response:
    """POST /api/chat/slots/{slot}/fork — fork session into a new tab.

    With ``direction="head"`` (default) copies messages up to and including
    ``at_message_index``. With ``direction="tail"`` copies
    only the messages after ``at_message_index``; the head is dropped.
    An optional ``prompt`` is returned so the frontend can send it.

    Body: ``{ at_message_index?: number, at_message_id?: string, prompt?: string,
    mode?: string, direction?: "head"|"tail", memory_mode?: string }``

    ``_promote_from_ephemeral`` is an internal-only, keyword-only escape
    hatch -- never reachable from an HTTP body -- and is the ONE consent-gated
    exception to the mode rule below (an ordinary fork keeps the parent's
    ``memory_mode`` or, through ``memory_mode``, a stricter one; this forces the
    child to ``persistent`` regardless of the parent's). It is set exclusively by
    :func:`api_chat_slot_promote` (``POST .../promote``), which is itself a
    dashboard-only, human-initiated action with no MCP or CLI surface (see
    that function's docstring and
    ``docs/system-specs/modules/history.md`` § "Promoting an ephemeral
    session"). When set, the whole transcript is copied (any body field
    narrowing the scope is ignored), and the new slot is titled as a
    promotion rather than a fork.
    """
    _operation = "chat.slot_promote" if _promote_from_ephemeral else "chat.slot_fork"

    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    request_app = request.get("app", "")
    if not slot:
        return slot_not_found()

    # Rate/resource guard: reject if we're already at the cap. Counts slots still
    # under construction too (``live_slot_count``): the import path retracts a
    # slot from ``_slots`` while it is built, and those are allocated memory this
    # cap would otherwise ignore.
    if state.live_slot_count() >= MAX_LIVE_SLOTS:
        sel().log_api_access(
            caller=request_app or "dashboard",
            operation=_operation,
            outcome="denied",
            source="rate_limit",
            resources=f"slot={name},slot_count={state.live_slot_count()}",
            error="slot cap reached",
        )
        return web.json_response(
            {
                "error": f"slot cap reached ({MAX_LIVE_SLOTS})",
                "code": "slot_cap_reached",
            },
            status=409,
        )

    # App ownership check (App Kit §5.2): the shared decision, so a slot owned by
    # another app or an unscoped slot answers the same 404 as a missing one
    # (CWE-204); the true reason is recorded server-side.
    denied = deny_app_slot_access(request_app, slot, name, _operation)
    if denied is not None:
        return denied

    source = await resolve_fork_source(
        slot, audit_caller=request_app or "dashboard", audit_operation=_operation
    )
    if isinstance(source, web.Response):
        return source

    # Restricted forks copy only the live conversation and inherit the parent's
    # mode before any row is copied. Neither branch persists restricted bodies,
    # and the request cannot loosen the inherited mode.
    # An ordinary fork never LOOSENS the mode: the child keeps the parent's, or a
    # stricter one the body names (``chat_fork_memory_mode``). Promotion (below) is
    # the one consent-gated exception.
    if _promote_from_ephemeral and slot.memory_mode == "persistent":
        # The dashboard only offers "Keep this chat" on an ephemeral slot; a
        # persistent slot reaching here has nothing to promote.
        sel().log_api_access(
            caller=request_app or "dashboard",
            operation=_operation,
            outcome="denied",
            source="dashboard",
            resources=f"slot={name},memory_mode={slot.memory_mode}",
            error="slot already persistent; nothing to promote",
        )
        return web.json_response(
            {
                "error": "this session is already persistent",
                "code": "slot_already_persistent",
            },
            status=400,
        )
    if request.body_exists:
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"error": "invalid JSON body", "code": "invalid_json"}, status=400
            )
        if not isinstance(body, dict):
            return web.json_response(
                {"error": "body must be a JSON object", "code": "body_not_object"},
                status=400,
            )
    else:
        body = {}
    if _promote_from_ephemeral:
        # Promotion always copies the WHOLE transcript with no prompt or mode
        # override -- the confirmation dialog promises "everything is kept",
        # so no body field may narrow that scope.
        body = {}
    at_index = body.get("at_message_index")
    at_message_id = body.get("at_message_id")
    bad_message_id = message_id_refusal(at_message_id)
    if bad_message_id is not None:
        return bad_message_id
    prompt = body.get("prompt")
    mode_override = _coerce_requested_mode(body.get("mode"))
    if mode_override is not None and mode_override != "":
        return web.json_response(
            {
                "error": "mode must be ''",
                "code": "invalid_mode",
            },
            status=400,
        )
    direction = body.get("direction", _FORK_DIRECTION_HEAD)
    if direction not in _FORK_DIRECTIONS:
        return web.json_response(
            {
                "error": f"direction must be one of {list(_FORK_DIRECTIONS)}",
                "code": "invalid_direction",
            },
            status=400,
        )
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    dash_cfg = cfg.dashboard
    if direction == _FORK_DIRECTION_TAIL and not dash_cfg.tail_fork_enabled:
        # Server-side gate: tail-fork requested but disabled in config —
        # fall back to a normal head-fork rather than reject the request outright.
        # outcome="allowed" (not "denied"): the request still succeeds, just as a
        # head-fork instead of the requested tail-fork; "denied" would misleadingly
        # suggest the fork itself was rejected.
        sel().log_api_access(
            caller=request_app or "dashboard",
            operation=_operation,
            outcome="allowed",
            source="dashboard",
            resources=f"slot={name},direction=tail",
            error="tail_fork_enabled is False; falling back to head-fork",
        )
        direction = _FORK_DIRECTION_HEAD
    if prompt is not None and not isinstance(prompt, str):
        return web.json_response(
            {"error": "prompt must be a string", "code": "invalid_field_type"},
            status=400,
        )
    prompt = (prompt or "").strip()
    if len(prompt) > 32_768:
        return web.json_response(
            {
                "error": "prompt too long (max 32768 chars)",
                "code": "prompt_too_long",
            },
            status=400,
        )
    worktree_refused = worktree_refusal(request, body.get("worktree"))
    if worktree_refused is not None:
        return worktree_refused

    from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed

    def _still_own_session(_child: object) -> None:
        # A sandboxed caller admitted on its own session: re-checked at the act.
        if _sandboxed.rebound_refusal(request, effective_session_key(slot), slot) is not None:
            raise _sandboxed.SessionRebound

    # A cron forking a slot it opened gets a cron's child, as ``slot_create`` makes it,
    # recording the source's own creator.
    cron_creator = await cron_slot_creator(request)
    source_creator = str(getattr(source.slot, "_created_by", "") or "")
    cron_creator = source_creator if is_cron_creator(source_creator, state, cron_creator) else ""
    to_template = await conductor_root_fork_template(source.slot, source.execution)
    seed: "Callable[[_ChatSlot], Awaitable[None]] | None" = None
    refused: list[str] = []
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if not (
        request_app
        or cron_creator
        or request.get(_sandboxed.OWN_SESSION_KEY)
        # A pane may give no standing grant, Trust reads included (instance_pane_marker).
        or relayed_by_pane(request)
        or source.execution is None
        # The skips New chat makes for the child this fork is: an app agent's chat
        # (unless a conductor fork drops it) or one on a surface mode.
        or (slot.app_agent_owner and not to_template)
        or (mode_override is None and slot.mode not in ("", "member"))
    ):
        # A person's fork is a new chat they open: it starts on their Default Approval
        # Mode, as New chat does, never on the source chat's own pick. A bot's chat
        # keeps its Profile's mode (``seed_new_chat`` skips a crewmate's execution).
        from kiro_crew.approval_mode_policy import ensure_resolved, verdict_pending
        from kiro_crew.dashboard.chat_default_mode import seed_new_chat

        child_execution = (
            source.execution.with_template(to_template, to_template)
            if to_template
            else source.execution
        )
        if verdict_pending():
            # Waited out here, not inside the fork's held sidebar push.
            await asyncio.to_thread(ensure_resolved)

        async def _seed(child: "_ChatSlot") -> None:
            if await seed_new_chat(state, request, child, cfg, child_execution):
                refused.append("policy")

        seed = _seed

    try:
        result = await fork_slot(
            state,
            source,
            recheck=_still_own_session if request.get(_sandboxed.OWN_SESSION_KEY) else None,
            at_index=at_index,
            at_message_id=at_message_id,
            direction=direction,
            prompt=prompt,
            mode_override=mode_override,
            memory_mode=body.get("memory_mode"),
            request_app=request_app,
            origin=request_slot_origin(request_app, cron_creator=cron_creator),
            # Human request-layer path: a person forking a conversation. The
            # origin conjunct in state_parts/slot_directory.py still excludes app-token callers.
            count_user_session=not cron_creator,
            # Inheriting is arming a SECOND routed session, so it answers to the
            # same owner predicate as the arm itself: this route is gated on app
            # ownership, which an allow-listed non-owner passes for a slot the
            # owner armed.
            jev_route_allowed=is_owner_dashboard_request(request),
            folder_principal=folder_principal(state, request),
            audit_caller=request_app or "dashboard",
            # A person forking a pinned session gets a pinned fork, so it stays
            # beside its parent in the pinned group, unless
            # ``dashboard.fork_inherits_pin`` is off. Set through ``stamp`` so the
            # pin rides the child's birth save. Agent ``session_fork`` children
            # never get it: pinned marks a session as human-owned.
            stamp=_with_cron_creator(
                _with_forker(
                    _inherit_pin(source.slot) if dash_cfg.fork_inherits_pin else None, request
                ),
                cron_creator,
            ),
            audit_operation=_operation,
            to_template=to_template,
            make_project=(
                worktree_maker(request, str(slot.project or ""))
                if body.get("worktree") is True
                else None
            ),
            seed=seed,
            _promote_from_ephemeral=_promote_from_ephemeral,
        )
    except _sandboxed.SessionRebound:
        return _sandboxed.not_own_session()
    if isinstance(result, web.Response):
        return result
    return web.json_response(
        {
            "ok": True,
            "key": result.slot.key,
            "title": result.slot.title,
            "messages": result.messages,
            # Turn openers left out, the oldest first, so the child fits the row cap.
            "openers_omitted": result.openers_omitted,
            "prompt": prompt,
            "folder_id": result.slot.folder_id or None,
            "pinned": result.slot.pinned,
            "direction": result.direction,
            # The mode the child was born with (the parent's or a stricter one), so
            # the tab can render the incognito/temporary badge before the slots refresh.
            "memory_mode": result.slot.memory_mode,
            # As New chat answers: the policy kept the fork below the default mode.
            **({"default_mode_refused": "policy"} if refused else {}),
        }
    )


def _shape_fork_child(
    new_slot: "_ChatSlot",
    slot: "_ChatSlot",
    *,
    direction: str,
    jev_route_allowed: bool,
    folders: list[dict[str, Any]],
    folder_principal: str,
    promote: bool = False,
    fork_point_row: dict,
) -> None:
    """Copy onto the just-minted *new_slot* what it inherits from its parent *slot*.

    *folders* is the committed folder tree and *folder_principal* the forker's
    folder principal: a parent filed in a mate's home the forker may not write
    into hands the child no folder.

    Synchronous and assignment-only. :func:`fork_slot` runs it in the
    push-suspended window that began at the mint, so the child's first
    ``slots`` frame already shows the folder, tags, color and fork title set here.
    ``promote`` titles the child as a kept copy ("Keep this chat") instead
    of a fork, and records no fork point: a kept copy is not a branch.
    *fork_point_row* is the parent row the cut sits after; its ``meta.mid`` and
    ``ts`` are what the parent's transcript finds the fork point by.
    """
    forked_from = effective_session_key(slot)
    if len(forked_from) <= MAX_FORK_PARENT_KEY_CHARS:
        new_slot.forked_from = forked_from
        new_slot.forked_from_created_at = bounded_transcript_created_at(slot._disk_meta_created_at)
        # Recorded only beside a recorded parent link: a fork whose parent key is
        # over the cap names no parent whose transcript could draw the marker.
        # Bounded here as well as on read: the parent's rows come from a transcript
        # agent tools can write, and a value the restore would drop must not be
        # projected live first.
        if not promote:
            meta = fork_point_row.get("meta")
            new_slot.fork_point_mid = fork_point_text(
                meta.get("mid") if isinstance(meta, dict) else None
            )
            new_slot.fork_point_ts = fork_point_text(fork_point_row.get("ts"))
            new_slot.fork_direction = fork_direction(direction)
    # Keep the namespace that made the parent's alias-or-template decision. The
    # execution carrier alone cannot preserve it: a template-stamped alias and
    # an alias mistakenly stored as a template id share one carrier shape on
    # disk. Saving the stamp on the child lets a later read tell them apart.
    new_slot.agent_kind = str(getattr(slot, "agent_kind", "") or "")
    # The harness the parent was created on goes with the agent, model and effort
    # that were judged against it: stored and published as ``session_create`` does,
    # so the child's first allocation and its birth save carry it.
    if slot.backend:
        from kiro_crew.members import note_session_backend_pick

        new_slot.backend = slot.backend
        note_session_backend_pick(new_slot.key, slot.backend)
    # A worker's conductor-chosen trigger list goes with the worker template the
    # child keeps: set once at birth like the pick, so the birth save writes it too.
    new_slot.trigger_skills = slot.trigger_skills
    new_slot.reasoning_effort = slot.reasoning_effort
    # Inherited beside the model it belongs to: the constructor takes `model` and
    # the routing choice is the other half of the same answer, so a fork of an
    # "Auto (decision model)" session that arrived pinned would run the parent's next turns
    # on a model the parent had explicitly stopped choosing by hand.
    # Inheriting is arming a SECOND routed session, so it answers to the same owner
    # predicate as the arm itself; the caller says whether it passed that predicate.
    new_slot.jev_route = slot.jev_route and jev_route_allowed
    # Inherit the active project directory so the fork keeps the parent's working
    # context (agent resolution, steering files, CWD) instead of falling back to
    # the config/workspace default on first message.
    new_slot.project = slot.project
    # And whether a person picked it, so a forked Bot worker keeps that folder.
    new_slot._project_picked = getattr(slot, "_project_picked", False) is True
    # Keep the app-owned agent binding with the agent it binds: the fork runs as
    # the same app agent, so the per-turn shadow check must still apply to it.
    new_slot.app_agent_owner = slot.app_agent_owner
    # Inherit the sidebar folder so the fork appears next to its parent in the UI,
    # unless it is a mate's home (or inside one) the forker may not file into.
    new_slot.folder_id = inherited_folder(folders, slot.folder_id, folder_principal)
    # The owner's copy of an app's own chat leaves the app's folder.
    from kiro_crew.dashboard import crew_api_app_chats

    new_slot.folder_id = crew_api_app_chats.copy_folder(
        folders, slot, new_slot, lambda: KiroCrewConfig.load().dashboard.default_session_folder
    )
    # Inherit tags (copied, so later edits to either slot's list stay independent).
    new_slot.tags = list(slot.tags)
    # "tags changed => revision changed": the slot was constructed with an empty
    # list under its birth revision; a snapshot of that newborn state (a slot
    # fetch racing the fork) must not share a revision with the inherited list,
    # or a delayed empty frame could become a client's next toggle base.
    new_slot.bump_tags_revision()
    # Inherit the sidebar color so the fork stays in its parent's color group;
    # either one can still be recolored on its own.
    new_slot.color_index = slot.color_index
    new_slot.color_hex = slot.color_hex
    parent_title = slot.title if slot._titled else "Untitled"
    parent_title, _ = redact_exfiltration_urls(parent_title)
    parent_title, _ = redact_credentials(parent_title)
    # Strip a leading marker from the parent so it never compounds on a
    # fork-of-a-fork.
    parent_title = parent_title.removeprefix(FORK_TITLE_MARKER)
    if promote:
        # Keep the prefix short: the sidebar row truncates, and a long
        # "Kept from private chat:" prefix fills the whole row before the
        # parent title starts, so every promoted session reads identically
        # there. "Kept:" leaves room for the title that actually distinguishes
        # them. The keep dialog carries the "from a private chat" detail.
        fork_word = "Kept:"
    elif direction == _FORK_DIRECTION_TAIL:
        fork_word = "Tail of"
    else:
        fork_word = "Fork of"
    new_slot.title = f"{FORK_TITLE_MARKER}{fork_word} {parent_title}"
    new_slot._titled = True
    # The fork name is derived, not typed: it stays inside the automatic title
    # lifecycle (refreshable, and renamed from the first message the person
    # sends the child, see chat_title_fork.fork_title_pending) unless the name it
    # wraps is final. A parent with a manual name, or a legacy one, hands the
    # child a final title too. Persisted by the birth save, so a reload keeps
    # the provenance instead of treating the fork name as an untyped legacy
    # title.
    new_slot._title_origin = (
        _TITLE_ORIGIN_USER
        if slot._titled and slot._title_origin != _TITLE_ORIGIN_AUTO
        else _TITLE_ORIGIN_AUTO
    )


async def fork_slot(
    state: DashboardState,
    source: "ForkSource",
    *,
    at_index: Any,
    at_message_id: str | None,
    direction: str,
    prompt: str,
    mode_override: str | None,
    request_app: str,
    origin: str,
    count_user_session: bool,
    jev_route_allowed: bool,
    folder_principal: str,
    audit_caller: str,
    audit_operation: str = FORK_AUDIT_OPERATION,
    stamp: "Callable[[_ChatSlot], None] | None" = None,
    recheck: "Callable[[_ChatSlot | None], None] | None" = None,
    reveal_folder: bool = True,
    to_template: str = "",
    memory_mode: object = None,
    make_project: "Callable[[], Awaitable[str | web.Response]] | None" = None,
    seed: "Callable[[_ChatSlot], Awaitable[None]] | None" = None,
    _promote_from_ephemeral: bool = False,
) -> "ForkResult | web.Response":
    """Copy *source*'s transcript up to (or after) the fork point into a new slot.

    The second half of a fork: everything from the transcript snapshot to the
    acknowledged, persisted child. ``source`` is what :func:`resolve_fork_source`
    returned for the parent, and every argument is already validated -- this
    function checks only what it can check against the transcript it reads
    (``at_index`` against the visible-row count, ``at_message_id`` against the
    rows' ids). It has no request: the pieces the human route derives from one
    (``request_app``, ``origin``, ``count_user_session``, ``jev_route_allowed``,
    ``audit_caller``, ``folder_principal``) are passed in, so
    ``session_control.fork_session`` can run the identical copy for an agent
    caller with its own answers to them.

    ``stamp``, when given, is called on the child once it is fully shaped
    (title, folder, tags, inherited memory identity) and BEFORE the transcript
    copy is saved, still inside the push-suspended window that began at the
    mint. Whatever it sets is therefore on the child's first ``slots`` frame
    and rides its birth save. This is how
    ``session_control.fork_session`` lands creator attribution and its optional
    title/folder in the same write as the transcript, and why no client ever
    sees the child unattributed or outside the folder it asked for. It must
    only assign in-memory fields; it is not awaited and must not raise for
    ordinary input (a raise here is treated as fork finalisation failing, and
    the child is withdrawn).

    ``recheck``, when given, is a SYNCHRONOUS re-assertion of whatever the caller
    decided before handing over: it runs immediately before the child is minted
    and again immediately before the transcript is copied into it, adjacent to
    the two points where this function re-compares the source's own frozen
    identity (when no memory bind runs, nothing suspends after the mint, so the
    first call covers the copy too). The first call is handed ``None``, the second
    the minted child, so a check that counts slots can leave the child out. It
    may raise; a raise before the mint
    leaves nothing behind, and a raise after the bind withdraws the empty child. This is how
    ``session_control.fork_session`` keeps its containment answers -- caller
    eligibility, the source's addressability, the folder's existence -- true at
    the act rather than at the moment they were first read, across the
    suspensions this function takes for the transcript read and the memory bind.

    ``to_template``, when given, replaces the parent's agent (``chat_fork_conductor``).

    ``reveal_folder`` says whether a hidden folder the child is filed into is
    un-hidden once the fork is acknowledged. The human route leaves it True: a
    person forking a session wants to see the child. ``session_control``'s
    agent fork passes True only when the agent named the folder, matching agent
    ``session_create``, so an agent fork that merely inherits a folder the user
    hid leaves that choice alone.

    ``memory_mode`` is the caller's requested mode, unchecked: ``None`` keeps the
    parent's, and ``chat_fork_memory_mode`` refuses a looser one before any read.

    ``seed``, when given, puts the shaped child on its start approval mode before
    its first ``slots`` frame (the person's route: ``chat_default_mode``). It must
    not raise. It is never given with ``recheck``: its awaits would sit between
    the recheck and the copy.

    ``make_project``, when given, makes the child's own project folder
    (``chat_fork_worktree``) after the transcript checks and before the mint; the
    refusal it answers is the fork's.

    Returns a :class:`ForkResult` on success. A refusal is returned as the
    finished ``web.Response`` -- this module's refusal shape, kept so its coded
    error sites stay where the error-code ratchet pins them -- and a failure
    that is not a refusal raises. On success the child is already saved,
    ``_sync_dashboard_slots`` has run and the slots update is pushed.
    """
    if seed is not None and recheck is not None:
        raise ValueError("fork_slot takes a seed or a recheck, not both")
    slot = source.slot
    inherited_execution = source.execution
    source_memory_identity = source.identity
    child_memory_mode = fork_child_memory_mode(source, memory_mode, audit_caller, audit_operation)
    if isinstance(child_memory_mode, web.Response):
        return child_memory_mode
    # Read disk FIRST (full history). Stable message IDs are resolved against this
    # complete corpus; the legacy index fallback also has to use the same chained
    # view the fully-loaded frontend renders. Without the chained read, an archived
    # target is reported missing (ID path) or indices past the current file boundary
    # fail out of range (legacy path).
    async with slot._fork_lock:
        all_messages: list[dict] = []
        new_msgs: list[dict] = []
        # True when the read proved disk holds rows the slot's counters do not
        # represent (the capped-restore signature). Gates BOTH flush sites in this
        # handler, because the save's frozen prefix cannot protect those rows.
        disk_holds_unrepresented = False
        if state.conversation_log:
            # The disk read paired with the unpersisted tail on ONE consistent view
            # of the slot. The read, the pending-rewrite save and the boundary
            # re-sync stay here as this handler's own; transcript_snapshot owns
            # the attempts, the witness and the tail they pair with.
            conversation_log = state.conversation_log

            async def _read_transcript(_view: SlotView) -> list[dict]:
                return await asyncio.to_thread(
                    conversation_log.read_messages_chained, slot_history_key(slot)
                )

            async def _save_pending_rewrite() -> None:
                # Disk is KNOWN stale: a rewind/regenerate discarded a tail in memory
                # and the truncating rewrite has not been written yet, so the file
                # still holds the PRE-EDIT transcript. SAVE it rather than refuse
                # outright: the rewrite save clears the flag, so this is the
                # recoverable path, and a fork is required to still succeed.
                try:
                    # ``rewrite=True`` UNCONDITIONALLY, because every call means "disk
                    # is stale because an EDIT truncated the window", which is what
                    # the archive-safe path is for. ``_save_slot_to_history`` only
                    # PROMOTES this flag (``if messages is not None or
                    # slot._pending_rewrite: rewrite = True``) and gates both the
                    # archive-diff and the ``rotation_generation`` bump behind it, so
                    # on the RETRY after a rewind landed inside an earlier save --
                    # where ``_pending_rewrite`` has already been cleared by that save
                    # -- neither promotion input is present, and without this the
                    # retry would delete the discarded turns with no archive copy.
                    saved = await save_slot_off_loop(
                        state,
                        slot,
                        rewrite=True,
                        best_effort=False,
                        # An authorized transcript key makes this a GUARDED write:
                        # it registers in the slot's guarded-write registry, so a
                        # retraction of the slot's name waits for it instead of
                        # popping while its worker is on the way to the rename; it is
                        # refused while a retraction is already past that wait; and
                        # it engages the in-lock routing re-read. The key pins only
                        # ROUTING, and a same-name close-and-recreate resumes the
                        # same transcript, so ``expected_slot_name`` re-reads the map
                        # inside the transcript lock and refuses when the name holds
                        # a different slot -- committing would copy a window the
                        # replacement never authorized under a fresh key.
                        expected_history_key=slot_history_key(slot),
                        expected_slot_name=slot.key,
                    )
                except Exception:
                    logger.warning(
                        "chat_fork: could not persist the pending rewrite for "
                        "slot=%s; refusing the fork rather than copying the "
                        "discarded turns still on disk",
                        slot.key,
                        exc_info=True,
                    )
                    raise _ForkRefused(
                        web.json_response(
                            {
                                "error": "the source session is being written to; " "please retry",
                                "code": "fork_snapshot_unstable",
                            },
                            status=503,
                        )
                    )
                if not saved:
                    # The save declined WITHOUT writing, and the reasons it can
                    # decline are indistinguishable from a bool: the session was
                    # permanently deleted while this flush awaited the lock, the
                    # routing moved off the transcript the key authorizes, the name
                    # now holds a different slot object, or a retraction of this
                    # slot's name is already past the point where it can wait for
                    # this write. Every one says the same thing about forking: the
                    # file still holds the discarded turns, so copying it would
                    # republish them under a fresh key. The code is kept as it is
                    # because clients match on it; the message states the class.
                    logger.warning(
                        "chat_fork: the pending rewrite for slot=%s was not "
                        "persisted (deleted, rerouted, or being closed); "
                        "aborting fork rather than copying the discarded turns "
                        "still on disk",
                        slot.key,
                    )
                    raise _ForkRefused(
                        web.json_response(
                            {
                                "error": "the source session could not be saved; retry the fork",
                                "code": "fork_source_deleted",
                            },
                            status=409,
                        )
                    )

            async def _resync_boundary() -> None:
                # The window shrank mid-stream and the counters still agree with
                # disk: the save assigns ``_disk_window_len = len(window)`` and never
                # READS the boundary, so flushing while it is ahead cannot mislead
                # the write, and the next attempt slices from the re-synced boundary.
                try:
                    await save_slot_off_loop(state, slot, best_effort=False)
                except Exception:
                    logger.warning(
                        "chat_fork: could not persist slot=%s to re-sync the "
                        "persisted boundary; refusing the fork",
                        slot.key,
                        exc_info=True,
                    )
                    raise _ForkRefused(
                        web.json_response(
                            {
                                "error": "the source session is being written to; " "please retry",
                                "code": "fork_snapshot_unstable",
                            },
                            status=503,
                        )
                    )

            try:
                snapshot = await read_consistent_transcript(
                    state,
                    slot,
                    FORK,
                    _read_transcript,
                    persist=_resync_boundary,
                    rewrite=_save_pending_rewrite,
                )
            except _ForkRefused as refused:
                return refused.response
            except SnapshotUnstable:
                # Never fall through with a mismatched pair: taking it either drops
                # the tail or duplicates it, both silently; a retryable 503 is not.
                logger.warning(
                    "chat_fork: slot=%s did not settle in %d attempts; refusing the fork",
                    slot.key,
                    transcript_snapshot.SNAPSHOT_ATTEMPTS,
                )
                return web.json_response(
                    {
                        "error": "the source session is being written to; please retry",
                        "code": "fork_snapshot_unstable",
                    },
                    status=503,
                )
            all_messages = snapshot.result
            new_msgs = snapshot.tail
            disk_holds_unrepresented = snapshot.disk_holds_unrepresented
        _fork_tail_len = len(new_msgs) if (all_messages and new_msgs) else 0
        if all_messages and new_msgs:
            # REBIND, never ``extend``. ``read_messages_chained`` hands back the
            # SHARED ``_msg_cache`` list BY IDENTITY whenever it falls through to
            # ``_read_messages``: for a session with no ``tab_id``, for a tid whose
            # index resolves to no keys, and when every chained read comes back
            # empty. ``_read_messages``'s docstring makes the contract explicit --
            # callers MUST treat the result as immutable and slice or ``list(...)``
            # it before mutating.
            #
            # An in-place mutation is unsafe here because this handler can finish
            # with no durable save at all, and only a save invalidates the cache
            # entry: the skip-the-save branch below is deliberate, and both save
            # arms are gated on ``slot._dirty``, so neither runs when it is
            # already False -- while the tail snapshot above is ungated and can
            # still be non-empty. Nothing in this handler then corrects the entry,
            # so readers of this key see the UNPERSISTED tail as though it were
            # history until the next write to this transcript invalidates it, or
            # the LRU evicts it.
            #
            # A rebind rather than ``list(all_messages)`` + ``extend``: one
            # expression, the surrounding control flow untouched, and it leaves no
            # in-place mutation of this object anywhere in the handler for a future
            # edit to reintroduce. Nothing below depends on the identity -- the
            # remaining uses are a truthiness test, a rebind and a comprehension.
            all_messages = all_messages + new_msgs
        # A saved row can lack what came since, until a later save. Taken from memory: the
        # save below is not always allowed, and comes after the read.
        all_messages = late_results.with_unsaved(slot, all_messages)
        if slot._dirty and disk_holds_unrepresented:
            # Same rule as the boundary-ahead branch above, applied to the second
            # flush site in this handler: NEVER flush a slot whose disk holds rows
            # its counters do not represent. The save's frozen prefix is
            # ``body[:_disk_older_count]``, so rows outside that are not protected
            # and the write truncates them -- 250 -> 52 in the capped-restore case.
            #
            # Skipping it leaves ``_dirty`` SET deliberately, so the unwritten
            # source messages stay queued for the periodic flusher rather than
            # being stranded by a premature clean-mark. The fork itself does not
            # need the flush: it already holds the full transcript from disk plus
            # the merged tail.
            #
            # NOTE (pre-existing, not introduced here): the periodic flusher can
            # still truncate a slot left in this state, because the destructive
            # write lives in the save path. This only stops the FORK from causing
            # it; the durable fix is for ``_disk_older_count`` to cover the rows a
            # cap drops, which is out of scope for this handler.
            logger.warning(
                "chat_fork: slot=%s has %d frozen-prefix rows for a %d-message "
                "window but disk holds more; skipping the durable save so it "
                "cannot truncate the persisted history",
                slot.key,
                slot._disk_older_count,
                len(slot.messages),
            )
        elif slot._dirty:
            # Persist with best_effort=False so a lock timeout / I/O failure
            # PROPAGATES instead of being swallowed. The fork treats disk as the
            # source of truth (it re-reads the full history above) and clears
            # ``_dirty`` below — which also disables the periodic retry that
            # would otherwise re-flush the slot. Clearing ``_dirty`` after a
            # silently-dropped save would strand the unwritten source messages
            # and lose them permanently on the next gateway restart. Only mark
            # the slot clean once the durable write is CONFIRMED; on failure,
            # abort the fork (leaving ``_dirty`` set) rather than fork from a
            # partially-persisted source.
            try:
                saved = await save_slot_off_loop(state, slot, best_effort=False)
            except Exception:
                logger.warning(
                    "chat_fork: durable save of source slot=%s failed; "
                    "aborting fork to avoid losing unwritten messages",
                    slot.key,
                    exc_info=True,
                )
                return web.json_response(
                    {
                        "error": "could not persist source session before fork; " "please retry",
                        "code": "source_save_failed",
                    },
                    status=503,
                )
            if not saved:
                # The delete-won guard skipped the write: the source session was
                # permanently deleted while the flush awaited the lock. Forking
                # now would republish the destroyed conversation under a fresh
                # key (a brand-new slot carries no delete evidence, so ITS save
                # would proceed) — the exact resurrection the guard exists to
                # prevent, laundered through a copy. Abort instead; the delete's
                # reported success stands.
                logger.warning(
                    "chat_fork: source slot=%s was permanently deleted during "
                    "the pre-fork flush; aborting fork",
                    slot.key,
                )
                return web.json_response(
                    {
                        "error": "the source session was permanently deleted",
                        "code": "fork_source_deleted",
                    },
                    status=409,
                )
            slot._resumed_count = len(slot.messages)
            slot._dirty = False
        if not all_messages:
            # The whole corpus is the in-memory window: disk contributed
            # nothing, so for the mid-rotation rebuild below it is ALL tail.
            all_messages = list(slot.messages)
            _fork_tail_len = len(all_messages)
        # Direct delete check, independent of the flush arms above: if the
        # periodic 5s flush hit the delete-won guard first, it cleared
        # ``_dirty`` and this handler's own flush arms never ran — the disk
        # read came back empty and ``all_messages`` just fell back to the
        # in-memory window of a permanently deleted conversation. The two
        # ``saved``-checks above only cover a delete observed by THIS
        # handler's flush; this probe answers regardless of who consumed the
        # signal.
        witness = session_delete_witness(state, slot)
        if witness is not DeleteWitness.PRESENT:
            cause, refusal = _source_refusal(witness)
            logger.warning("chat_fork: source slot=%s %s; refusing to fork it", slot.key, cause)
            return refusal
    # Fork indices arrive in the PAGINATED corpus's visible-row space, which
    # prepends each chain key's size-rotated archive head
    # (read_messages_chained_full). Mirror that corpus here, or every index
    # sent after the reader paged past a rotation boundary resolves short by
    # the archived visible-row count, silently forking the WRONG message —
    # and archived rows could not be forked at all. Rotated rows are BY
    # DEFINITION no longer in the live files, so this cannot duplicate
    # anything the flush arms above already placed in ``all_messages``.
    #
    # Two shapes, matching the slot-detail handler exactly:
    # - Archive only on the FIRST chain member: the archived rows are a
    #   contiguous prefix of the chained corpus, so a flat prepend is exact.
    # - A LATER member also rotated (``chain_mid_rotation``): the paginated
    #   corpus interleaves rot/live per key, so a flat prepend would shift
    #   ``at_message_index`` by the sandwiched rows. Rebuild the disk part
    #   from the true chained corpus and re-append the unflushed tail the
    #   arms above collected (``_fork_tail_len`` rows).
    if state.conversation_log:
        try:
            _rotated_head = await asyncio.to_thread(
                state.conversation_log.read_rotated_messages_chained,
                slot_history_key(slot),
            )
        except Exception:
            # NOT `_rotated_head = []`. Empty means "no archive" here, so folding
            # the failure into it drops the archived head and shifts every index
            # below it -- and this path forks BY INDEX, so it would copy a
            # different cutoff than the one the reader pointed at, silently. Same
            # retryable shape the snapshot loop below already returns.
            logger.warning("rotated-archive read failed for fork", exc_info=True)
            return history_corpus_unreadable("fork_corpus_unreadable")
        if _rotated_head:
            _mid_rotation = False
            try:
                _mid_rotation = await asyncio.to_thread(
                    state.conversation_log.chain_mid_rotation,
                    slot_history_key(slot),
                )
            except Exception:
                # Same reasoning as the slot-detail probe: a False fallback picks
                # the flat-prepend path, which is only correct when the rotation is
                # on the first chain member. Getting that wrong here forks BY INDEX
                # off a misindexed corpus, so it copies different messages than the
                # ones the reader pointed at.
                logger.warning("mid-rotation probe failed for fork", exc_info=True)
                return history_corpus_unreadable("fork_corpus_unreadable")
            _rebuilt = False
            if _mid_rotation:
                try:
                    _full_disk = await asyncio.to_thread(
                        state.conversation_log.read_messages_chained_full,
                        slot_history_key(slot),
                    )
                    _tail = (
                        all_messages[len(all_messages) - _fork_tail_len :] if _fork_tail_len else []
                    )
                    # `_tail` was derived as "unflushed" against the corpus the
                    # snapshot loop read. THIS is a later read, and two
                    # `to_thread` suspensions separate them, so a save landing in
                    # that window puts those same rows on disk — appending the
                    # tail blind then duplicates them, surfacing as an ambiguous
                    # fork id or a doubled fork tail. The loop's stability
                    # guarantee does not reach across this read, so re-derive
                    # against what this read actually returned.
                    all_messages = _full_disk + drop_persisted_tail_prefix(_full_disk, _tail)
                    all_messages = late_results.with_unsaved(slot, all_messages)
                    _rebuilt = True
                except Exception:
                    # FAIL CLOSED. The flat prepend below puts only THIS key's
                    # rotated head in front, so when the rotation is on a later
                    # chain member the earlier members' rotated rows are still
                    # missing and every index shifts. An index-addressed fork
                    # then copies DIFFERENT messages than the ones the reader
                    # pointed at, silently — worse than not forking at all,
                    # which the reader can see and retry. Same retryable shape
                    # the snapshot loop above already returns.
                    logger.warning("chained-full fork corpus read failed", exc_info=True)
                    return history_corpus_unreadable("fork_corpus_unreadable")
            if not _rebuilt:
                # Same crash window as `read_messages_chained_full`'s concatenation,
                # reached by a different branch: rotation archives the dropped lines
                # first and rewrites the live file's head second, so a kill between
                # those two steps leaves the archived rows in BOTH files. Prepending
                # blind then serves them twice, and in this corpus a duplicated row
                # is what makes a legacy fork index select the wrong cutoff.
                #
                # This branch is not covered by that function's own guard because it
                # runs when the chained-full read was not used at all.
                all_messages = _rotated_head + drop_persisted_tail_prefix(
                    _rotated_head, all_messages
                )
    if _promote_from_ephemeral:
        # Promotion copies the WHOLE conversation verbatim into the kept session,
        # so it must preserve every persisted, renderable row -- including the
        # system rows an ordinary fork drops (a Stop notice, a compaction card,
        # an error row). Dropping them would silently lose transcript content the
        # ephemeral original recorded, and the original is the copy being left
        # behind. Only genuinely transient streaming rows (never persisted) are
        # excluded. Promotion forces an empty body above, so there is no fork
        # point to select among these rows.
        visible = copied = [m for m in all_messages if m.get("role") not in _TRANSIENT_ROLES]
    else:
        # A fork point is counted and cut among the user and assistant rows only.
        # A section marker is copied too, but never enters that index space.
        copied = [
            m for m in all_messages if _fork_copies(m) or m.get("role") == SECTION_MARKER_ROLE
        ]
        visible = [m for m in copied if m.get("role") in ("user", "assistant")]
    if not visible:
        return web.json_response(
            {"error": "no messages to fork", "code": "no_messages_to_fork"},
            status=400,
        )
    if at_message_id is not None:
        matches = []
        for index, message in enumerate(visible):
            meta = message.get("meta")
            mid = meta.get("mid") if isinstance(meta, dict) else None
            if mid == at_message_id:
                matches.append(index)
        if not matches:
            return web.json_response(
                {
                    "error": "the selected message is no longer present in this session",
                    "code": "fork_message_not_found",
                },
                status=409,
            )
        if len(matches) > 1:
            # ``meta`` can originate with a caller. Never guess when a malformed
            # transcript reuses an id: choosing either occurrence silently forks
            # from a different point than the user selected.
            return web.json_response(
                {
                    "error": "the selected message id is ambiguous in this session",
                    "code": "fork_message_ambiguous",
                },
                status=409,
            )
        at_index = matches[0]
    elif at_index is not None:
        if isinstance(at_index, bool) or not isinstance(at_index, int) or at_index < 0:
            return web.json_response(
                {
                    "error": "at_message_index must be a non-negative integer",
                    "code": "invalid_field_type",
                },
                status=400,
            )
        if at_index >= len(visible):
            return web.json_response(
                {
                    "error": f"at_message_index {at_index} out of range (have {len(visible)} visible messages)",
                    "code": "value_out_of_range",
                },
                status=400,
            )

    # Explicit cuts keep the selected row. A whole-transcript cut takes the
    # last row the chat draws, while the copy keeps every row, including
    # replies the chat draws as nothing.
    fork_point_row = visible[at_index] if at_index is not None else visible[-1]
    if at_index is None:
        for row in reversed(visible):
            if not hidden_invisible_assistant_row(row):
                fork_point_row = row
                break
    head_messages: list[dict] = []
    if direction == _FORK_DIRECTION_TAIL:
        if at_index is None:
            return web.json_response(
                {
                    "error": "at_message_index is required for a tail fork",
                    "code": "at_message_index_required",
                },
                status=400,
            )
        head_messages = visible[: at_index + 1]
        visible = visible[at_index + 1 :]
        if not visible:
            return web.json_response(
                {
                    "error": "no messages after the fork point",
                    "code": "no_messages_after_fork_point",
                },
                status=400,
            )
    elif at_index is not None:
        visible = visible[: at_index + 1]
    if at_index is not None:
        # A turn opener before the cut row goes with the head, one after it with the tail.
        cut = next(i for i, m in enumerate(copied) if m is fork_point_row) + 1
        # A section marker closes the section its turn ended, so it stays with that turn.
        while cut < len(copied) and copied[cut].get("role") == SECTION_MARKER_ROLE:
            cut += 1
        copied = copied[cut:] if direction == _FORK_DIRECTION_TAIL else copied[:cut]

    openers_omitted = 0
    openers = [m for m in copied if m.get("role") not in _FORKED_ROLES]
    if not _promote_from_ephemeral and len(copied) - len(openers) <= _MAX_SLOT_MESSAGES < len(
        copied
    ):
        # A fork main allows is not refused for its turn openers: the oldest give way.
        gone = {id(m) for m in openers[: len(copied) - _MAX_SLOT_MESSAGES]}
        copied = [m for m in copied if id(m) not in gone]
        openers_omitted = len(gone)
    # The destination's append trims from the FRONT at capacity, and nothing has
    # reached disk during the copy, so those evicted rows are unrecoverable.
    if len(copied) > _MAX_SLOT_MESSAGES:
        return web.json_response(
            {
                # No count and no ceiling: a row number is not an affordance in a
                # transcript that numbers nothing, so the text names the ACTION.
                "error": (
                    "conversation too large to fork. Fork at a message "
                    "(at_message_index or at_message_id) to copy a smaller slice."
                ),
                "code": "fork_corpus_too_large",
            },
            status=400,
        )

    # A fork of a member DM thread is an ordinary chat, never a second "member"
    # slot: the fork mints a chat-* key, so member mode would make it invisible
    # everywhere (excluded from Sessions by surface mode, and absent from the
    # roster, whose threads live only on member-<slug> keys). The override
    # allowlist deliberately cannot name "member".
    if mode_override is not None:
        fork_mode = mode_override
    elif slot.mode == "member":
        fork_mode = ""
    else:
        fork_mode = slot.mode

    # Made only now, so a fork any check above refused leaves no folder behind.
    child_project = await make_project() if make_project is not None else None
    if isinstance(child_project, web.Response):
        return child_project

    from kiro_crew.memory_stores import UnknownMemoryStore

    def _source_identity_unchanged() -> bool:
        return state._slots.get(slot.key) is slot and source_memory_identity == (
            effective_session_key(slot),
            slot.agent,
            slot.memory_store,
            slot.memory_mode,
            slot_history_key(slot),
            str(getattr(slot, "workspace", "default") or "default"),
            str(getattr(slot, "agent_kind", "") or ""),
        )

    try:
        inherited_store = inherited_execution.store.legacy_name
        if not _source_identity_unchanged():
            raise UnknownMemoryStore("The fork source changed while its memory was verified")
    except (OSError, ValueError) as exc:
        return _store_unavailable_response(source_memory_identity[2], exc)
    if recheck is not None:
        # Adjacent to the mint: nothing suspends between here and
        # `get_or_create_slot`, so what this asserts is true of the child's birth.
        recheck(None)

    # Mint, bind and shape the child inside ONE ``suspend_slots_push`` block.
    # ``get_or_create_slot`` pushes the slot list as it registers the child, and
    # an idle coalescer sends that frame at once. Shaped any later, the child
    # reaches every sidebar unfiled and untitled, then moves into its folder one
    # trailing flush afterwards. Deferring the push to the block's exit makes the
    # child's first frame carry its folder, tags, title, pin and whatever
    # ``stamp`` sets, and a child withdrawn inside the block is never announced.
    # The block's awaits are the memory bind and ``seed`` (the start mode, so the
    # first frame shows it; Approve for me there saves a record); the transcript copy and its
    # save stay outside it, so other slots' frames wait at most that long.
    with state.suspend_slots_push():
        new_slot = state.get_or_create_slot(
            name=None,
            agent=to_template or slot.agent,
            workspace=slot.workspace,
            model=slot.model,
            mode=fork_mode,
            # Inherited at BIRTH, not stamped afterwards: get_or_create_slot is what
            # registers the child's ``dashboard:`` key as restricted, and every memory
            # gate (lessons, consolidation, artifact registration) reads that
            # registry. A later assignment would leave a window where the child of
            # an incognito parent is a persistent slot. The value is the parent's,
            # or the stricter one validated above, so the constructor cannot raise.
            #
            # Promotion is the ONE deliberate exception to inheriting the parent's
            # mode: "Keep this chat" exists precisely to LOOSEN it, so the child is
            # forced to "persistent" here rather than carrying the ephemeral
            # parent's mode forward onto what is supposed to be the kept copy.
            memory_mode="persistent" if _promote_from_ephemeral else child_memory_mode,
            app=request_app,
            origin=origin,
            count_user_session=count_user_session,
        )
        if inherited_execution is not None:
            try:
                # Bind the frozen identity and strict mode while the child is empty.
                # Promotion binds the child as persistent (the mode it is becoming),
                # not the ephemeral parent's, so its metadata reads back correctly.
                bind = _bind_fork_execution
                if _promote_from_ephemeral:
                    bind = partial(_bind_fork_execution, promote=True)
                elif to_template or child_memory_mode != inherited_execution.memory_mode:
                    # A conductor root's fork may also be asked to be more private.
                    bind = partial(
                        _bind_fork_execution,
                        to_template=to_template,
                        memory_mode=child_memory_mode,
                    )
                await drained_to_thread(
                    bind,
                    (*source_memory_identity[:4], source_memory_identity[6]),
                    effective_session_key(new_slot),
                    inherited_execution,
                )
                if recheck is not None:
                    # The bind suspended; re-assert the caller's containment answers
                    # first, so a source that became unaddressable meanwhile is
                    # refused with ITS code rather than as an identity drift. A raise
                    # here takes the withdrawal path below (no rows copied yet), and
                    # nothing suspends between here and the copy.
                    recheck(new_slot)
                if not _source_identity_unchanged():
                    raise UnknownMemoryStore(
                        "The fork source changed before its history was copied"
                    )
                new_slot.memory_store = inherited_store
            except BaseException as exc:
                await _withdraw_fork_child(state, new_slot, announced=False)
                if isinstance(exc, (OSError, ValueError)):
                    return _store_unavailable_response(inherited_store, exc)
                raise
        try:
            # The committed folder tree, read synchronously: nothing suspends
            # between this read and the assignment, so no folder move can land.
            _shape_fork_child(
                new_slot,
                slot,
                direction=direction,
                jev_route_allowed=jev_route_allowed,
                folders=_safe_folder_tree(state._folders),
                folder_principal=folder_principal,
                promote=_promote_from_ephemeral,
                fork_point_row=fork_point_row,
            )
            if to_template:  # The parent's namespace and app binding go with its agent.
                new_slot.agent_kind, new_slot.app_agent_owner = "template", ""
            if child_project is not None:  # Its own copy, kept as a picked folder is.
                new_slot.project, new_slot._project_picked = child_project, True
            if stamp is not None:
                stamp(new_slot)
            approval_news.tell_fork(slot, new_slot)
            if seed is not None:
                await seed(new_slot)
        except BaseException:  # a cancel during the seed's awaits, too
            await _withdraw_fork_child(state, new_slot, announced=False)
            sel().log_api_access(
                caller=audit_caller,
                operation=audit_operation,
                outcome="error",
                source="dashboard",
                resources=f"from={slot.key},to={new_slot.key}",
                error="fork finalisation failed",
            )
            raise
        if seed is not None and not _source_identity_unchanged():
            # The seed suspended: a source that moved meanwhile is refused, as after the bind.
            await _withdraw_fork_child(state, new_slot, announced=False)
            return _store_unavailable_response(
                inherited_store,
                UnknownMemoryStore("The fork source changed before its history was copied"),
            )

    try:
        for m in copied:
            role = m.get("role", "assistant")
            content = m.get("content", "")
            # Only a marker is coerced: a corrupted marker row must not reach the
            # redactor's regex and 500 the copy. Other roles keep base behaviour.
            if role == SECTION_MARKER_ROLE and not isinstance(content, str):
                content = ""
            if role != "user":
                content, _ = redact_exfiltration_urls(content)
                content, _ = redact_credentials(content)
            # A promotion copies system rows, whose stored ``cls`` must survive
            # or they render as assistant text; a fork's turn opener keeps its own (a
            # cron card's label), and a user or assistant row's comes from its role.
            keep_cls = _promote_from_ephemeral or role not in ("user", "assistant")
            stored_cls = m.get("cls") if keep_cls else None
            cls = stored_cls or default_row_cls(role)
            meta = m.get("meta")
            if isinstance(meta, dict) and "noteSession" in meta:
                # The child's save keeps a note row only when its stamp names the
                # child, so a copied note is re-stamped to the session it now lives in.
                meta = {**meta, "noteSession": effective_session_key(new_slot)}
            new_slot.append(role, content, cls, ts=m.get("ts", ""), meta=meta, broadcast=False)
            # A fork copies the parent's messages into a new session. Origin is
            # a property of the message, not of the file, so a copied inbound
            # channel turn keeps the origin it actually had.
            carry_provenance(new_slot.messages[-1], m)
        # An ordinary fork ends its own copy. Keeping a chat preserves its
        # existing boundary only if it identifies exactly one of the kept rows.
        marker = fork_point_text(
            slot.fork_copy_end_mid if _promote_from_ephemeral else row_mid(new_slot.messages[-1])
        )
        if marker and sum(row_mid(r) == marker for r in new_slot.messages) == 1:
            new_slot.fork_copy_end_mid = marker
        elif not _promote_from_ephemeral:
            new_slot.fork_copy_end_mid = ""
        new_slot.drain()
        # The fork keeps its fork name until a person sends it a message
        # (chat_title_fork). Spend the refresh milestones the copied turns
        # already crossed, so a chat_done before that message cannot rename the
        # fork from the parent's turns. The birth save below persists the mark.
        # A kept chat waits for no first message, so it is left as it was.
        if not _promote_from_ephemeral:
            new_slot._title_refresh_mark = sum(
                1 for m in new_slot.messages if _counts_as_user_turn(new_slot, m)
            )
        # Give the fork its own copy of each picture its source stored for a
        # copied user row. After the copy loop, so nothing suspends between the
        # recheck and the copy; the birth save copies the other rows' pictures.
        pictured = [
            row
            for row in new_slot.messages
            if row.get("role") == "user" and "![" in str(row.get("content", ""))
        ]
        if pictured and state.conversation_log is not None:
            texts = [row["content"] for row in pictured]
            owned = await drained_to_thread(
                _own_stored_pictures,
                state.conversation_log,
                slot_history_key(new_slot),
                slot_history_key(slot),
                texts,
            )
            for row, before, after in zip(pictured, texts, owned):
                if row.get("content") == before:  # only a row the copy started from
                    row["content"] = after
        # The pictures of an answered decision card are files of the parent too.
        faces = [
            face
            for row in new_slot.messages
            if isinstance(meta := row.get("meta"), dict)
            and isinstance(face := meta.get(DECISION_CARD_FACE_META_KEY), dict)
        ]
        if faces and state.conversation_log is not None:
            from kiro_crew.dashboard.decision_card_images import carry_to_fork

            await drained_to_thread(
                carry_to_fork,
                state.conversation_log,
                slot_history_key(new_slot),
                slot_history_key(slot),
                faces,
            )
        # Every row is a copy of a parent row, so the parent's stored display
        # verdicts already judge them. Without this the birth save rescans the
        # whole copied window whenever the process cache has gone cold (a
        # restart, or other sessions' renders): 1,624 scans and 2.7 s of a
        # 2.9 s fork for a 25 MB parent.
        await save_slot_off_loop(state, new_slot, verdict_source=slot_history_key(slot))
        new_slot._resumed_count = len(new_slot.messages)
        await asyncio.to_thread(
            carry_pins, state.conversation_log, slot_history_key(slot), slot_history_key(new_slot)
        )
    except Exception:
        # The child's row was announced when the mint block exited. A partial
        # save can leave message rows, and the withdrawal keeps such a record.
        await _withdraw_fork_child(state, new_slot, announced=True)
        sel().log_api_access(
            caller=audit_caller,
            operation=audit_operation,
            outcome="error",
            source="dashboard",
            resources=f"from={slot.key},to={new_slot.key}",
            error="fork finalisation failed",
        )
        raise
    # Acknowledgment boundary. The destination save above is the last await
    # before the acknowledgment check below, and it takes the DESTINATION's history lock
    # -- nothing in it serialises against the SOURCE's permanent delete. So a
    # delete that began after the pre-copy probe passed can commit inside that
    # await, and the copy now on disk is a conversation the user has since
    # destroyed. ``build_transfer_bundle_async`` already closes its equivalent
    # window by re-probing after bundle assembly and before the peer send is
    # acknowledged; this is the same rule at the same boundary, for the copy
    # this handler makes.
    #
    # A delete that commits AFTER this point is deliberately out of scope: a
    # fork acknowledged while its source was alive is its own session and
    # survives the source, the way a repo fork outlives what it came from.
    # Acknowledgment is the only boundary a handler owns, so it is the line
    # drawn here.
    witness = session_delete_witness(state, slot)
    if witness is not DeleteWitness.PRESENT:
        cause, refusal = _source_refusal(witness)
        # Roll the destination back. It has not been acknowledged, and no
        # message of it was broadcast (every ``append`` above passed
        # ``broadcast=False``). Its sidebar row went out when the mint block
        # exited, so the rollback pushes the slot list again to take that row
        # back. Removing it leaves no trace of the deleted conversation instead
        # of a fresh key holding a full copy. Removing the destination cannot
        # harm the source -- different key, different lock -- so a false positive
        # here (an UNVERIFIABLE stat or metadata read refuses too) costs a retryable 409 against a still-live
        # source, not data.
        removed = False
        if state.conversation_log is not None:
            try:
                removed = bool(
                    await asyncio.to_thread(
                        state.conversation_log.delete_session,
                        slot_history_key(new_slot),
                    )
                )
            except Exception:
                removed = False
                logger.warning(
                    "chat_fork: removing the unacknowledged fork transcript for %s raised",
                    new_slot.key,
                    exc_info=True,
                )
        # The record is already gone, or it holds the copy and is kept; the
        # withdrawal takes the slot, its restricted key and its carrier.
        await _withdraw_fork_child(state, new_slot, announced=True)
        if removed:
            logger.warning(
                "chat_fork: source slot=%s %s during the destination save; "
                "removed the unacknowledged fork %s",
                slot.key,
                cause,
                new_slot.key,
            )
        else:
            # The copy is still on disk and WILL be listed in Older Sessions.
            # Loud, because this is the resurrection the guard exists to
            # prevent and it now needs a human -- but still a 409: reporting
            # success would additionally hide it.
            logger.error(
                "chat_fork: source slot=%s %s during the destination save, but "
                "the fork transcript for %s could not be removed; a copy of the "
                "source remains on disk",
                slot.key,
                cause,
                new_slot.key,
            )
        sel().log_api_access(
            caller=audit_caller,
            operation=audit_operation,
            outcome="denied",
            source="dashboard",
            resources=(
                f"from={slot.key},to={new_slot.key},"
                f"rollback={'removed' if removed else 'failed'}"
            ),
            error=f"source session {cause} during the destination save",
        )
        return refusal
    sel().log_api_access(
        caller=audit_caller,
        operation=audit_operation,
        outcome="allowed",
        source="dashboard",
        resources=(
            f"from={slot.key},to={new_slot.key},messages={len(visible)},"
            f"at_index={at_index if at_index is not None else 'last'},"
            f"direction={direction},"
            f"head_count={len(head_messages)},"
            f"openers_omitted={openers_omitted},"
            f"prompt_len={len(prompt)},mode={new_slot.mode},"
            f"memory_mode={new_slot.memory_mode}"
            + (f",promoted_from={slot.memory_mode}" if _promote_from_ephemeral else "")
        ),
    )
    if reveal_folder and new_slot.folder_id:
        # Model-B un-hide, as create and resume do: a child filed into a hidden
        # folder (inherited from the parent, or named by ``stamp``) would be a
        # session the sidebar hides by construction. The agent route asks for
        # it only for a folder the agent named. It runs only past the
        # acknowledgment boundary, so a refused fork leaves the user's choice
        # alone, and before the push below, so the frame that announces the
        # child already shows its folder. Best-effort: the child is saved and
        # acknowledged, so a folder-store failure must not fail the fork and
        # invite a retry that makes a duplicate.
        try:
            await _unhide_folder(state, new_slot.folder_id)
        except Exception:
            logger.warning(
                "chat_fork: fork %s committed but un-hiding folder %s failed",
                new_slot.key,
                new_slot.folder_id,
                exc_info=True,
            )
    _sync_dashboard_slots(state)
    state.push_slots_update()
    return ForkResult(
        slot=new_slot, messages=len(visible), direction=direction, openers_omitted=openers_omitted
    )


async def api_chat_slot_promote(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/promote — keep an ephemeral session as a persistent one.

    Promotion forks the slot's whole transcript into a new persistent slot and
    leaves the ephemeral original as it was. The original's transcript is already
    written to History (see the incognito and temporary transcript decision in
    docs/decisions), so nothing is lost if the copy fails. What the new slot gains is memory,
    summaries and search, which is why the dashboard asks for confirmation first.
    Rewriting the original's ``memory_mode`` in place would make every earlier
    turn retroactively eligible for those, which a dialog cannot describe up front.

    The copy is an ordinary fork (:func:`api_chat_slot_fork` with
    ``_promote_from_ephemeral``, which only this route sets), so it obeys the same
    capacity guard and save handling. A slot that is already persistent answers
    ``slot_already_persistent``.

    Only the signed-in dashboard owner may promote. An app credential, an
    unplaceable internal-secret caller or a non-owner dashboard user gets a 403.
    This is a dashboard route only, with no MCP tool or CLI command.
    """
    if not is_owner_dashboard_request(request):
        sel().log_api_access(
            caller=request.get("app") or request.get("user") or "unidentified",
            operation="chat.slot_promote",
            outcome="denied",
            source="app_isolation",
            resources=f"slot={request.match_info.get('slot', '')}",
            error="promotion requires the dashboard owner",
        )
        return web.json_response(
            {
                "error": "promoting a session requires the signed-in dashboard owner",
                "code": "promote_requires_dashboard_user",
            },
            status=403,
        )
    return await api_chat_slot_fork(request, _promote_from_ephemeral=True)
