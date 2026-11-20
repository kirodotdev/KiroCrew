"""Every slot field a session's metadata line carries, both ways, in one table.

A dashboard slot's persisted state is the first line of its session file. Two save
forms write it -- the full save's rebuilt line and the empty-window merge -- and
three hydration purposes read it back onto a slot:

* ``RESTORE`` -- the open-tab restore and a targeted rehydrate
  (``chat_persistence._rehydrate_slot_from_history``);
* ``RECENT`` -- the boot restore of recent sessions
  (``chat_persistence._apply_recent_session``);
* ``RESUME`` -- a History resume and the transfer import
  (``chat_api.resume._hydrate_slot_from_history``).

:data:`FIELDS` is the table: one :class:`Field` per key, naming how each save form
writes it and which purposes take it back from the line. A purpose missing from a
row is a declared asymmetry. Each is kept exactly as the hand-written readers
behaved, and its ``why`` says what it costs; changing one is a product decision,
not a refactor.

The interface:

* :func:`slot_args` -- the ``get_or_create_slot`` keywords a purpose takes from
  the line (identity the constructor must see: app, origin, channel origin, a
  member pin);
* :func:`apply` -- every other field the purpose reads, in table order, once the
  slot exists. Its :class:`AppliedMeta` answers what the caller acts on itself (a
  tab id to persist, a relay that was mid-flight), and
  :meth:`AppliedMeta.settle` finishes the fields whose read needs the loaded
  window;
* :func:`encode` -- the line a save writes from slot state, in the form's key
  order, given the values the save folds against the disk (:class:`SaveFolds`).

The line is a file the agent's own tools can write. Each row's read keeps exactly
the checks its hand-written reader applied, no more and no fewer: some values are
re-validated (the title state, the compaction threshold, the dismissed links, the
model and effort, the mode, the custom color hex, the tags, the agent kind, the
artifact, the executor, the held notes, the queue, the title-notice record), and
the rest are still copied as written. The checks a value of its own needs before a
slot takes it live in ``metadata_values``.
New slot-owned metadata fields belong here: a row, its key in ``LINE_ORDER`` and
``MERGE_ORDER``, and in ``history.SLOT_OWNED_META_KEYS`` when its absence must
clear it; ``test/test_slot_metadata_codec.py`` round-trips the row once
``_POPULATED`` sets it. Outside the table, ``channel_slots.surface_channel_session`` and the cron
binders still read a few fields of the line by hand.
"""

from __future__ import annotations

import logging
import operator
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from kiro_crew.dashboard.chat_utils import (
    effective_session_key,
    slot_history_key,
    slot_transcript_key,
)
from kiro_crew.dashboard.slot_buffers import (
    restore_deferred_note_hold,
    sanitize_restored_deferred_notes,
)
from kiro_crew.dashboard.slot_queue_repository import (
    queue_persist_signature,
    sanitize_restored_queue,
)
from kiro_crew.history import transcript_stem, transcript_stems
from kiro_crew.memory_stores import named_store_or_empty
from kiro_crew.messaging.link import is_channel_session_key
from kiro_crew.surfaces.tag import surface_tag
from kiro_crew.validation import ARTIFACT_SLUG_RE, normalize_theme_consent_sha

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger("kiro_crew.dashboard.chat_persistence")


# Custom session color contract: lowercase-normalized #rrggbb only. Canonical home
# of the regex (chat_handlers reaches it through chat_persistence for its request
# validation). Every read of the line re-validates against it because the JSONL
# metadata line is attacker-writable and this string reaches every client's inline
# style.
COLOR_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


RESTORE = "restore"
RECENT = "recent"
RESUME = "resume"
PURPOSES: frozenset[str] = frozenset({RESTORE, RECENT, RESUME})
_STARTUP = frozenset({RESTORE, RECENT})


# ── Purposes ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Restore:
    """A read for the open-tab restore or a targeted rehydrate.

    *name* is the slot name the reader restores under. *member* is the dm.json
    identity ``(member, mode)`` for a member key, or ``None``; a member binding
    pins the agent and the mode, so the line's are not read. *agent* is the
    committed agent choice (``_restored_agent_name``) an async reader prefetched
    off the loop; ``None`` reads it inline at the agent's row. *cfg*, *model_map*
    and *effort_marker* feed the model restore: the restore config, the agent-to-model map
    for a legacy line with no ``model``, and the off-loop validated-effort marker read.
    *first_row_at*, prefetched as *agent* is, is a line with no ``created_at``'s first row time.
    """

    purpose: ClassVar[str] = RESTORE

    name: str
    member: tuple[str, str] | None = None
    agent: str | None = None
    cfg: Any = None
    model_map: Mapping[str, str] = field(default_factory=dict)
    effort_marker: bool = False
    first_row_at: str | None = None


@dataclass(frozen=True)
class Recent(Restore):
    """A read for the boot restore of recent sessions.

    Everything :class:`Restore` takes, plus the session-list row it restores:
    *listing* supplies the title this restore shows (``list_sessions`` derives
    one for an untitled session), and *history_key* is that row's key.
    """

    purpose: ClassVar[str] = RECENT

    listing: Mapping[str, object] = field(default_factory=dict)
    history_key: str = ""


@dataclass(frozen=True)
class Resume:
    """A read for a History resume or a transfer import.

    *member* is the dm.json identity the resume verified, or ``None``.
    *request_title* names a session the line leaves untitled. *folder_unhidden*
    and *folder_checked_id* are the folder un-hide's verdict and the folder it is
    about. *disk_meta_observed* is whether the line was read off disk (an import
    synthesises it). *app* and *history_key* are construction inputs: the
    requesting app and the transcript being adopted; *first_row_at* is as on :class:`Restore`.
    """

    purpose: ClassVar[str] = RESUME

    member: tuple[str, str] | None = None
    request_title: str = ""
    folder_unhidden: bool = True
    folder_checked_id: str = ""
    disk_meta_observed: bool = True
    app: str = ""
    history_key: str = ""
    #: Whether a non-plain mode the line carries is kept, decided off the loop by the
    #: caller (``apps.hidden_sessions.resume_keeps_mode``); otherwise it resumes plain.
    keeps_mode: bool = True
    first_row_at: str | None = None


Purpose = Restore | Resume


# ── The table ─────────────────────────────────────────────────────────────────


