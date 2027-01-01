"""The reads and screens a restore makes before it builds a slot.

Most of this is disk work or a pure screen that touches no slot state, which is
what lets the async restore drivers run it on a worker thread: the agent-to-model
map, the restore config, the open-tab snapshot and its key screen, the committed
agent choice, the delete-during-read witness, the app-owned channel-row screen, the
crew-log fold a restored ``created_by`` is checked against and the recent-session key
map. The MCP-app claim recovery pairs its spool read with the in-memory apply that
follows a build. The drivers, the prefetch helpers and the slot builders stay in
``chat_persistence_parts``.

New restore-time reads and screens belong here.
"""

from __future__ import annotations

import contextvars
import json
import logging
import threading
from typing import TYPE_CHECKING, Any

from kiro_crew import history_patience, mcp_apps_render
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.chat_utils import _history_key_for, effective_session_key
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.messaging.link import is_channel_session_key
from kiro_crew.session_agent_selection import session_agent_selection_name

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.history import ConversationLog

logger = logging.getLogger("kiro_crew.dashboard.chat_persistence")

#: How long the fold of the session tree may take. It reads the log of every session, so
#: one that gives no answer would hold the start with it.
FOLD_LIMIT_S = 60.0

#: The open-tab registry's file name, and the previous generation kept beside it.
#:
#: One pair of constants because three sites name these files -- the writer in
#: ``dashboard_persistence``, the restore read below, and the pre-restore merge read --
#: and a name spelled three times is a name that drifts.
OPEN_SLOTS_FILE = "open_slots.json"
OPEN_SLOTS_PREV_FILE = "open_slots.json.prev"


def open_slot_snapshot_of(text: str) -> "tuple[list[object], dict[str, str]] | None":
    """The open-tab keys and transcript map *text* states, or no answer.

    ``None`` and ``([], {})`` are different facts, and a caller that flattens them
    loses the whole point of keeping a previous generation. An empty pair is an
    ANSWER -- the file parsed and says no tab was open. ``None`` is DAMAGE or
    absence: empty or truncated text, or a shape with no ``keys`` list.

    The transcript map is parsed from these SAME bytes. A Task Runner result tab's
    name does not identify its transcript, so learning the keys from one generation
    and the mappings from a later read could pair the keys with no usable transcript.

    Entries are returned UNVALIDATED -- see :func:`_sanitize_open_slot_key`; transcript
    entries are kept only when they name the session minted for that tab's own token.
    """
    if not text.strip():
        return None
    try:
        data = json.loads(text)
    except Exception:
        logger.debug("open-tab snapshot is not parseable JSON", exc_info=True)
        return None
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list):
        return None

    from kiro_crew.dashboard.slot_ownership import task_review_own_key

    recorded = data.get("transcripts")
    transcripts = (
        {
            tab: key
            for tab, key in recorded.items()
            if isinstance(tab, str) and isinstance(key, str) and task_review_own_key(tab, key)
        }
        if isinstance(recorded, dict)
        else {}
    )
    return list(keys), transcripts


def open_slot_keys_of(text: str) -> "list[object] | None":
    """The raw ``keys`` list *text* states, or ``None`` when it states no answer."""
    snapshot = open_slot_snapshot_of(text)
    return snapshot[0] if snapshot is not None else None


def open_slot_keys_usable(text: str) -> bool:
    """Whether *text* is a generation worth keeping as the fallback."""
    return open_slot_keys_of(text) is not None


class OpenSlotsUnreadable(OSError):
    """A registry generation exists but could not be READ this instant.

    The third state, and it is not a flavour of "no tabs". A file that is absent or
    damaged is an ANSWER about the open-tab set; a file the OS refused to hand over
    -- a Windows sharing violation from a foreign handle is the live example -- says
    only that the answer is unknown right now.

    Collapsing the two is how a transient failure destroys data: the caller reads
    "no keys", writes a snapshot built from that, and the intact generation it could
    not read a moment ago is gone. So the distinction is carried in the type system
    rather than in a comment, and every caller has to decide what to do with it.
    """