class _Omit:
    """Marks a key a save form leaves off the line."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<omit>"


OMIT: Any = _Omit()


@dataclass(frozen=True)
class SaveFolds:
    """The values a save decides against the line on disk and its own transaction.

    ``encode`` places each where its form writes it. A full save folds every one
    of them; the empty-window merge uses *memory_mode*, *closed*, *closed_at*,
    *queued_prompts*, *dismissed_source_links* and *deferred_notes* (its tab id
    and channel filing come from the slot alone, because a merge never deletes
    the disk copy). ``None`` for *dismissed_source_links* or *rotation_generation*
    leaves the key off the line.
    """

    memory_mode: str
    created_at: object = ""
    last_consolidated: object = 0
    closed: bool = False
    closed_at: object = None
    closed_id: str = ""
    dismissed_source_links: list[str] | None = None
    deferred_notes: list[dict] = field(default_factory=list)
    queued_prompts: list[dict] = field(default_factory=list)
    last_user_at: str = ""
    channel_folder_filed: bool = False
    tab_id: object = None
    rotation_generation: int | None = None
    # Staged ``mutes_opened`` value. ``None`` (the default) means "read the live
    # ``slot.mutes_opened``", which every caller but the mute endpoint relies on.
    # The mute endpoint persists its NEW value through this fold while leaving the
    # live flag at its committed value across the save, then flips the live flag
    # only after the write commits under the transcript lock -- so a concurrent
    # slots broadcast during the save window never observes the provisional value.
    # Honored by BOTH the full ``build_full_line`` path and the empty-window
    # ``merge_empty_window`` path (a message-less newborn), so a staged value
    # reaches disk whichever branch the save takes.
    mutes_opened: bool | None = None
    # Staged per-row ``muted`` value; same contract as ``mutes_opened`` above.
    muted: bool | None = None
    # Staged per-session ``source_links_off`` value; the same contract.
    source_links_off: bool | None = None
    # Staged ``turn_timeout_secs``, the same shape for the turn-time-limit
    # endpoint. Wrapped in a 1-tuple because ``None`` is a real value there (it
    # clears the session's limit): ``None`` here means "nothing staged, read the
    # live slot", ``(value,)`` means "write *value*".
    turn_timeout_secs: tuple[int | None] | None = None
    # Staged ``autocompact_pct`` for the threshold endpoint, the same shape.
    autocompact_pct: tuple[float | None] | None = None


@dataclass
class _Read:
    """One :func:`apply` call: its inputs and what it hands back."""

    state: Any
    slot: Any
    meta: dict[str, Any]
    purpose: Any
    applied: AppliedMeta


Writer = Callable[[Any, SaveFolds], object]


@dataclass(frozen=True)
class Field:
    """One key of the metadata line.

    *attr* is the slot attribute that holds the value ("" when none does).
    *line* and *merge* compute the value the full save and the empty-window merge
    write, or :data:`OMIT`; ``None`` means that form never writes the key.
    *purposes* are the reads that take the value back from the line, through
    *read* (an ``apply`` step) or :func:`slot_args` (a constructor keyword); a
    row with *purposes* and no *read* is restored by its group's leading row or
    at construction. *why* states each asymmetry.
    """

    key: str
    purposes: frozenset[str]
    attr: str = ""
    line: Writer | None = None
    merge: Writer | None = None
    read: Callable[[_Read], None] | None = None
    why: str = ""


_PICKED = operator.attrgetter("_project_picked")


def _titled(slot: Any) -> bool:
    return bool(slot.title and slot.title != slot.key)


def _remote_bound(slot: Any) -> bool:
    return bool(slot.executor == "remote" and slot.instance_id and slot.remote_slot)


def _truthy(get: Callable[[Any], object]) -> Writer:
    def write(slot: Any, folds: SaveFolds) -> object:
        value = get(slot)
        return value if value else OMIT

    return write


def _flag(get: Callable[[Any], object]) -> Writer:
    def write(slot: Any, folds: SaveFolds) -> object:
        return True if get(slot) else OMIT

    return write


def _always(get: Callable[[Any], object]) -> Writer:
    return lambda slot, folds: get(slot)


def _or_cleared(get: Callable[[Any], object], cleared: object) -> Writer:
    return lambda slot, folds: get(slot) or cleared


def _if_titled(value: Callable[[Any], object]) -> Writer:
    def write(slot: Any, folds: SaveFolds) -> object:
        return value(slot) if _titled(slot) else OMIT

    return write


def _if_bound(value: Callable[[Any], object]) -> Writer:
    def write(slot: Any, folds: SaveFolds) -> object:
        return value(slot) if _remote_bound(slot) else OMIT

    return write


def _named_store(slot: Any, folds: SaveFolds) -> str:
    return named_store_or_empty(slot.memory_store) if folds.memory_mode == "persistent" else ""


# Reads, in the order every purpose applies them.


def _read_title(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    slot, meta, purpose = r.slot, r.meta, r.purpose
    if isinstance(purpose, Recent):
        cp._rehydrate_slot_title(
            slot,
            purpose.listing.get("title", purpose.name),  # type: ignore[arg-type]
            titled=bool(purpose.listing.get("title")),
            metadata=meta,
        )
    elif isinstance(purpose, Restore):
        # Not type-checked: a non-string title fails the redaction, and with it
        # the restore, which rolls back its own slot.
        cp._rehydrate_slot_title(
            slot,
            meta.get("title") or purpose.name,
            titled=bool(meta.get("title")),
            metadata=meta,
        )
    else:
        # PERSISTED METADATA IS AUTHORITATIVE for the title. The sidebar's resume
        # call always sends a ``title`` (``title: title || key``), and that value is
        # client chrome -- often a STALE echo of an older name. A stale echo is
        # indistinguishable from a deliberate override, so the request title is
        # used ONLY when no persisted title exists. A non-string persisted title
        # (legacy or hand-corrupted) reads as absent rather than failing the resume.
        raw = meta.get("title")
        persisted = raw if isinstance(raw, str) else ""
        if persisted:
            cp._rehydrate_slot_title(slot, persisted, titled=True, metadata=meta)
        elif purpose.request_title:
            # Never-titled session with a caller-supplied name: conservative
            # "user" provenance (the background refresh must never rewrite it)
            # and an epoch bump so any in-flight background attempt stands down.
            slot.title = purpose.request_title
            slot._titled = True
            slot._title_origin = "user"
            slot._title_epoch += 1
        # else: untitled on disk and no caller name -- left untitled, so the
        # auto-titler can still name it on the next turn.


def _read_created_at(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    slot, meta = r.slot, r.meta
    # The identity of the file this read saw, for the delete-won guard; a legacy line has none,
    # so the read itself is recorded for the guard's missing-file witness. An import, neither.
    observed = r.purpose.disk_meta_observed if isinstance(r.purpose, Resume) else True
    slot._disk_meta_created_at = str(meta.get("created_at") or "") if observed else ""
    slot._disk_meta_observed = observed and bool(meta)
    slot.created_at = meta.get("created_at") or cp.first_row_created_at(r) or slot.created_at
    # This slot's memory assignment comes from restored history, not a fresh
    # member selection; the runner reads it when selecting the memory binding.
    slot._memory_assignment_from_history = True


def _read_agent(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    # A member binding pinned the agent at construction; the line is the
    # operator-editable file that pin must not be re-derived from.
    if r.purpose.member is not None:
        return
    if isinstance(r.purpose, Restore):
        agent = r.purpose.agent
        if agent is None:
            # The session the conversation runs on names the committed choice.
            history_key = slot_transcript_key(r.purpose.name)
            session = own_linked_session_key(r.meta, history_key) or history_key
            agent = cp._restored_agent_name(str(session), r.meta)
        r.slot.agent = agent
    elif r.meta.get("agent"):
        r.slot.agent = r.meta["agent"]


def _read_model(r: _Read) -> None:
    # `jev_route` is deliberately NEITHER written nor read by this table. It
    # records an OWNER's pick that spends money -- a routed turn can run on a
    # dearer model -- and transcript metadata is editable by the agent's own file
    # tools, so a value read back from this file would let a prompt-injected
    # agent grant itself routing the owner never selected. The flag lives in
    # memory only: a restart leaves the slot on its persisted model -- the
    # documented refusal -- and the owner re-picks "Auto (decision model)" to route again.
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    purpose = r.purpose
    if (
        not cp._restore_model_fields(
            r.slot, r.meta, cfg=purpose.cfg, effort_marker=purpose.effort_marker
        )
        and "model" not in r.meta
        and r.slot.agent
    ):
        # A legacy line with no ``model`` key: the agent's configured model. Every
        # save writes the key, and ``""`` there is a slot that follows the default
        # model; filling it in from the agent's spec would pin it.
        try:
            mc = purpose.cfg.agents.get(r.slot.agent) if purpose.cfg else None
            kiro_name = mc.kiro_agent if mc and mc.kiro_agent else r.slot.agent
            r.slot.model = purpose.model_map.get(kiro_name, "")
        except Exception:
            if isinstance(purpose, Recent):
                logger.debug(
                    "Failed to resolve model for restored slot %s", purpose.name, exc_info=True
                )
            else:
                logger.debug(
                    "Failed to resolve model for rehydrated slot %s", purpose.name, exc_info=True
                )


def _read_autocompact_pct(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.dashboard.transcript_binding import seed_autocompact_from_disk

    seed_autocompact_from_disk(
        r.state, r.slot, cp._validate_autocompact_pct(r.meta.get("autocompact_pct"))
    )


def _staged_autocompact(slot: Any, folds: SaveFolds) -> float | None:
    """The threshold a save writes: the endpoint's staged value, else the slot's."""
    if folds.autocompact_pct is not None:
        return folds.autocompact_pct[0]
    value: float | None = slot.autocompact_pct
    return value


def _read_turn_timeout_secs(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.dashboard.transcript_binding import seed_turn_timeout_from_disk

    seed_turn_timeout_from_disk(
        r.state, r.slot, cp._validate_turn_timeout_secs(r.meta.get("turn_timeout_secs"))
    )


def _staged_turn_timeout(slot: Any, folds: SaveFolds) -> int | None:
    """The turn time limit a save writes: the endpoint's staged value, else the slot's."""
    if folds.turn_timeout_secs is not None:
        return folds.turn_timeout_secs[0]
    value: int | None = slot.turn_timeout_secs
    return value


def _read_dismissed_source_links(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    cp._restore_dismissed_source_links(r.slot, r.meta.get("dismissed_source_links"))


def _read_mode(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    if r.purpose.member is not None:
        return
    mode = cp._restored_mode(r.meta.get("mode"))
    if isinstance(r.purpose, Resume):
        # A member mode may not ride a transcript onto an ordinary key; the
        # resume refuses that shape before it builds, so this only defends a
        # same-request inconsistency.
        from kiro_crew import members as members_mod  # members imports artifacts: see cp

        if mode == members_mod.DM_SLOT_MODE:
            return
        if mode and not r.purpose.keeps_mode:
            return
    if mode:
        r.slot.mode = mode


def _read_workspace(r: _Read) -> None:
    if r.meta.get("workspace"):
        r.slot.workspace = r.meta["workspace"]


def _read_memory_store(r: _Read) -> None:
    if r.meta.get("memory_store"):
        r.slot.memory_store = str(r.meta["memory_store"])


def _read_agent_kind(r: _Read) -> None:
    # The namespace the agent was picked in survives with the pick: a
    # template-picked slot must not come back lighting the same-name member row.
    # Only the two known values are honoured.
    if r.meta.get("agent_kind") in ("member", "template"):
        r.slot.agent_kind = r.meta["agent_kind"]


def _read_backend(r: _Read) -> None:
    # The harness the session was created on. Restored as stored and published
    # to the selection's in-memory pick table, so the first turn after a restart
    # allocates on it. A value governance has since denied still reads back: the
    # selection gate degrades it with the reason in the log.
    value = r.meta.get("backend")
    if isinstance(value, str) and value and len(value) <= 64:
        from kiro_crew import members as members_mod  # members imports artifacts: see cp

        r.slot.backend = value
        members_mod.note_session_backend_pick(r.slot.key, value)


def _read_trigger_skills(r: _Read) -> None:
    # The worker's conductor-chosen trigger list. A malformed value reads as no
    # list; the trigger path holds a well-formed one to the session's own scope.
    # Lazy, as `_read_backend`'s import is: only a restore pays for it.
    from kiro_crew.worker_trigger_skills import META_KEY, restored_trigger_skills

    r.slot.trigger_skills = restored_trigger_skills(r.meta.get(META_KEY))


def _read_context_withheld(r: _Read) -> None:
    # The context groups the session's creator left out. A malformed value reads
    # as none withheld. Lazy, as `_read_backend`'s import is.
    from kiro_crew.session_context_scope import META_KEY, restored

    r.slot.context_withheld = restored(r.meta.get(META_KEY))


def _read_crew_mode_agent(r: _Read) -> None:
    # The conductor the chat runs in Crew Mode: it marks the chat as Crew Mode until
    # the migration moves it onto ``agent.crew_mode_agent`` (``crew_mode.runs_crew_mode``).
    value = r.meta.get("crew_mode_agent")
    if isinstance(value, str) and value:
        r.slot.crew_mode_agent = value


def _read_app_agent_owner(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    cp._restore_app_agent_owner(r.slot, r.meta)


def _read_project(r: _Read) -> None:
    from kiro_crew.dashboard.transcript_binding import seed_project_line

    seed_project_line(r.state, r.slot, r.meta)


def _read_executor(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    cp._restore_executor(r.slot, r.meta)


def _read_turn_in_flight(r: _Read) -> None:
    # RESTORE parses the marker here, in its read order; RECENT and RESUME parse
    # it in ``settle``, after the window, so a marker that fails to parse raises
    # at the same point it always did for each reader.
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    if r.purpose.purpose == RESTORE:
        r.applied.turn_generation = cp._local_turn_generation(r.meta)
        r.applied.turn_prompt = cp._local_turn_prompt(r.meta)


#: The creator a cron's chat routes stamp on a slot they open (``cron:<job id>``, from
#: ``handlers._shared_route_guards.cron_slot_creator``). It names no session.
_CRON_CREATOR_PREFIX = "cron:"


def _read_created_by(r: _Read) -> None:
    # Creator attribution, so the member ownership boundary in session-control
    # authorization survives a restart. A sandboxed shell can write this line, so
    # ``created_by`` is only a claim. A claim naming a session is kept when the crew
    # log's creation records, which no sandboxed process can write, name the same
    # creator, and is otherwise ``UNVERIFIED_CREATOR`` (fenced, matching no caller),
    # the rule a revive applies. A cron's stamp names no session, so the crew log
    # holds no edge to check it against, and it is kept as written, except on a
    # slot under a name the gateway gives its own tabs: no cron's chat route opens
    # one there (``cron_creator_admission``), so that claim is fenced like any
    # other the records do not back, and the tab stays its job's or run's.
    # ``created_by_sid`` is never restored, and ``_lineage_minted`` stays False.
    claimed = r.meta.get("created_by")
    if claimed:
        # circular import: session control imports the chat persistence facade.
        from kiro_crew.dashboard.session_control_parts.caller_access import (
            UNATTENDED_SLOT_PREFIXES,
        )
        from kiro_crew.dashboard.session_control_parts.session_revive import (
            UNVERIFIED_CREATOR,
            _creation_parent,
        )

        claimed = str(claimed)
        if claimed.startswith(_CRON_CREATOR_PREFIX):
            verified = not r.slot.key.casefold().startswith(UNATTENDED_SLOT_PREFIXES)
        else:
            verified = _creation_parent(r.slot.key) == claimed
        r.slot._created_by = claimed if verified else UNVERIFIED_CREATOR
        # A fence here is a verdict on what the tree held at THIS moment. The tree can
        # learn the creation record later in the same process, so the claim is kept for
        # ``session_revive.reconfirm_restored_creators``, which re-checks it on each tree
        # change and lifts the fence only when the crew log names this creator.
        r.slot._unconfirmed_creator = "" if verified else claimed
        # A worker a Bot's own thread created is thread-born (``members.worker_conducts``);
        # only the verified creator says so, so an unverified claim marks nothing here,
        # and ``reconfirm_restored_creators`` marks it if the tree confirms it later.
        from kiro_crew import members as members_mod  # members imports artifacts: see cp

        members_mod.note_worker_lineage(r.slot.key, r.slot._created_by)
        # A mode a person set on this session lived in memory and did not survive,
        # so the session follows its creator's next mode change again. A raise
        # still needs the crew log's creation record (``approval_inheritance``).
        r.slot._posture_inherited = True


def _creator_line(slot: Any) -> str:
    # ``UNVERIFIED_CREATOR`` is a verdict on the line's claim, not a claim: the line
    # keeps the claim it was read with, so one start that could not confirm it (the
    # crew log off, a failed fold) does not erase it, and the next restore judges it
    # again. With no claim to keep, the verdict is written.
    creator = str(getattr(slot, "_created_by", "") or "")
    if creator:
        # circular import: session control imports the chat persistence facade.
        from kiro_crew.dashboard.session_control_parts.session_revive import UNVERIFIED_CREATOR

        if creator == UNVERIFIED_CREATOR:
            return str(getattr(slot, "_saved_created_by", "") or "") or creator
    return creator


def _read_attribution(r: _Read) -> None:
    # Shared Crew creator attribution. A line with no key reads as legacy and
    # stays legacy, so a later stamp can never invent a creator for it.
    # Function-local: the chat_persistence facade's import closure stays unchanged.
    from kiro_crew.shared_crew import attribution as shared_crew_attribution

    shared_crew_attribution.restore_from_metadata(r.slot, r.meta)


def _attribution_value(slot: Any, folds: SaveFolds) -> object:
    from kiro_crew.shared_crew import attribution as shared_crew_attribution

    value = shared_crew_attribution.metadata_value(slot)
    return OMIT if value is None else value


def _read_participants(r: _Read) -> None:
    # Shared Crew participants, display only. Function-local like attribution's.
    from kiro_crew.shared_crew import participants as shared_crew_participants

    shared_crew_participants.restore_from_metadata(r.slot, r.meta)


def _participants_value(slot: Any, folds: SaveFolds) -> object:
    from kiro_crew.shared_crew import participants as shared_crew_participants

    value = shared_crew_participants.metadata_value(slot)
    return OMIT if value is None else value


def _read_folder_id(r: _Read) -> None:
    folder_id = r.meta.get("folder_id")
    if not folder_id:
        return
    r.slot.folder_id = folder_id
    purpose = r.purpose
    # A folder deleted since the session was saved leaves the id dangling; a
    # resume drops it only when the un-hide verdict is ABOUT this folder.
    # Holding no verdict for a newly filed id, it is KEPT: a dangling id is
    # visible and self-corrects, whereas erasing a live filing is silent.
    if (
        isinstance(purpose, Resume)
        and not purpose.folder_unhidden
        and folder_id == purpose.folder_checked_id
    ):
        r.slot.folder_id = ""


def _read_channel_folder_filed(r: _Read) -> None:
    if r.meta.get("channel_folder_filed"):
        r.slot._channel_folder_filed = True


def _read_app(r: _Read) -> None:
    if r.meta.get("app"):
        r.slot._app = r.meta["app"]


def _read_artifact(r: _Read) -> None:
    # Re-validated against the slug grammar (the same gate as slot create): the
    # value flows into to_dict()/WS broadcasts to every connected client.
    artifact = r.meta.get("artifact")
    if isinstance(artifact, str) and ARTIFACT_SLUG_RE.match(artifact):
        r.slot._artifact = artifact


def _read_surface_tag(r: _Read) -> None:
    # Re-validated on read: the line is agent-editable, and the value reaches every
    # client. A tag never grants anything on its own (``surfaces.tag``).
    tag = surface_tag(r.meta.get("surface_tag"))
    if tag is not None:
        r.slot._surface_tag = tag


def _read_pinned(r: _Read) -> None:
    if r.meta.get("pinned"):
        r.slot.pinned = True


def _read_mutes_opened(r: _Read) -> None:
    if r.meta.get("mutes_opened"):
        r.slot.mutes_opened = True


def _read_muted(r: _Read) -> None:
    if r.meta.get("muted"):
        r.slot.muted = True


def _read_source_links_off(r: _Read) -> None:
    if r.meta.get("source_links_off"):
        r.slot.source_links_off = True


def _read_color_index(r: _Read) -> None:
    if r.meta.get("color_index") is not None:
        r.slot.color_index = r.meta["color_index"]


def _read_color_hex(r: _Read) -> None:
    color_hex = r.meta.get("color_hex")
    if isinstance(color_hex, str) and COLOR_HEX_RE.match(color_hex):
        # The pattern's ``$`` admits one trailing newline; keep the colour only.
        r.slot.color_hex = color_hex[:7].lower()


def _read_color_theme(r: _Read) -> None:
    if not r.meta.get("color_theme"):
        return
    r.slot.color_theme = r.meta["color_theme"]
    if isinstance(r.purpose, Resume):
        r.slot.theme_consent = r.meta.get("theme_consent") is True
        # Re-run the fail-closed normalizer so a tampered line can't seed a
        # malformed sha that later crashes the compare.
        r.slot.theme_consent_sha = normalize_theme_consent_sha(r.meta.get("theme_consent_sha"))


def _persisted_tags(slot: Any) -> list[str]:
    """The tags a save writes: the shown ones plus the ones `_read_tags` hid."""
    from kiro_crew.dashboard.tag_vocabulary_read import with_hidden

    return with_hidden(slot.tags, getattr(slot, "_hidden_tag_ids", ()))


def _read_tags(r: _Read) -> None:
    raw = r.meta.get("tags")
    if not isinstance(raw, list):
        return
    # Imported here: an owner of the chat_persistence facade imports at module
    # scope only what the facade itself imports.
    from kiro_crew.dashboard.tag_vocabulary_read import known_tag_ids, split_tag_ids

    slot = r.slot
    # Ids the vocabulary does not list are hidden, not dropped: a restored or stale
    # tags.json would otherwise strip them and the next save would make that final.
    # They ride the next save (the `tags` field below) and show again once the
    # vocabulary lists them. The one vocabulary reader decides the rule.
    slot.tags, slot._hidden_tag_ids = split_tag_ids(raw, known_tag_ids(r.state))
    # "tags changed => revision changed" wherever tags are replaced. A resume
    # rotates through the tag module's helper, which also mints a revision for a
    # duck-typed slot without the method; the startup reads call the method only.
    if r.purpose.purpose == RESUME:
        # circular import: chat_tags imports the facade, which imports this module
        from kiro_crew.dashboard.chat_tags import _bump_slot_tags_revision

        _bump_slot_tags_revision(slot)
        return
    bump_revision = getattr(slot, "bump_tags_revision", None)
    if callable(bump_revision):
        bump_revision()


def _read_auto_tagged(r: _Read) -> None:
    if r.meta.get("auto_tagged"):
        r.slot._auto_tagged = True


def _read_human_seen(r: _Read) -> None:
    # Attendance survives the restart, so an app-owned tab a person has been
    # working in keeps the full approval window instead of dropping to the
    # unattended deny-fast.
    if r.meta.get("human_seen"):
        r.slot._human_seen = True


#: The characters of the mark ``_telemetry_notice_is_new`` and
#: ``_project_hook_files_notice_is_new`` write: 16 of these. Any other value is not
#: a mark.
_HEX = frozenset("0123456789abcdef")


def _notice_mark(r: _Read, key: str) -> str | None:
    mark = r.meta.get(key)
    if isinstance(mark, str) and len(mark) == 16 and set(mark) <= _HEX:
        return mark
    return None


def _read_telemetry_notice_shown(r: _Read) -> None:
    if mark := _notice_mark(r, "telemetry_notice_shown"):
        r.slot._telemetry_notice_shown = mark


def _read_project_hook_files_notice_shown(r: _Read) -> None:
    if mark := _notice_mark(r, "project_hook_files_notice_shown"):
        r.slot._project_hook_files_notice_shown = mark


def _read_session_notice_marks(r: _Read) -> None:
    from kiro_crew.dashboard.session_notice_marks import SESSION_NOTICE_MARKS

    marks = r.meta.get("session_notice_marks")
    if isinstance(marks, list):
        kept = [m for m in marks if isinstance(m, str) and len(m) == 16 and set(m) <= _HEX]
        r.slot._session_notice_marks = kept[-SESSION_NOTICE_MARKS:]


def _read_deferred_notes(r: _Read) -> None:
    # Sanitized and bounded by the DURABLE CEILING; entries whose delivered row
    # is already committed are dropped by ``settle``, against the loaded rows.
    notes = sanitize_restored_deferred_notes(r.meta.get("deferred_notes"))
    r.applied.restored_notes = notes
    if notes:
        r.slot._deferred_notes = notes


def _read_queued_prompts(r: _Read) -> None:
    # Handed back as queue cards: the user's own words, admitted while a turn
    # was running and never dispatched. Nothing drains an idle slot on boot, so
    # they wait for the user to send, edit or delete them.
    slot = r.slot
    queue = sanitize_restored_queue(r.meta.get("queued_prompts"))
    if queue:
        slot._queue[:] = queue
        # ``Resume`` carries no ``name`` (it publishes under the slot's own key);
        # the startup purposes do. Use the slot key for the log either way.
        name = slot.key if isinstance(r.purpose, Resume) else r.purpose.name
        logger.info("Restored %d queued prompt(s) for slot %s", len(queue), name)
    # Stamped whatever was restored, so the first flush re-persists only a queue
    # that actually changed.
    slot._queue_persisted_sig = queue_persist_signature(slot.durable_queue_entries())


def _read_memory_mode(r: _Read) -> None:
    # Copied as written: the fork path judges an unrecognized value itself.
    mode = r.meta.get("memory_mode", "persistent")
    r.slot.memory_mode = mode
    name = r.slot.key if isinstance(r.purpose, Resume) else r.purpose.name
    restricted = f"dashboard:{name}"
    if mode != "persistent":
        r.state._restricted_keys.add(restricted)
    elif isinstance(r.purpose, Resume):
        r.state._restricted_keys.discard(restricted)
    link = r.slot.linked_session_key if isinstance(r.purpose, Resume) else ""
    admitted = getattr(getattr(r.state, "context_builder", None), "_session_memory_modes", None)
    if mode != "persistent" and link.startswith("taskrunner:") and isinstance(admitted, dict):
        # No ``dashboard:`` mark names the review session ``slot_args`` bound the tab
        # to, so its mode is admitted for that key, as the runner admits its own.
        # Function-local: the chat_persistence facade's import closure stays unchanged.
        from kiro_crew.messaging.privacy_mode import strictest

        admitted[link] = strictest((mode, admitted.get(link, mode))) or mode


def _read_forked_from(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    cp._restore_fork_lineage(r.slot, r.meta)


def _refuse_foreign_link(history_key: str, link: str) -> None:
    logger.warning(
        "Leaving %s unbound: its persisted linked_session_key %r names another transcript",
        history_key,
        link,
    )
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    try:
        cp.sel().log_governance_decision(
            session_key=history_key,
            tool_name="chat:adopt_persisted_binding",
            scope="chat.linked_session_key",
            item=link,
            outcome="denied",
            rule="own_linked_session_key",
            layer="hydration",
            reason="the persisted binding names another transcript",
        )
    except Exception:
        logger.debug("persisted-binding refusal audit failed", exc_info=True)


# The line is agent-writable and the client draws a marker from these values, so a
# value outside the bound reads back as none.
def _read_fork_point(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    r.slot.fork_point_mid = cp.fork_point_text(r.meta.get("fork_point_mid"))
    r.slot.fork_point_ts = cp.fork_point_text(r.meta.get("fork_point_ts"))
    r.slot.fork_direction = cp.fork_direction(r.meta.get("fork_direction"))


def _read_linked_session_key(r: _Read) -> None:
    # Rebinds the slot to the session its conversation runs on; skipped, the
    # slot would answer from a dashboard-only session and the channel thread
    # would stop seeing its replies.
    slot, meta, purpose = r.slot, r.meta, r.purpose
    history_key = (
        purpose.history_key if isinstance(purpose, Recent) else slot_transcript_key(purpose.name)
    )
    link = own_linked_session_key(meta, history_key)
    if meta.get("linked_session_key") and not link:
        _refuse_foreign_link(history_key, str(meta["linked_session_key"]))
    if link:
        slot.linked_session_key = link
    elif isinstance(purpose, Recent):
        if is_channel_session_key(purpose.history_key) and r.state.sessions:
            # Resolved from the session map, never derived from the filename:
            # the ``:``-to-``_`` fold is not reversible.
            real_key = r.state.sessions.channel_key_for_stem(purpose.history_key)
            if real_key:
                slot.linked_session_key = real_key


def _read_tab_id(r: _Read) -> None:
    # The persisted tab id keeps the fork chain ``read_messages_chained`` walks
    # across restarts; a slot left on its constructor's fresh id would persist
    # that id back and sever the ancestry. A line with none gets one minted,
    # which the reader persists after its transcript read.
    tab_id = r.meta.get("tab_id")
    if not tab_id:
        tab_id = uuid.uuid4().hex[:12]
        r.applied.minted_tab_id = tab_id
    r.slot._tab_id = tab_id


def _read_session_title_notice(r: _Read) -> None:
    from kiro_crew.dashboard.app_title_notice import read_title_notice  # not a facade import

    read_title_notice(r.state, r.slot, r.meta)


_ALL = PURPOSES

#: The field × purpose table, in the order a read applies it.
FIELDS: tuple[Field, ...] = (
    Field("_type", frozenset(), line=lambda s, f: "metadata"),
    Field(
        "title",
        _ALL,
        attr="title",
        line=_if_titled(lambda s: s.title),
        merge=lambda s, f: s.title if _titled(s) else "",
        read=_read_title,
        why=(
            "each purpose takes the title from a different source: RESTORE the line "
            "(an untitled line restores untitled), RECENT the session list (always "
            "titled), RESUME the line or the caller's name"
        ),
    ),
    Field(
        "title_origin",
        _ALL,
        attr="_title_origin",
        line=_if_titled(lambda s: getattr(s, "_title_origin", "") or OMIT),
        merge=_if_titled(lambda s: getattr(s, "_title_origin", "") or OMIT),
        why="restored with the title; RESUME only beside a persisted title",
    ),
    Field(
        "title_refresh_mark",
        _ALL,
        attr="_title_refresh_mark",
        line=_if_titled(lambda s: getattr(s, "_title_refresh_mark", 0) or OMIT),
        merge=_if_titled(lambda s: getattr(s, "_title_refresh_mark", 0) or OMIT),
        why="restored with the title; RESUME only beside a persisted title",
    ),
    # Written unconditionally beside a title: ``_persist_title`` is the primary
    # writer but returns False without retry on a transient failure, so a save must
    # land the CURRENT boolean either way -- a skipped True loses the turn-one
    # refresh after restart, and a skipped False re-arms it.
    Field(
        "title_low_signal",
        _ALL,
        attr="_title_low_signal",
        line=_if_titled(lambda s: bool(getattr(s, "_title_low_signal", False))),
        merge=_if_titled(lambda s: bool(getattr(s, "_title_low_signal", False))),
        why="restored with the title; RESUME only beside a persisted title",
    ),
    Field(
        "created_at", _ALL, attr="created_at", line=lambda s, f: f.created_at, read=_read_created_at
    ),
    Field("last_consolidated", frozenset(), line=lambda s, f: f.last_consolidated),
    Field(
        "agent",
        _ALL,
        attr="agent",
        line=_truthy(lambda s: s.agent),
        merge=_truthy(lambda s: s.agent),
        read=_read_agent,
        why=(
            "RESTORE and RECENT restore the committed choice, not the line's; RESUME "
            "takes the line's (History resume then restores the committed choice "
            "after the build). A member binding pins it for every purpose"
        ),
    ),
    Field(
        "model",
        _STARTUP,
        attr="model",
        line=_always(lambda s: s.model),
        merge=_always(lambda s: s.model),
        read=_read_model,
        why=(
            "RESUME restores no model: History resume restores it after the build "
            "(``_restore_model_fields``) and an import carries none"
        ),
    ),
    Field(
        "reasoning_effort",
        _STARTUP,
        attr="reasoning_effort",
        line=_truthy(lambda s: s.reasoning_effort),
        merge=_or_cleared(lambda s: s.reasoning_effort, ""),
        why="restored with the model",
    ),
    # The merge cannot delete a key, so it writes the cleared False.
    Field(
        "effort_overlay_clear",
        _STARTUP,
        attr="_effort_overlay_clear",
        line=_flag(lambda s: s._effort_overlay_clear),
        merge=lambda s, f: bool(s._effort_overlay_clear),
        why="restored with the model, beside the Default it belongs to",
    ),
    Field(
        "autocompact_pct",
        _ALL,
        attr="autocompact_pct",
        line=_staged_autocompact,
        merge=_staged_autocompact,
        read=_read_autocompact_pct,
    ),
    Field(
        "turn_timeout_secs",
        _ALL,
        attr="turn_timeout_secs",
        line=lambda s, f: _staged_turn_timeout(s, f) or OMIT,
        merge=_staged_turn_timeout,
        read=_read_turn_timeout_secs,
        why=(
            "the full save omits the key while the session follows the global "
            "limit; the merge writes null so clearing it reaches a line already "
            "on disk. Both forms prefer the endpoint's staged value"
        ),
    ),
    Field(
        "dismissed_source_links",
        _ALL,
        attr="_dismissed_source_links",
        line=lambda s, f: (
            f.dismissed_source_links if f.dismissed_source_links is not None else OMIT
        ),
        merge=lambda s, f: (
            f.dismissed_source_links if f.dismissed_source_links is not None else OMIT
        ),
        read=_read_dismissed_source_links,
    ),
    Field(
        "workspace",
        _ALL,
        attr="workspace",
        line=_truthy(lambda s: s.workspace if s.workspace != "default" else ""),
        merge=_truthy(lambda s: s.workspace),
        read=_read_workspace,
        why="the full save omits the default workspace; the merge writes it verbatim",
    ),
    # A restricted line names no store: the name is what ``read_session_execution``
    # reads as an owner claim when the line carries no execution carrier, which a
    # restricted session never writes, so a store here would make the restart
    # refuse the chat as a legacy member record. Clearable in the merge, so a crew
    # rebound to the default store stops consolidating into the silo it left.
    Field(
        "memory_store",
        _ALL,
        attr="memory_store",
        line=lambda s, f: _named_store(s, f) or OMIT,
        merge=_named_store,
        read=_read_memory_store,
        why="a restricted line names no store (its absence is the owner claim a restart reads)",
    ),
    Field(
        "agent_kind",
        _ALL,
        attr="agent_kind",
        line=_truthy(lambda s: s.agent_kind),
        merge=_always(lambda s: s.agent_kind),
        read=_read_agent_kind,
    ),
    Field(
        "backend",
        _ALL,
        attr="backend",
        line=_truthy(lambda s: s.backend),
        # Truthy in the merge too, and not slot-owned (``SLOT_OWNED_META_KEYS``):
        # the pick is set once, at creation, and never cleared, so a carried-forward
        # copy is always current and a line without one stays byte-identical to main's.
        merge=_truthy(lambda s: s.backend),
        read=_read_backend,
    ),
    Field(
        "trigger_skills",
        _ALL,
        attr="trigger_skills",
        # Set once at creation and never cleared, as ``backend`` is: not slot-owned.
        line=_truthy(lambda s: list(s.trigger_skills or ())),
        merge=_truthy(lambda s: list(s.trigger_skills or ())),
        read=_read_trigger_skills,
    ),
    Field(
        "context_withheld",
        _ALL,
        attr="context_withheld",
        # Set once at creation and never cleared, as ``backend`` is: not slot-owned.
        line=_truthy(lambda s: sorted(s.context_withheld)),
        merge=_truthy(lambda s: sorted(s.context_withheld)),
        read=_read_context_withheld,
    ),
    Field(
        "crew_mode_agent",
        _ALL,
        attr="crew_mode_agent",
        line=_truthy(lambda s: s.crew_mode_agent),
        merge=_always(lambda s: s.crew_mode_agent),
        read=_read_crew_mode_agent,
    ),
    Field(
        "app_agent_owner",
        _ALL,
        attr="app_agent_owner",
        line=_truthy(lambda s: s.app_agent_owner),
        merge=_always(lambda s: s.app_agent_owner),
        read=_read_app_agent_owner,
    ),
    Field(
        "project",
        _ALL,
        attr="project",
        line=_truthy(lambda s: s.project),
        merge=_always(lambda s: s.project),
        read=_read_project,
    ),
    # Restored by ``_read_project``: a pick only ever comes back beside its directory.
    Field("project_picked", _ALL, "_project_picked", _flag(_PICKED), _always(_PICKED)),
    # Written while a local turn is between admission and teardown and omitted
    # otherwise -- slot ownership makes the omission the durable clear; the merge,
    # which cannot delete a key, writes the cleared ``0`` / ``None``.
    Field(
        "turn_in_flight_generation",
        _ALL,
        attr="_turn_in_flight_generation",
        line=lambda s, f: (
            s._turn_in_flight_generation if s._turn_in_flight_generation > 0 else OMIT
        ),
        merge=_always(lambda s: s._turn_in_flight_generation),
        read=_read_turn_in_flight,
        why="reconciled by ``AppliedMeta.settle`` once the window is loaded",
    ),
    Field(
        "turn_in_flight_prompt",
        _ALL,
        attr="_turn_in_flight_prompt",
        line=lambda s, f: (
            s._turn_in_flight_prompt
            if s._turn_in_flight_generation > 0 and s._turn_in_flight_prompt is not None
            else OMIT
        ),
        merge=_always(lambda s: s._turn_in_flight_prompt),
        why="read with the generation",
    ),
    # The binding is written whole or not at all: a half binding (``executor`` remote
    # with no peer slot) is the fail-closed refusal case, so the marker without its
    # target would resurrect a session that can never run.
    Field(
        "executor",
        frozenset({RESTORE, RECENT}),
        attr="executor",
        line=_if_bound(lambda s: "remote"),
        merge=_if_bound(lambda s: "remote"),
        read=_read_executor,
        why=(
            "both startup restores keep the marker, so an old relay chat comes back "
            "a read-only archive, never a local chat (#10826); RESUME deliberately "
            "does not, and the session comes back local"
        ),
    ),
    Field(
        "instance_id",
        frozenset({RESTORE, RECENT}),
        attr="instance_id",
        line=_if_bound(lambda s: s.instance_id),
        merge=_if_bound(lambda s: s.instance_id),
        why="part of the remote binding",
    ),
    Field(
        "remote_slot",
        frozenset({RESTORE, RECENT}),
        attr="remote_slot",
        line=_if_bound(lambda s: s.remote_slot),
        merge=_if_bound(lambda s: s.remote_slot),
        why="part of the remote binding",
    ),
    Field(
        "mode",
        _ALL,
        attr="mode",
        line=_truthy(lambda s: s.mode),
        merge=_or_cleared(lambda s: s.mode, ""),
        read=_read_mode,
        why="a retired mode reads as plain chat; RESUME also refuses the member mode",
    ),
    # Creator attribution: the member ownership boundary in session-control
    # authorization reads it, so dropping it would orphan a member's workers on
    # restart. ``_created_by_sid`` is never persisted (lineage is process-local).
    Field(
        "created_by",
        _STARTUP,
        attr="_created_by",
        line=_truthy(_creator_line),
        merge=_truthy(_creator_line),
        read=_read_created_by,
        why=(
            "RESUME does not restore it from the line: it is agent-editable and the "
            "ownership fence reads it, so a session-control revive restores it after "
            "the build only when gateway lineage corroborates the claim. RESTORE and "
            "RECENT keep it only when the crew log's creation records do, and an "
            "unconfirmed claim is written back as read"
        ),
    ),
    # Shared Crew session creator. Write-once: the slot holds the first value
    # stamped or read (``shared_crew.attribution``), and no writer owns the key,
    # so a save that does not write it carries the stored value unchanged.
    Field(
        "attribution",
        _ALL,
        line=_attribution_value,
        merge=_attribution_value,
        read=_read_attribution,
    ),
    # Shared Crew participants: who has written here, for the session and Bot
    # rows' initials (``shared_crew.participants``). Read after ``attribution``,
    # which names the creator the list keeps first. Display only.
    Field(
        "participants",
        _ALL,
        line=_participants_value,
        merge=_participants_value,
        read=_read_participants,
    ),
    Field(
        "folder_id",
        _ALL,
        attr="folder_id",
        line=_truthy(lambda s: s.folder_id),
        merge=_or_cleared(lambda s: s.folder_id, ""),
        read=_read_folder_id,
    ),
    # Sticky, and carried from disk as well as the slot: a restore that failed to
    # set the in-memory flag must not erase the marker and get the conversation
    # re-filed.
    Field(
        "channel_folder_filed",
        _ALL,
        attr="_channel_folder_filed",
        line=lambda s, f: True if f.channel_folder_filed else OMIT,
        merge=_flag(lambda s: s._channel_folder_filed),
        read=_read_channel_folder_filed,
        why="sticky: the full save also carries the disk's marker forward",
    ),
    Field(
        "app",
        _STARTUP,
        attr="_app",
        line=_truthy(lambda s: s._app),
        merge=_truthy(lambda s: s._app),
        read=_read_app,
        why=(
            "RESUME takes the app from the request, not the line: the resume core "
            "owns that scope decision (a person's History resume of an app session "
            "must not re-tag the tab app-owned), and a hooked revive restores the "
            "line's after the build"
        ),
    ),
    # Round-trips with ``app``: an untagged restore falls back to the fail-closed
    # empty sentinel, and a cron slot must keep the CRON tag that keeps it out of
    # ``slots:user``.
    Field(
        "origin",
        _ALL,
        attr="_origin",
        line=_truthy(lambda s: s._origin),
        merge=_truthy(lambda s: s._origin),
        why="applied at construction (``slot_args``); a null origin reads as no origin",
    ),
    # The artifact companion binding: a bound session restored after a gateway
    # restart comes back as the artifact's active bound session.
    Field(
        "artifact",
        _ALL,
        attr="_artifact",
        line=_truthy(lambda s: s._artifact),
        merge=_or_cleared(lambda s: s._artifact, ""),
        read=_read_artifact,
        why=(
            "RESUME restores the artifact binding (``docs/.../artifacts.md`` says a "
            "resume re-establishes it); a transfer import carries no artifact key "
            "and so lands unbound"
        ),
    ),
    # The surface tag: set once at creation and never cleared, so the merge carries it
    # forward like ``backend`` and a line without one stays byte-identical.
    Field(
        "surface_tag",
        _ALL,
        attr="_surface_tag",
        line=_truthy(lambda s: s._surface_tag),
        merge=_truthy(lambda s: s._surface_tag),
        read=_read_surface_tag,
    ),
    Field(
        "pinned",
        _ALL,
        attr="pinned",
        line=_flag(lambda s: s.pinned),
        merge=_always(lambda s: bool(s.pinned)),
        read=_read_pinned,
    ),
    Field(
        "mutes_opened",
        _ALL,
        attr="mutes_opened",
        # Prefer the staged fold value when the save supplies one (the mute
        # endpoint persisting its NEW value while the live flag still holds the
        # committed value); otherwise read the live slot, as every other save
        # does. Same choice in both forms so the full line and the empty-window
        # merge agree on what reaches disk.
        line=lambda s, f: (
            True if (s.mutes_opened if f.mutes_opened is None else f.mutes_opened) else OMIT
        ),
        merge=lambda s, f: bool(s.mutes_opened if f.mutes_opened is None else f.mutes_opened),
        read=_read_mutes_opened,
    ),
    Field(
        "muted",
        _ALL,
        attr="muted",
        # Same staged-override contract as ``mutes_opened`` above.
        line=lambda s, f: True if (s.muted if f.muted is None else f.muted) else OMIT,
        merge=lambda s, f: bool(s.muted if f.muted is None else f.muted),
        read=_read_muted,
    ),
    Field(
        "source_links_off",
        _ALL,
        attr="source_links_off",
        # Same staged-override contract as ``mutes_opened`` above.
        line=lambda s, f: (
            True
            if (s.source_links_off if f.source_links_off is None else f.source_links_off)
            else OMIT
        ),
        merge=lambda s, f: bool(
            s.source_links_off if f.source_links_off is None else f.source_links_off
        ),
        read=_read_source_links_off,
    ),
    Field(
        "color_index",
        _ALL,
        attr="color_index",
        line=lambda s, f: s.color_index if s.color_index is not None else OMIT,
        merge=_always(lambda s: s.color_index),
        read=_read_color_index,
    ),
    Field(
        "color_hex",
        _ALL,
        attr="color_hex",
        line=_truthy(lambda s: s.color_hex),
        merge=_or_cleared(lambda s: s.color_hex, ""),
        read=_read_color_hex,
    ),
    Field(
        "color_theme",
        _ALL,
        attr="color_theme",
        line=_truthy(lambda s: s.color_theme),
        merge=_or_cleared(lambda s: s.color_theme, ""),
        read=_read_color_theme,
        why="RESUME also reads the theme-consent pair beside the theme",
    ),
    Field(
        "theme_consent",
        frozenset({RESUME}),
        attr="theme_consent",
        read=None,
        why="no save writes it; RESUME reads it beside the theme",
    ),
    Field(
        "theme_consent_sha",
        frozenset({RESUME}),
        attr="theme_consent_sha",
        read=None,
        why="no save writes it; RESUME reads it beside the theme",
    ),
    Field(
        "tags",
        _ALL,
        attr="tags",
        line=_truthy(_persisted_tags),
        merge=_always(_persisted_tags),
        read=_read_tags,
    ),
    # Once-flags (this and ``human_seen``): written when set, never cleared, and
    # outside the slot-owned key set, so they survive on disk even through a save by
    # a slot that has not learned them. Without ``auto_tagged`` a restart re-runs
    # the auto-tagger and re-adds a tag the user removed; without ``human_seen`` an
    # app-owned tab a person works in drops to the unattended deny-fast.
    Field(
        "auto_tagged",
        _ALL,
        attr="_auto_tagged",
        line=_flag(lambda s: getattr(s, "_auto_tagged", False)),
        merge=_flag(lambda s: getattr(s, "_auto_tagged", False)),
        read=_read_auto_tagged,
    ),
    Field(
        "human_seen",
        _STARTUP,
        attr="_human_seen",
        line=_flag(lambda s: getattr(s, "_human_seen", False)),
        merge=_flag(lambda s: getattr(s, "_human_seen", False)),
        read=_read_human_seen,
        why="RESUME does not restore it; the key is unowned, so a save never clears it",
    ),
    # The last KAS telemetry notice the chat showed, as a mark of its text. Written
    # when set and never cleared, like the once-flags above: without it a restart
    # shows the same notice again on the chat's next session start.
    Field(
        "telemetry_notice_shown",
        _ALL,
        attr="_telemetry_notice_shown",
        line=_truthy(lambda s: s._telemetry_notice_shown),
        merge=_truthy(lambda s: s._telemetry_notice_shown),
        read=_read_telemetry_notice_shown,
    ),
    # The project hook-files notice the chat showed, as a mark of its folder and
    # file names; kept the same way, so a restart does not show it again.
    Field(
        "project_hook_files_notice_shown",
        _ALL,
        attr="_project_hook_files_notice_shown",
        line=_truthy(lambda s: s._project_hook_files_notice_shown),
        merge=_truthy(lambda s: s._project_hook_files_notice_shown),
        read=_read_project_hook_files_notice_shown,
    ),
    # The session-start spec notices the chat showed, as marks; kept the same way.
    Field(
        "session_notice_marks",
        _ALL,
        attr="_session_notice_marks",
        line=_truthy(lambda s: s._session_notice_marks),
        merge=_truthy(lambda s: s._session_notice_marks),
        read=_read_session_notice_marks,
    ),
    Field(
        "last_user_at",
        frozenset(),
        line=lambda s, f: f.last_user_at or OMIT,
        why="a ranking signal list readers use",
    ),
    Field(
        "deferred_notes",
        _ALL,
        attr="_deferred_notes",
        line=lambda s, f: f.deferred_notes or OMIT,
        merge=lambda s, f: f.deferred_notes,
        read=_read_deferred_notes,
        why="settled after the loaded window so committed merge-card context is restored once",
    ),
    Field(
        "queued_prompts",
        _ALL,
        attr="_queue",
        line=lambda s, f: f.queued_prompts or OMIT,
        merge=lambda s, f: f.queued_prompts,
        read=_read_queued_prompts,
        why="RESUME hands the queued prompts back too; a transfer import carries none",
    ),
    Field(
        "memory_mode",
        _ALL,
        attr="memory_mode",
        line=lambda s, f: f.memory_mode,
        merge=lambda s, f: f.memory_mode,
        read=_read_memory_mode,
        why="RESUME also clears a stale restricted mark when the line is persistent",
    ),
    Field(
        "forked_from",
        _ALL,
        attr="forked_from",
        line=lambda s, f: s.forked_from if s.forked_from is not None else OMIT,
        merge=lambda s, f: s.forked_from if s.forked_from is not None else OMIT,
        read=_read_forked_from,
    ),
    Field(
        "forked_from_created_at",
        _ALL,
        attr="forked_from_created_at",
        line=_truthy(lambda s: s.forked_from_created_at if s.forked_from is not None else ""),
        merge=_truthy(lambda s: s.forked_from_created_at if s.forked_from is not None else ""),
        why="validated and restored with forked_from by its leading row",
    ),
    # Where the fork was cut, kept beside the parent it names so a restored fork
    # still marks its point in the parent's transcript.
    Field(
        "fork_point_mid",
        _ALL,
        attr="fork_point_mid",
        line=_truthy(lambda s: s.fork_point_mid),
        merge=_truthy(lambda s: s.fork_point_mid),
        read=_read_fork_point,
    ),
    Field(
        "fork_point_ts",
        _ALL,
        attr="fork_point_ts",
        line=_truthy(lambda s: s.fork_point_ts),
        merge=_truthy(lambda s: s.fork_point_ts),
        why="validated and restored with fork_point_mid by its leading row",
    ),
    Field(
        "fork_direction",
        _ALL,
        attr="fork_direction",
        line=_truthy(lambda s: s.fork_direction),
        merge=_truthy(lambda s: s.fork_direction),
        why="validated and restored with fork_point_mid by its leading row",
    ),
    # Nothing re-creates a channel slot's binding on restart (no injection
    # re-fires), so without it the slot comes back unbound, as a dashboard-only
    # copy of the thread.
    Field(
        "linked_session_key",
        _STARTUP,
        attr="linked_session_key",
        line=_truthy(lambda s: s.linked_session_key),
        merge=_truthy(lambda s: s.linked_session_key),
        read=_read_linked_session_key,
        why=(
            "RESUME binds a cron or task-runner transcript's own key at construction "
            "(``slot_args``) and restores the rest in the resume core from the "
            "fresher post-await snapshot, beside the crew-log-class record a bare "
            "table read cannot make (a hooked revive and a channel History resume "
            "both land there)"
        ),
    ),
    # Durable provenance: a name is not evidence, so this flag is what tells a
    # later boot the tab was adopted from a channel conversation.
    Field(
        "channel_origin",
        frozenset({RESTORE}),
        attr="channel_origin",
        line=_flag(lambda s: getattr(s, "channel_origin", False)),
        merge=_flag(lambda s: getattr(s, "channel_origin", False)),
        why=(
            "applied at construction, together with a persisted link. RESUME derives "
            "it from the transcript key instead; RECENT restores only dashboard keys"
        ),
    ),
    Field(
        "session_title_notice",
        _ALL,
        attr="session_title_notice",
        line=_truthy(lambda s: s.session_title_notice),
        merge=_always(lambda s: s.session_title_notice),
        read=_read_session_title_notice,
    ),
    Field(
        "tab_id",
        _STARTUP,
        attr="_tab_id",
        line=lambda s, f: f.tab_id or OMIT,
        merge=_truthy(lambda s: getattr(s, "_tab_id", None)),
        read=_read_tab_id,
        why=(
            "RESUME keeps the constructor's fresh per-object id. ``tab_id`` is the "
            "per-writer ownership mark ``_line_is_this_slots`` reads, and a resume "
            "can run while the original slot is still live (close a running tab, "
            "resume the same transcript): two live slots sharing one id would let "
            "the old slot's rows-only save rebuild the resumed slot's line from "
            "stale state. The startup reads adopt the id safely because no "
            "concurrent same-transcript slot exists at boot. The full save carries "
            "the disk's id forward"
        ),
    ),
    Field(
        "closed",
        frozenset(),
        line=lambda s, f: True if f.closed else OMIT,
        merge=lambda s, f: True if f.closed else OMIT,
        why="a closed line is screened out before a read, or cleared by a resume",
    ),
    # When the user closed the tab (a save-time fallback covers callers with no
    # gesture); the channel reconciler compares channel activity against it.
    Field(
        "closed_at",
        frozenset(),
        line=lambda s, f: f.closed_at if f.closed else OMIT,
        merge=lambda s, f: f.closed_at if f.closed else OMIT,
    ),
    # The identity of the close that wrote this line's ``closed``: a nonce the
    # save mints beside ``closed_at`` (``metadata_line.close_identity``), which
    # the owed-dismissal marker also writes for its own stamp. A clear keyed on
    # it removes exactly the stamp its writer put there: two closes stamped on
    # the same clock tick carry the same ``closed_at`` and different ids.
    Field(
        "closed_id",
        frozenset(),
        line=lambda s, f: f.closed_id if f.closed and f.closed_id else OMIT,
        merge=lambda s, f: f.closed_id if f.closed and f.closed_id else OMIT,
    ),
    Field(
        "rotation_generation",
        frozenset(),
        line=lambda s, f: f.rotation_generation if f.rotation_generation is not None else OMIT,
        why="advanced by a save that edits the conversation",
    ),
)

_BY_KEY: dict[str, Field] = {row.key: row for row in FIELDS}

#: The full save's key order. The line is serialized as built, so this is its bytes.
LINE_ORDER: tuple[str, ...] = (
    "_type",
    "created_at",
    "last_consolidated",
    "closed",
    "closed_at",
    "closed_id",
    "memory_mode",
    "title",
    "title_origin",
    "title_refresh_mark",
    "title_low_signal",
    "agent",
    "model",
    "reasoning_effort",
    "effort_overlay_clear",
    "autocompact_pct",
    "turn_timeout_secs",
    "dismissed_source_links",
    "mode",
    "workspace",
    "memory_store",
    "agent_kind",
    "backend",
    "trigger_skills",
    "context_withheld",
    "crew_mode_agent",
    "app_agent_owner",
    "session_title_notice",
    "project",
    "project_picked",
    "executor",
    "instance_id",
    "remote_slot",
    "turn_in_flight_generation",
    "turn_in_flight_prompt",
    "folder_id",
    "channel_folder_filed",
    "app",
    "origin",
    "created_by",
    "attribution",
    "participants",
    "artifact",
    "surface_tag",
    "pinned",
    "mutes_opened",
    "muted",
    "source_links_off",
    "color_index",
    "color_hex",
    "color_theme",
    "tags",
    "auto_tagged",
    "human_seen",
    "telemetry_notice_shown",
    "project_hook_files_notice_shown",
    "session_notice_marks",
    "last_user_at",
    "deferred_notes",
    "queued_prompts",
    "forked_from",
    "forked_from_created_at",
    "fork_point_mid",
    "fork_point_ts",
    "fork_direction",
    "linked_session_key",
    "channel_origin",
    "tab_id",
    "rotation_generation",
)

#: The empty-window merge's key order. A merge updates the line in place, so a key
#: already on disk keeps its place and a new one is appended in this order.
MERGE_ORDER: tuple[str, ...] = (
    "folder_id",
    "tags",
    "pinned",
    "mutes_opened",
    "muted",
    "source_links_off",
    "mode",
    "artifact",
    "surface_tag",
    "reasoning_effort",
    "effort_overlay_clear",
    "color_index",
    "color_hex",
    "color_theme",
    "memory_mode",
    "model",
    "queued_prompts",
    "autocompact_pct",
    "turn_timeout_secs",
    "title",
    "title_origin",
    "title_refresh_mark",
    "title_low_signal",
    "agent",
    "workspace",
    "memory_store",
    "agent_kind",
    "backend",
    "trigger_skills",
    "context_withheld",
    "crew_mode_agent",
    "app_agent_owner",
    "session_title_notice",
    "project",
    "project_picked",
    "app",
    "origin",
    "created_by",
    "attribution",
    "participants",
    "linked_session_key",
    "channel_origin",
    "forked_from",
    "forked_from_created_at",
    "fork_point_mid",
    "fork_point_ts",
    "fork_direction",
    "turn_in_flight_generation",
    "turn_in_flight_prompt",
    "executor",
    "instance_id",
    "remote_slot",
    "tab_id",
    "auto_tagged",
    "human_seen",
    "telemetry_notice_shown",
    "project_hook_files_notice_shown",
    "session_notice_marks",
    "channel_folder_filed",
    "closed",
    "closed_at",
    "closed_id",
    "dismissed_source_links",
    "deferred_notes",
)


# ── The interface ─────────────────────────────────────────────────────────────


def encode(slot: _ChatSlot, *, folds: SaveFolds, merge: bool = False) -> dict:
    """The metadata line *slot* writes: the full save's, or the merge's fields.

    Pure: reads slot state and the save's *folds* and returns a new dict in the
    form's key order. The full save's line is
    complete apart from the keys another layer owns, which the save carries
    from disk afterwards; the merge's fields are applied over the line on disk.
    """
    out: dict = {}
    for key in MERGE_ORDER if merge else LINE_ORDER:
        row = _BY_KEY[key]
        write = row.merge if merge else row.line
        if write is None:
            continue
        value = write(slot, folds)
        if value is not OMIT:
            out[key] = value
    return out


def own_linked_session_key(meta: Mapping[str, Any], history_key: str) -> str:
    """The line's ``linked_session_key`` when it names *history_key*'s own file, else ``""``.

    Every save writes a linked slot's line into its link's own transcript
    (``slot_history_key``), so a genuine link always names the file it is read
    from. The line is agent-writable, and a link naming any other file would
    route the slot's turns to a conversation the tab does not show.
    """
    link = str(meta.get("linked_session_key") or "")
    return link if link and transcript_stem(history_key) in transcript_stems(link) else ""


def _own_link(meta: Mapping[str, Any], history_key: str, prefix: str | tuple[str, ...]) -> str:
    """The line's *prefix* link when it names *history_key*'s own file, else ``""``."""
    link = own_linked_session_key(meta, history_key)
    return link if link.startswith(prefix) else ""


def own_cron_link(meta: Mapping[str, Any], history_key: str) -> str:
    """The ``cron:`` key of *history_key*'s own file, else ``""``.

    The line's link when it names that file. An existing ``cron_<job id>``
    transcript that no tab ever saved carries no link, so it gets the key its
    job's tab ``cron-<job id>`` restores to (``slot_transcript_key``). No other
    cron transcript is keyed by its name.
    """
    if meta.get("linked_session_key"):
        return _own_link(meta, history_key, "cron:")
    stem = transcript_stem(history_key)
    key = slot_transcript_key("cron-" + stem.removeprefix("cron_"))
    return key if meta and stem.startswith("cron_") and key.startswith("cron:") else ""


def slot_args(meta: dict[str, Any], purpose: Purpose) -> dict[str, Any]:
    """The ``get_or_create_slot`` keywords *purpose* takes from *meta*.

    Identity the constructor itself must see. A member binding admits the key
    through the constructor's member-key reservation and pins the agent. The
    origin is the persisted conversation's, never re-derived: a cron slot must
    not come back as the user's.
    """
    member = purpose.member
    args: dict[str, Any] = {
        "agent": member[0] if member else "",
        "mode": member[1] if member else "",
    }
    if isinstance(purpose, Resume):
        args["app"] = purpose.app
        # Resuming a channel transcript adopts that conversation, so the tab is
        # channel-origin even when the session map cannot name its session.
        args["channel_origin"] = is_channel_session_key(purpose.history_key)
        # Unbound, the slot of a cron transcript, or of a task-runner review
        # transcript the dashboard user reopens, saves to a second ``dashboard:`` file.
        kinds = ("cron:",) if purpose.app else ("cron:", "taskrunner:")
        link = _own_link(meta, purpose.history_key, kinds)
        if not link and not purpose.app:
            link = own_cron_link(meta, purpose.history_key)
        if link:
            args["linked_session_key"] = link
    else:
        args["app"] = meta.get("app", "")
        if purpose.purpose == RESTORE:
            # PERSISTED provenance only: a name is not evidence. A job's tab is not a channel's.
            from kiro_crew.dashboard import chat_persistence as cp

            own = own_linked_session_key(meta, slot_transcript_key(purpose.name))
            flagged = bool(meta.get("channel_origin") or own)
            args["channel_origin"] = flagged and not cp.is_cron_link(own)
    args["origin"] = str(meta.get("origin") or "")
    return args


@dataclass
class AppliedMeta:
    """What :func:`apply` read for its caller to act on, and the window step.

    *meta* is the line :func:`apply` read; *turn_generation* / *turn_prompt* are
    the local-turn crash marker (parsed by ``apply`` for RESTORE, by ``settle``
    otherwise); *minted_tab_id* is a tab id the
    line lacked, for the reader to persist after its transcript read.
    """

    state: Any
    slot: Any
    purpose: Any
    meta: dict[str, Any] = field(default_factory=dict)
    turn_generation: int = 0
    turn_prompt: dict | None = None
    minted_tab_id: str | None = None
    restored_notes: list[dict] = field(default_factory=list)

    def settle(self, persisted: list[dict] | None) -> bool:
        """Finish the fields whose read needs the loaded window.

        Call once the window is appended and ``_disk_window_len`` set. Drops the
        restored held notes whose delivered row *persisted* already holds (and
        records their ids, so the next full save retires them row-lessly),
        reconciles the local-turn marker against *persisted* -- every on-disk
        row, not just the window -- and then re-bases the title refresh mark,
        in that order. Returns whether a local-turn marker was present.
        """
        slot = self.slot
        if self.restored_notes and persisted is not None:
            transcript_key = (
                self.purpose.history_key
                if isinstance(self.purpose, (Recent, Resume))
                else slot_transcript_key(self.purpose.name)
            )
            # The LIVE hold, never the line: a sidebar row's loader clears
            # ``meta`` before its window loads, so by the time this runs the
            # line's entries exist only in ``slot._deferred_notes``.
            restore_deferred_note_hold(
                slot, slot._deferred_notes, persisted, transcript_key, state=self.state
            )
        from kiro_crew.dashboard import chat_persistence as cp  # circular import

        if self.purpose.purpose != RESTORE:
            self.turn_generation = cp._local_turn_generation(self.meta)
            self.turn_prompt = cp._local_turn_prompt(self.meta)
        had_marker = cp._reconcile_local_turn_marker(
            slot, self.turn_generation, self.turn_prompt, persisted=persisted
        )
        cp._rebase_rehydrated_refresh_mark(slot)
        return had_marker


def apply(
    state: DashboardState, slot: _ChatSlot, meta: dict[str, Any], purpose: Purpose
) -> AppliedMeta:
    """Read *meta* onto the freshly constructed *slot* for *purpose*.

    Applies every row whose ``purposes`` include *purpose*, in :data:`FIELDS`
    order, then re-seeds the session's compaction override (after the link, so a
    channel-born slot seeds the session its turns run on). A slot that already
    shares a live alias's agent unit reads none of the unit's rows, unless it is a
    member DM tab, and one that shares a chosen model unit reads none of its rows;
    one that joins only at the link decides at that join
    (``bind_transcript``). Synchronous and
    loop-affine like the slot it writes. Raises whatever a value check raises; the
    reader's own rollback owns the slot it created.
    """
    from kiro_crew.dashboard.transcript_binding import (
        AGENT_UNIT,
        bind_transcript,
        live_agent_outranks_disk,
        live_model_outranks_disk,
    )

    applied = AppliedMeta(state=state, slot=slot, purpose=purpose, meta=meta)
    read = _Read(state=state, slot=slot, meta=meta, purpose=purpose, applied=applied)
    # Decided once, before the first row: each unit on the line applies whole or not
    # at all, and not over a live alias's unit, which may be newer than the line.
    keeps_live_unit = live_agent_outranks_disk(state, slot)
    keeps_live_model = live_model_outranks_disk(state, slot)
    for row in FIELDS:
        if row.read is not None and purpose.purpose in row.purposes:
            # The model row reads the whole model unit (``_restore_model_fields``).
            if not (keeps_live_unit and row.attr in AGENT_UNIT) and not (
                keeps_live_model and row.attr == "model"
            ):
                row.read(read)
    # The link row has run, so the history key is final: join a live alias on it.
    bind_transcript(state, slot)
    # The line's creator, for display on every purpose. Not ``_created_by``, whose
    # purposes stay as the ``created_by`` row declares: the line is agent-editable,
    # so this copy only places a Crew Mode worker under its root in the person's
    # lists (``slot._saved_created_by``) and is the claim ``_creator_line`` keeps; it
    # is never read as ownership.
    saved_creator = meta.get("created_by")
    slot._saved_created_by = saved_creator if isinstance(saved_creator, str) else ""
    # Record the transcript key the identity was observed under, now that the
    # full field loop has settled ``linked_session_key`` (the fields run in
    # FIELDS order, so ``created_at`` is read before the link is restored —
    # resolving the key inside ``_read_created_at`` would see the unset link).
    # The delete witnesses compare this against the current write target; a
    # mismatch means the slot's routing has drifted to a different file, so the
    # observed ``created_at`` must not be read as a delete-recreate.
    # Read through getattr: a reader may hand a partial slot that never observed a line.
    if getattr(slot, "_disk_meta_created_at", "") or getattr(slot, "_disk_meta_observed", False):
        slot._disk_meta_key = slot_history_key(slot)
    # The SessionManager's override map is process-local, so a hydrated slot
    # pushes its persisted value back or the session compacts at the global one.
    if slot.autocompact_pct is not None and state.sessions:
        state.sessions.set_autocompact_pct(effective_session_key(slot), slot.autocompact_pct)
    return applied