def open_slot_snapshot_in(path: "Path") -> "tuple[list[object], dict[str, str]] | None":
    """The snapshot at *path*; ``None`` when it has no answer.

    ``None`` is absence or damage. A file that exists and could not be read raises
    :class:`OpenSlotsUnreadable`, because no return value can carry "unknown" without
    a caller mistaking it for "empty". Undecodable bytes are damage, not a failed read.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        logger.debug("%s is not valid UTF-8", path.name, exc_info=True)
        return None
    except OSError as exc:
        logger.debug("%s unreadable", path.name, exc_info=True)
        raise OpenSlotsUnreadable(f"{path.name} could not be read") from exc
    return open_slot_snapshot_of(text)


def read_open_slot_snapshot(
    config_dir: "Path",
) -> "tuple[list[object], dict[str, str], bool]":
    """The keys, transcript map, and whether the live open-tab set is known.

    The keys and transcript mapping always come from the SAME generation read. When
    the current file has no answer, the previous generation supplies both. A refused
    current read may still restore the previous generation, but ``known`` stays false
    so that stale fallback cannot license a pruning write.
    """
    try:
        current = open_slot_snapshot_in(config_dir / OPEN_SLOTS_FILE)
    except OpenSlotsUnreadable:
        current = None
        current_known = False
    else:
        # It ANSWERED. ``None`` here is "absent or damaged", which is a fact about
        # the live file, not a failure to learn one -- only the raise above is that.
        current_known = True
    if current is not None:
        keys, transcripts = current
        return keys, transcripts, True
    try:
        previous = open_slot_snapshot_in(config_dir / OPEN_SLOTS_PREV_FILE)
    except OpenSlotsUnreadable:
        logger.warning(
            "neither %s nor %s could be read; the open-tab set is unknown this boot",
            OPEN_SLOTS_FILE,
            OPEN_SLOTS_PREV_FILE,
        )
        return [], {}, False
    if previous is None:
        # Both generations answered, and the answer is that there is no set to
        # restore -- UNLESS the current file was the one we could not read, in which
        # case an absent aside says nothing about what the live file holds.
        return [], {}, current_known
    keys, transcripts = previous
    logger.warning(
        "%s holds no usable key list; restoring the open-tab set from %s (%d key(s))",
        OPEN_SLOTS_FILE,
        OPEN_SLOTS_PREV_FILE,
        len(keys),
    )
    # ``current_known``, not ``True``. The aside answering does not make the LIVE
    # set known, and the aside is a generation behind by construction: a current
    # file holding [A, B] whose read was refused, beside an aside holding [A], would
    # otherwise restore [A], call it authoritative, and let the next flush delete B
    # from a live file nobody ever managed to read. Restoring the stale set is still
    # right -- stale tabs beat absent ones -- but it must not license a prune.
    return keys, transcripts, current_known


def read_open_slot_focus(config_dir: "Path") -> "tuple[str, list[str]]":
    """The focused key and the visible keys ``open_slots.json`` recorded, or empty.

    Only orders the restore, so any damage (absent file, bad JSON, wrong types, a
    file written by an older build with neither field) answers empty and the order
    falls back to transcript recency. Entries are UNVALIDATED -- see
    :func:`_sanitize_open_slot_key`.
    """
    try:
        data = json.loads((config_dir / OPEN_SLOTS_FILE).read_text(encoding="utf-8"))
    except Exception:
        return "", []
    if not isinstance(data, dict):
        return "", []
    focus = data.get("focus")
    visible = data.get("visible")
    return (
        focus if isinstance(focus, str) else "",
        [k for k in visible if isinstance(k, str)] if isinstance(visible, list) else [],
    )


def _read_open_slot_focus() -> "tuple[str, list[str]]":
    """:func:`read_open_slot_focus` for the live config directory."""
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    return read_open_slot_focus(cp.config_dir())


def _build_kiro_model_map() -> dict[str, str]:
    """Map kiro-agent name/stem -> configured model, for legacy sessions.

    Sessions persisted before ``model`` was written into their metadata resolve
    their model by agent name instead, so both restore paths need this map.
    Factored out of ``_rehydrate_slot_from_history`` and
    ``restore_recent_sessions`` because the former rebuilt it *per restored
    slot* — re-globbing and re-parsing every agent JSON on each of N tabs to
    produce a byte-identical dict. Callers restoring many slots should build it
    once and pass it down (the ``kiro_model_map`` parameters of the restore paths
    in ``chat_persistence``).
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    try:
        return cp.agent_model_map(
            agents_dir=cp.kiro_agents_dir_path(),
            operation="chat_persistence",
            source="unknown",
        )
    except Exception:
        logger.debug("Failed to build kiro model map", exc_info=True)
        return {}


def _load_restore_cfg() -> "KiroCrewConfig | None":
    """Load the config the restore paths read, tolerating a broken file.

    Factored out so the async drivers can hoist it into a worker thread —
    ``KiroCrewConfig.load()`` reads and parses ``config.json`` from disk, which
    is exactly the kind of blocking I/O that must not run on the event loop
    during startup restore.
    """
    try:
        return KiroCrewConfig.load()
    except Exception:
        return None


class RestoreReads:
    """The files every chat of one startup restore reads alike, read once for all of them.

    One instance serves both passes, the open tabs and the recent sessions. Each method
    is BLOCKING on its first use, so the async drivers call them in a worker thread. A chat
    whose file is slow is read beside the next one, so two threads can be in here: then the
    config or the map is read twice, and the session tree once.
    """

    def __init__(self) -> None:
        self._cfg: "KiroCrewConfig | None" = None
        self._cfg_read = False
        self._model_map: dict[str, str] | None = None
        self._fold = threading.Lock()
        #: The first fold has ended, so the next ones cost nothing.
        self._folded = False
        self._fold_given_up = False

    def config(self) -> "KiroCrewConfig | None":
        """The config the slots are built with, or ``None`` when it does not load."""
        from kiro_crew.dashboard import (
            chat_persistence as cp,  # circular import: facade imports owners
        )

        if not self._cfg_read:
            self._cfg = cp._load_restore_cfg()
            self._cfg_read = True
        return self._cfg

    def model_map(self, meta: "Mapping[str, object]") -> dict[str, str]:
        """The agent-to-model map metadata line *meta* needs; empty when it needs none.

        Only a line with no ``model`` key is resolved by its agent's name, and building
        the map reads every agent spec, so the first such line builds it.
        """
        if "model" in meta:
            return {}
        if self._model_map is None:
            from kiro_crew.dashboard import (
                chat_persistence as cp,  # circular import: facade imports owners
            )

            self._model_map = cp._build_kiro_model_map()
        return self._model_map

    def session_tree(self, meta: dict) -> None:
        """Have the session tree folded for a line that names a creator.

        For :data:`FOLD_LIMIT_S` at most. A fold that does not end leaves the claim
        unconfirmed, as one that fails does, and no other chat waits for it again.
        """
        from kiro_crew.dashboard import (
            chat_persistence as cp,  # circular import: facade imports owners
        )

        if self._fold_given_up or not meta.get("created_by"):
            return
        if self._folded:
            cp._seed_session_tree(meta)
            return
        with history_patience.its_own_limit(), self._fold:
            if self._folded or self._fold_given_up:
                return
            fold = threading.Thread(
                target=contextvars.copy_context().run,
                args=(cp._seed_session_tree, meta),
                name="mc-restore-fold",
                daemon=True,
            )
            fold.start()
            fold.join(FOLD_LIMIT_S)
            self._folded = not fold.is_alive()
            if not self._folded:
                self._fold_given_up = True
                logger.warning(
                    "The session logs gave no answer within %.0fs; the workers among the "
                    "saved chats come back without their creator",
                    FOLD_LIMIT_S,
                )


def _read_open_slots_keys() -> list[object]:
    """Read and parse ``open_slots.json``, returning its raw ``keys`` list.

    Pure disk work with no slot state touched, so the async driver can hoist the
    whole thing into ``asyncio.to_thread``: inline, the read plus the JSON parse
    run on the event loop during startup.

    Entries are returned UNVALIDATED — the file is attacker-writable, so every
    caller must pass each one through :func:`_sanitize_open_slot_key` before it
    reaches path construction. Returns ``[]`` when neither the current file nor
    the previous generation holds a key list, which is the documented no-op.

    A file that holds no answer falls back to the previous generation through
    :func:`read_open_slot_snapshot`, whose generation reads use
    :func:`open_slot_snapshot_in`: the live file is rewritten in place every time
    the open-tab set changes, so a crash before its data blocks commit leaves a
    zero-length file in place of the whole working set, and reading that as "no
    tabs were open" is what makes the loss permanent.

    Drops the "was the set knowable" half of that read. Use
    :func:`_read_open_slots_snapshot` wherever a write may follow -- an empty list
    here can mean nobody looked successfully.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    # Through the facade, not as a bare global: tests rebind the snapshot read on
    # ``chat_persistence``, and an owner reading its own module global would answer
    # from the real disk while the test believes it patched the read.
    return cp._read_open_slots_snapshot()[0]


def _read_open_slots_snapshot() -> "tuple[list[object], dict[str, str], bool]":
    """Read the open-tab keys and transcript map from one generation."""
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    if runtime_fabric_on():
        from kiro_crew.dashboard import open_tabs_fabric  # noqa: PLC0415 -- on only

        return open_tabs_fabric.read(cp.config_dir())
    return read_open_slot_snapshot(cp.config_dir())


def _sanitize_open_slot_key(raw: object) -> str | None:
    """Fold one ``open_slots.json`` entry to a canonical slot key, or reject it.

    Single home for the screen both restore drivers apply, so the sync and async
    paths cannot drift on the security check.

    Defense-in-depth: slot keys flow into ``_history_key_for()`` -> filesystem
    path construction. ``open_slots.json`` is 0o600 so the threat is small, but a
    key smuggled in (symlink attack at write time or a separate vuln) could
    escape the sessions directory (e.g. ``"../../etc/passwd"``). Live-gateway
    slot keys never contain path separators; reject any that do and warn so an
    attempted breakout is visible, leaving the caller to restore the rest.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    if not isinstance(raw, str) or not raw:
        return None
    if "/" in raw or "\\" in raw:
        logger.warning("restore_open_slots: rejecting key with path separators: %r", raw)
        return None
    # Fold to the canonical (filename-charset) key. An on-disk snapshot may
    # carry a raw display-style key (e.g.
    # "Artifact: My Doc") alongside its sanitized twin — after folding, the
    # second form hits the caller's dedup guard instead of restoring a duplicate
    # sidebar session backed by the same transcript.
    return cp._normalize_slot_key(raw)


def _restored_agent_name(
    session_key: str, meta: dict, *, line_of: "tuple[ConversationLog, str] | None" = None
) -> str:
    """Restore the captured choice without changing member identity.

    History can retain a provisional agent after an interrupted switch. The
    canonical execution record is the committed choice; the runner verifies its
    namespace, revision and captured member/store assignment before use.
    An unreadable record leaves the transcript display intact, and the runner's
    strict read refuses execution rather than treating that display as authority.

    *line_of* is the log and the history key *meta* was just read from. When that is the
    session's own transcript, the record is taken from *meta* and the file is not opened again.
    """
    own_line = line_of is not None and _holds_record(*line_of, session_key)
    try:
        selected = session_agent_selection_name(session_key, line=meta if own_line else None)
    except UnknownMemoryStore:
        logger.warning("Could not read restored agent selection for %s", session_key, exc_info=True)
        selected = None
    agent = meta.get("agent")
    if selected and isinstance(agent, str) and agent and agent != selected:
        if _member_record_runs_another_template(session_key, agent):
            return agent
        # The record is canonical and the line is editable by the session's own
        # file tools, so the record still wins; say so instead of choosing silently.
        logger.warning(
            "Session %s: saved agent %r disagrees with its recorded selection %r; "
            "restoring the recorded selection",
            session_key,
            agent,
            selected,
        )
    return selected or (agent if isinstance(agent, str) else "")


def _holds_record(log: ConversationLog, history_key: str, session_key: str) -> bool:
    """Whether transcript *history_key* of *log* is the file *session_key*'s record is in."""
    from kiro_crew.history_files import _sessions_dir, transcript_stems

    same_file = transcript_stems(history_key)[0] == transcript_stems(session_key)[0]
    return same_file and log._dir == _sessions_dir()


def _seed_session_tree(meta: dict) -> None:
    """Fold the crew log before a restore checks *meta*'s ``created_by``. Blocking.

    The restore reads that claim against the crew log's creation records with no
    I/O, and a tree not folded yet confirms nothing, so a worker restored at boot
    would come back with no creator. Idempotent and cheap after the first fold;
    never raises, so a fold that fails leaves the claim unconfirmed.
    """
    if not meta.get("created_by"):
        return
    try:
        from kiro_crew.crew_log import emit as crew_log_emit

        if not crew_log_emit.enabled():
            return
        from kiro_crew.crew_log.session_tree_projection import projection

        projection().ensure_seeded()
    except Exception:
        logger.debug("session tree could not be folded for a restore", exc_info=True)


def _member_record_runs_another_template(session_key: str, agent: str) -> bool:
    """Whether *agent* names an id-less member worker's committed template.

    ``session_create`` keeps an id-less creator's member selection and gives
    its worker a different ``template_id``. The transcript agent is used only
    when it resolves to that recorded template; an interrupted switch can leave
    a provisional agent on the transcript even for an existing worker. Any read
    or resolve failure keeps the record's selection and member identity intact.
    """
    from kiro_crew.config.loader import member_template_id, resolve_agent_bindings
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.execution_context import _same_agent

    try:
        execution = cp.read_session_execution(session_key)
        if (
            execution is None
            or execution.member_id is not None
            or execution.selection_kind != "member"
            or not execution.selection_name
        ):
            return False
        cfg = KiroCrewConfig.load()
        member = cfg.agents.get(execution.selection_name)
        if member is None or _same_agent(member_template_id(member), execution.template_id):
            return False
        if _same_agent(agent, execution.template_id):
            return True
        alias = cfg.agents.get(agent)
        if alias is not None and _same_agent(member_template_id(alias), execution.template_id):
            return True
        bindings = resolve_agent_bindings(
            cfg, agent, selection_kind="template", validate_memory_files=False
        )
        return bindings.requested_resolved and _same_agent(
            bindings.kiro_agent, execution.template_id
        )
    except (UnknownMemoryStore, LookupError, StopIteration, ValueError, OSError):
        return False


def _deletion_during_read(
    conv_log: ConversationLog,
    history_key: str,
    pre_meta: dict,
    pre_messages: list[dict] | None,
) -> str | None:
    """Was *history_key* deleted (or deleted-and-recreated) during a prefetch?

    Returns a short reason for logging, or ``None`` when it is safe to build.

    Offloading a transcript read opens a window an atomic on-loop read-then-build
    does not have: ``ConversationLog.delete_session``
    leaves **no tombstone** — its own docstring notes that once the delete
    releases the lock "a concurrent writer can recreate the session" — so a slot
    published from content we already hold rewrites, on its next flush, a file
    the user permanently deleted. The dashboard's HTTP listener is bound before
    startup restore runs (``_start_site`` precedes it in ``start_dashboard``), so
    a user delete really can land inside this window.

    This is the guard the chat-resume handler already applies after its own read
    for exactly this reason; the logic is mirrored here rather than reinvented, so
    both surfaces refuse on the same evidence.

    MUST be called synchronously, on the loop, with no suspension point between
    it and the build it gates — an await in between would reopen the window it
    closes.

    Two arms, and the asymmetry in each is deliberate:

    * **absence** — ``get_metadata_status``, never ``get_metadata``: the latter
      returns ``{}`` for both "deleted" and "unreadable", and reading an
      unreadable metadata line as a deletion would discard a LIVE session. On an
      unreadable read this returns ``None`` (build), because refusing is the
      destructive direction here.
    * **identity** — the delete leaves no tombstone, so a delete-then-RECREATE
      inside the window leaves a NON-EMPTY metadata dict belonging to a NEW
      conversation. Existence alone reads that as "still here" and would publish
      a slot holding the OLD transcript, whose flush overwrites a session the
      user is actively using — worse than the first arm, because the data
      destroyed is live. ``created_at`` is the discriminator: every path that
      MINTS a metadata line stamps it, while a rewrite/compaction carries it
      through verbatim, so this does not fire on a legitimate rewrite.

    ``created_at`` ABSENT on either side falls through to building rather than
    refusing: refusing would reject every transcript whose metadata predates the
    field, a visible break for real users, to close a narrow race.

    The existence witness is the UNION of the pre-read metadata and the
    transcript, so a metadata-only session (a metadata line with no messages,
    which ``update_metadata`` creates on upsert) is not silently unguarded.
    """
    post_meta, readable = conv_log.get_metadata_status(history_key)
    if not readable:
        return None
    if not (pre_meta or pre_messages):
        # Never existed when we looked — an absent key is a new conversation,
        # not a deletion.
        return None
    if not post_meta:
        return "deleted"
    pre_identity = pre_meta.get("created_at")
    post_identity = post_meta.get("created_at")
    if pre_identity and post_identity and pre_identity != post_identity:
        return "deleted and recreated"
    return None


def _reconcile_mcp_app_claims(slot: _ChatSlot, claims: list[set[str]]) -> None:
    """Recover app flags whose claim reached disk but whose row flag did not.

    A gateway death between ``_take_claim``'s sidecar write and the slot save
    that would have persisted ``meta["mcp_app"]`` leaves a SPENT claim on an
    unflagged row, so the app is gone with nothing saying it existed. Nothing
    else recovers it: the in-turn recovery is in ``handle_tool_result``, whose
    only caller is the live turn path, and the marker that would let a replay
    re-detect it was stripped before the row was written.

    Best-effort by construction. It is a display flag, not state anything else
    reads, so a failure here must leave the restore itself untouched -- a session
    that loads without a notice is the state we already had, while a restore that
    raises loses the whole transcript.

    Two phases, split the way every restore path splits: *claims* is read on
    a worker thread by :func:`_read_mcp_app_claims` and handed in, while this half
    only touches memory and is safe on the loop. Call it AFTER the restore has
    marked the slot clean -- a recovered flag has to leave it dirty again, since
    the sidecar it came from is swept at its TTL and an unsaved recovery is a
    notice lost for good.
    """
    try:
        if mcp_apps_render.apply_claimed_rows(claims, slot.messages):
            slot._dirty = True
    except Exception:
        logger.debug("mcp-apps claim reconcile failed for %s", slot.key, exc_info=True)


def _read_mcp_app_claims(session_key: str) -> list[set[str]]:
    """One row group per spent claim for *session_key*, read from the spool.

    Grouped rather than flattened: each claim is one app occurrence and only the
    grouping says which rows belong to which, so a flat set would let one
    occurrence's lead marker suppress another's after a reset reissued a call id.

    Takes the KEY, not a slot, because one caller has no slot yet: the targeted
    rehydration must read the spool in its prefetch phase, before the slot exists
    at all. Every caller must pass the CANONICAL producing-session key -- what
    ``effective_session_key`` answers for a built slot and ``session_key_for`` for
    a name plus its persisted link -- since the claim records that key and the bare
    slot key every other chat event routes on matches nothing here, recovering
    nothing in silence.

    This is the FILESYSTEM half, so a loop-affine caller must hand it to a worker
    thread (:func:`_recover_mcp_app_claims_async`). Best-effort: an unreadable
    spool returns nothing to recover rather than failing a restore.
    """
    try:
        return mcp_apps_render.load_claimed_row_groups(session_key)
    except Exception:
        logger.debug("mcp-apps claim read failed for %s", session_key, exc_info=True)
        return []


def _recover_mcp_app_claims(slot: _ChatSlot) -> None:
    """Recover app flags for *slot*, reading the spool inline.

    For the restore drivers whose reads are inline by construction -- the
    generator behind :func:`restore_open_slots` and its recent-sessions twin. A
    loop-affine driver must use :func:`_recover_mcp_app_claims_async` instead, or
    it stalls the gateway on a spool scan.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    _reconcile_mcp_app_claims(slot, cp._read_mcp_app_claims(effective_session_key(slot)))


def _is_app_owned_channel_row(meta: dict, history_key: str) -> bool:
    """A persisted row an APP owns whose conversation is a channel thread.

    The two cannot go together: a channel thread is the person's conversation,
    and ``get_or_create_slot`` refuses to bind an app-owned slot to one. A row
    of this shape is the artifact of the earlier auto-bind (an app naming its
    slot after a channel stem) and is not surfaced — restoring it would load the
    channel transcript into an app's slot. Its file is left untouched, and the
    skip is logged so a session that stops appearing at boot can be traced.
    """
    if not str(meta.get("app") or ""):
        return False
    linked = str(meta.get("linked_session_key") or "")
    if is_channel_session_key(history_key) or (bool(linked) and is_channel_session_key(linked)):
        logger.warning(
            "restore: not surfacing app-owned row %s (app=%s, linked=%s) — a channel "
            "thread is never an app's slot; the file is left as is",
            history_key,
            str(meta.get("app") or "")[:64],
            linked[:64] or "-",
        )
        return True
    return False


def reopened_link(log: ConversationLog | None, slot_key: str, history_key: str) -> tuple[str, str]:
    """The link *history_key*'s line names, and the one its reopen as *slot_key* takes. Blocking.

    The second is ``""`` where either side has a sandbox floor
    (``chat_sandbox_floor.link_refused``): the chat then opens on its own session, as a
    restart opens it. Where that cannot be told, the ``OSError`` fails the reopen: the chat
    stays closed and keeps its link. The caller compares the first with the line it opens.
    Both are ``""`` with no *log*, for a caller that restores no link.
    """
    from kiro_crew.chat_sandbox_floor import link_refused
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    line = log.get_metadata(history_key) if log is not None else {}
    link = str(line.get("linked_session_key") or "")
    if link and link_refused(link, _history_key_for(slot_key), history_key):
        cp._refuse_foreign_link(history_key, link)
        return link, ""
    return link, link


def is_cron_link(link: str) -> bool:
    """Whether a tab's own *link* is a ``cron:`` key: a job's tab, never a channel's.

    The open-tab restore and the History reopen both read it. Such a tab is never
    channel-origin, even when its line says so: the flag is a once-flag every save
    keeps, so a cron tab's line can carry it from a wrong earlier read, and the chat
    list and the channel checks would then treat the job's tab as a channel's for
    good.
    """
    return link.startswith("cron:")


def is_task_review_link(link: str) -> bool:
    """Whether a tab's own *link* is a ``taskrunner:`` key: a task's review tab, never a channel's.

    The History reopen reads it beside :func:`is_cron_link`. A review tab links the
    session minted for it, so a reopen finds a link on the line that names no
    channel's conversation.
    """
    return link.startswith("taskrunner:")


def marks_channel(meta: dict[str, Any], slot_key: str, link: str) -> bool:
    """Whether the saved line *meta* of chat *slot_key*, with its *link*, is a channel's.

    The caller rules out a job's or a task's own link first. A link to the chat itself
    is not a channel's: a workflow's result tab saves into the chat that started the
    run, and leaves that link on the chat's line.
    """
    from kiro_crew.dashboard import chat_persistence as cp

    return bool(meta.get("channel_origin") or (link and link != cp.session_key_for(slot_key)))


def _recent_session_slot_name(key: str) -> str | None:
    """Map a ``list_sessions()`` key to its dashboard slot name, or skip it.

    The name is the one the slot gets (``_normalize_slot_key``). A file stored under an old
    name (``dashboard_dashboard_<name>``, ``dashboard_café``) shares it with the tab it would
    open as, so a caller that asks whether that tab is open finds it.

    Returns ``None`` for a key this restore path does not own. Channel-born
    sessions are restored by ``channel_slot_reconciler``, which reads their
    transcripts in an executor — pulling them in here would put a large
    transcript's read in front of the whole gateway at startup. Nor does it own an old copy
    of a Bot's thread: that thread opens from its own file only.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.members import DM_SLOT_KEY_PREFIX

    if not key.startswith(("dashboard:", "dashboard_")):
        return None
    name = cp._normalize_slot_key(key)
    if name.startswith(DM_SLOT_KEY_PREFIX) and name != key[len("dashboard_") :]:
        return None
    return name
