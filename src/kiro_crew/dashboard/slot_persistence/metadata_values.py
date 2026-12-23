"""What a metadata-line value must satisfy before a restored slot takes it.

The session metadata line is a file the agent's own tools can write, so each value a
read takes back from it is checked here first: the title state is redacted for
display and its provenance and refresh budget rebuilt, the compaction threshold and
the turn time limit are clamped to their ranges, the dismissed source links are
re-validated and capped, a retired mode comes back as plain chat, the model and
effort are canonicalised and re-validated, a fork child's parent key and fork
point are bounded, the app-agent binding is held to its ``<app>/<agent>`` shape, and
a remote-executor marker is kept even beside a broken binding (fail closed), and
a persisted link naming another transcript is refused and audited, and a claimed
creator is kept only when the crew log's creation records back it.
``metadata_codec``'s field table calls these from its readers;
``channel_slots`` and the History resume reach the model restore through it too.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from kiro_crew import model_registry
from kiro_crew.config.loader import (
    AUTOCOMPACT_PCT_MAX,
    AUTOCOMPACT_PCT_MIN,
    CHAT_TURN_TIMEOUT_MAX,
    CHAT_TURN_TIMEOUT_MIN,
)
from kiro_crew.dashboard.chat_title import (
    _TITLE_ORIGINS,
    _counts_as_user_turn,
    _rehydrated_refresh_mark,
)
from kiro_crew.dashboard.chat_utils import _normalize_model, slot_transcript_key
from kiro_crew.dashboard.slot_buffers import (
    MAX_FORK_PARENT_KEY_CHARS,
    bounded_transcript_created_at,
)
from kiro_crew.dashboard.state import _MAX_DISMISSED_SOURCE_LINKS

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot

logger = logging.getLogger("kiro_crew.dashboard.chat_persistence")


#: Retired session modes. A slot persisted under one of these comes back as a
#: PLAIN chat: the transcript is untouched and still renders; there is no
#: mode-specific dispatch for it, because the mode itself is gone.
#:
#: ``crew`` — Crew Mode (one session fanning topics out to sub-sessions),
#: retired in favour of the Crew Members page. Its durable store under
#: ``<data home>/crew/`` is neither read nor deleted here; the transcript is
#: the user's record and the store held only routing state.
#:
#: ``orchestrator`` — chat Autopilot mode (a planned, staged run), retired
#: without a replacement. Its stage result files are neither read nor deleted.
_RETIRED_MODES: frozenset[str] = frozenset({"crew", "orchestrator"})


def _rehydrate_title_origin(titled: bool, stored: object) -> str:
    """Resolve a rehydrated slot's title origin from persisted metadata.

    Mirrors how ``_titled`` is derived from the presence of a persisted title,
    so "a manual rename is final" survives a reload. A recognized stored
    ``title_origin`` is used verbatim. A titled slot with NO stored origin is a
    LEGACY session written before the field existed: treat it conservatively as
    ``"user"`` so the background title refresh never rewrites what might be a
    manual rename. An untitled slot has no origin.
    """
    if not titled:
        return ""
    if isinstance(stored, str) and stored in _TITLE_ORIGINS:
        return stored
    return "user"


def _rehydrate_title_refresh_mark(stored: object) -> int:
    """Resolve the persisted refresh mark; unknown/invalid values mean 0."""
    if isinstance(stored, int) and not isinstance(stored, bool) and stored > 0:
        return stored
    return 0


def _rehydrate_title_low_signal(stored: object) -> bool:
    """Resolve the persisted low-signal flag; absent/invalid means False.

    A legacy session written before the field existed rehydrates as False —
    the conservative default, since re-arming the early refresh on old
    sessions would spend one-liner calls their budget never accounted for.
    """
    return stored is True


def _rehydrate_slot_title(
    slot: _ChatSlot,
    raw_title: str,
    *,
    titled: bool,
    metadata: Mapping[str, object],
) -> None:
    """Restore the complete persisted title state through one contract.

    Titles may be model-authored, so display redaction must happen before the
    value reaches the slot. Keeping provenance and refresh-budget restoration
    beside that assignment prevents hydration paths from restoring only part
    of the title state.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.mrkdwn_title import (
        is_slack_session_key,
        slack_title_text,
        stored_title_is_mrkdwn,
    )

    if is_slack_session_key(getattr(slot, "key", "") or "") and stored_title_is_mrkdwn(
        raw_title, metadata.get("title_origin")
    ):
        # A Slack tab's stored title may be one an earlier build wrote raw from
        # the first message (``<https://…|gi``); read as plain text, the same
        # read the session catalog gives it. Idempotent, so a clean title is kept.
        raw_title = slack_title_text(raw_title)
    safe_title, _ = cp.redact_exfiltration_urls(raw_title)
    safe_title, _ = cp.redact_credentials(safe_title)
    slot.title = safe_title
    slot._titled = titled
    slot._title_origin = _rehydrate_title_origin(titled, metadata.get("title_origin"))
    slot._title_refresh_mark = _rehydrate_title_refresh_mark(metadata.get("title_refresh_mark"))
    slot._title_low_signal = _rehydrate_title_low_signal(metadata.get("title_low_signal"))


def _rebase_rehydrated_refresh_mark(slot: _ChatSlot) -> None:
    """Re-base the restored refresh mark against the user rows the loader kept.

    Runs once per read, AFTER its message window is appended and its local-turn
    marker is reconciled (:meth:`AppliedMeta.settle` keeps that order): the
    reconcile can re-append an opening row the periodic flush never wrote, and
    the mark must match the window the next turn counts over.
    The window is the latest 500 rows, so the slot's user count restarts below the
    count the persisted mark was taken at, and the opt-in refresh cadence
    (``dashboard.title_refresh_every_turns``) would otherwise stay silent until
    the count climbed past that mark again. Counts user turns over
    ``slot.messages`` with ``maybe_refresh_title``'s own predicate
    (``chat_title._counts_as_user_turn``), so the two agree on what a turn is.
    See ``chat_title._rehydrated_refresh_mark`` for the floor that keeps a spent
    built-in milestone spent.
    """
    if not slot._title_refresh_mark:
        return
    user_count = sum(1 for m in slot.messages if _counts_as_user_turn(slot, m))
    slot._title_refresh_mark = _rehydrated_refresh_mark(slot._title_refresh_mark, user_count)


def _validate_autocompact_pct(raw: object) -> float | None:
    """Return *raw* as a threshold percent within the documented range, else None.

    Restore-path twin of the endpoint validation: a tampered or corrupted
    metadata file must not seed an override that can never fire (over the max)
    or that thrashes compaction (under the min). Out-of-range finite values
    clamp — matching how the loader treats the global knob — while
    non-numeric/NaN values are discarded.
    """
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            value = float(raw)
        except OverflowError:
            # An int too large for a float; a corrupted metadata file must not
            # abort the restore path.
            logger.warning("Discarding oversized persisted autocompact_pct")
            return None
        if math.isnan(value):
            logger.warning("Discarding NaN persisted autocompact_pct")
            return None
        return min(max(value, AUTOCOMPACT_PCT_MIN), AUTOCOMPACT_PCT_MAX)
    if raw is not None:
        logger.warning("Discarding invalid persisted autocompact_pct: %r", raw)
    return None


def _validate_turn_timeout_secs(raw: object) -> int | None:
    """Return *raw* as a turn time limit in whole seconds within range, else None.

    Restore-path twin of the endpoint validation, on a line the agent's own
    tools can write: an integer outside the global setting's range clamps to
    it, the way the loader treats ``agent.chat_turn_timeout_secs``, and anything
    that is not an integer (a bool, a float, a string) is discarded so the
    session follows the global limit.
    """
    if isinstance(raw, int) and not isinstance(raw, bool):
        return min(max(raw, CHAT_TURN_TIMEOUT_MIN), CHAT_TURN_TIMEOUT_MAX)
    if raw is not None:
        logger.warning("Discarding invalid persisted turn_timeout_secs: %r", raw)
    return None


def _restore_dismissed_source_links(slot: "_ChatSlot", raw: object) -> None:
    """Rehydrate the per-slot dismissed source-link identity set from metadata.

    History JSONL is a file an attacker with disk access could tamper, and these
    keys feed the derivation filter that decides which chips a client sees, so
    each entry is re-validated against the canonical serialized-identity grammar
    before it is trusted. A malformed entry is dropped rather than aborting the
    restore -- a corrupt suppression key can only ever fail to match a real
    identity, so dropping it is safe and fails toward showing the chip.
    """
    if not isinstance(raw, list):
        # The transcript being loaded records no dismissals, so the slot has
        # none: clear rather than return, or a set left over from a previous
        # binding of a reused slot object would survive a rebind and suppress
        # unrelated links on the new transcript. Hydration is authoritative —
        # the slot's dismissed set always reflects the transcript it now shows.
        slot._dismissed_source_links = set()
        slot._dismissed_hydrated = True
        slot.invalidate_source_links()
        return
    # Function-local to avoid a circular import: source_providers imports from the
    # dashboard state/handler layer this module also serves. Same lazy-import
    # convention the handlers use for source_providers.
    from kiro_crew.dashboard.source_providers.contract import is_valid_source_identity_key

    # Enforce the same named ceiling the add site does, DURING iteration, so a
    # tampered or oversized on-disk line cannot make us materialize an unbounded
    # valid-key list before slicing. Stop retaining once the cap is reached, but
    # keep COUNTING the valid keys past it so the drop is said out loud once per
    # restore -- the ``a-bound-bounds-every-field-it-retains`` contract requires
    # a bounded retention to report its overflow, exactly as
    # ``_capped_dismissed_line`` does on the write side. Keeping the first
    # _MAX_DISMISSED_SOURCE_LINKS valid keys and dropping the rest only ever
    # fails toward SHOWING a chip, never toward hiding an unrelated one.
    bounded: set[str] = set()
    dropped = 0
    for key in raw:
        if not is_valid_source_identity_key(key):
            continue
        if len(bounded) < _MAX_DISMISSED_SOURCE_LINKS:
            bounded.add(key)
        else:
            dropped += 1
    if dropped:
        logger.warning(
            "dismissed_source_links restore truncated by %d to the %d cap",
            dropped,
            _MAX_DISMISSED_SOURCE_LINKS,
        )
    slot._dismissed_source_links = bounded
    slot._dismissed_hydrated = True


def _restore_source_links_off(slot: "_ChatSlot", meta: Mapping[str, Any]) -> None:
    """Take the session's chips-off switch from a READABLE metadata line.

    For a binder that re-creates a slot and reads its line by hand instead of
    through the codec's restore (the cron, channel and workflow binders). A truthy
    value reads as on, as the codec's own reader takes it.
    """
    slot.source_links_off = bool(meta.get("source_links_off"))
    slot._source_links_off_hydrated = True


def _mark_source_links_off_unread(slot: "_ChatSlot") -> None:
    """Mark a re-bound slot's chips-off switch as held only on disk.

    The in-memory value may be a reused slot object's from another transcript, so
    it is cleared. Until :func:`_restore_source_links_off` runs, the slot's saves
    write the stored value back (``metadata_line.source_links_off_fold``), never
    this one.
    """
    slot.source_links_off = False
    slot._source_links_off_hydrated = False


def _restored_mode(raw: object) -> str:
    """The mode a persisted slot comes back with, or "" for plain chat.

    Maps a :data:`_RETIRED_MODES` value to "" rather than refusing the restore:
    the session and its history are still the user's, the mode that once
    dispatched them is not. Anything that is not a non-empty string is "" too,
    which matches what the old ``if meta.get("mode")`` guard admitted.
    """
    if not isinstance(raw, str) or not raw:
        return ""
    if raw in _RETIRED_MODES:
        return ""
    return raw


def _restore_model_fields(slot: Any, meta: dict, *, cfg: Any, effort_marker: bool = False) -> bool:
    """Apply the persisted ``model``, ``reasoning_effort`` and ``effort_overlay_clear`` to *slot*.

    Shared by every path that hydrates a slot from a transcript -- the two
    restart reads (through :func:`apply`), History resume, and channel surfacing
    (:func:`kiro_crew.dashboard.channel_slots.surface_channel_session`) -- so
    they cannot drift apart.
    A path that skips this leaves ``slot.model`` empty, and the next save
    writes that empty value over the model the user picked.

    *cfg* is the already-loaded restore config, or None. Its provider
    canonicalizes a pre-migration claude_code provider id to the dropdown
    key (no-op for other providers); it is read only when a model is set.
    *effort_marker* is the off-loop ``_has_validated_effort_marker`` read for
    this effort value. The effort allowlist is process state that stays on
    ``chat_persistence``, so the check is made there.
    Returns True when the metadata carried a model. False also covers a
    ``model`` of ``""``, a slot that follows the default, so a caller that falls
    back to the agent's model must check that the key is absent. A line read here,
    ``""`` included, is the tab's model choice; an empty *meta* is an unread line.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.dashboard.transcript_binding import mark_model_read

    if meta:
        mark_model_read(slot)
    raw_model = meta.get("model")
    # Metadata is agent-writable: a non-string model is dropped, not hashed.
    has_model = isinstance(raw_model, str) and bool(raw_model)
    if has_model and isinstance(raw_model, str):
        provider = cfg.agent.provider if cfg else ""
        slot.model = model_registry.canonicalize_for_provider(_normalize_model(raw_model), provider)
    # `jev_route` is deliberately not read here: it is an owner pick that can
    # spend money, and transcript metadata is agent-writable.
    if meta.get("reasoning_effort"):
        slot.reasoning_effort = cp._validate_reasoning_effort(
            meta["reasoning_effort"], persisted_marker=effort_marker
        )
    # Only a literal true: the line is agent-writable, and a forged mark can do no
    # more than clear one start's workspace level before the slot's own is written.
    if meta.get("effort_overlay_clear") is True:
        slot._effort_overlay_clear = True
    return has_model


# ── Fork point ─────────────────────────────────────────────────────────────────
# A fork child records the parent row the cut sits after (its ``meta.mid`` and
# ``ts``) and the direction. ``chat_fork`` bounds them when it records them and
# the codec bounds them when it reads the line back, through the one bound here,
# because both the parent transcript and the child's line are agent-writable.

#: Minted row ids are well under this; a timestamp is shorter still.
FORK_POINT_MAX_CHARS = 128
FORK_DIRECTIONS = frozenset({"head", "tail"})


def fork_point_text(value: object) -> str | None:
    """*value* as a fork-point id or timestamp, or None when it is not one."""
    if isinstance(value, str) and 0 < len(value) <= FORK_POINT_MAX_CHARS:
        return value
    return None


def fork_direction(value: object) -> str | None:
    """*value* as a fork direction, or None. The type check comes first: a list is unhashable."""
    return value if isinstance(value, str) and value in FORK_DIRECTIONS else None


def _restore_fork_lineage(slot: _ChatSlot, meta: dict) -> None:
    """Restore a bounded fork parent key and its transcript identity.

    ``forked_from_created_at`` is that transcript's ``created_at``: a merge back
    checks a chat on the parent's key against it.
    """
    forked_from = meta.get("forked_from")
    if not isinstance(forked_from, str) or not forked_from:
        if "forked_from" in meta:
            logger.warning("Discarding invalid persisted forked_from: %r", forked_from)
        return
    if len(forked_from) > MAX_FORK_PARENT_KEY_CHARS:
        logger.warning(
            "Discarding invalid persisted forked_from of %d characters", len(forked_from)
        )
        return
    slot.forked_from = forked_from
    slot.forked_from_created_at = bounded_transcript_created_at(meta.get("forked_from_created_at"))


def first_row_created_at(r: Any) -> str:
    """The creation time of a line with no ``created_at``: its transcript's first row's.

    *r* is a ``metadata_codec`` read. Only a line the slot read off disk is
    answered, from the file it came from, so the chat lists one time on every
    reopen and restart, and its first save stores it (a save keeps the slot's time
    for a line that has none). An async reader answers it off the loop and hands
    it over as the purpose's ``first_row_at``; ``None`` reads it here.
    """
    if not r.slot._disk_meta_observed:
        return ""
    if (prefetched := getattr(r.purpose, "first_row_at", None)) is not None:
        return str(prefetched)
    key = (
        getattr(r.purpose, "history_key", "")
        or getattr(r.purpose, "transcript_key", "")
        or slot_transcript_key(r.slot.key)
    )
    return first_row_time(getattr(r.state, "conversation_log", None), key, r.meta)


def first_row_time(log: Any, key: str, meta: Mapping[str, Any]) -> str:
    """The time of the first message row of *key*'s transcript, when its line *meta*
    has no ``created_at``. BLOCKING: it reads the file.

    Offset-aware, a naive row time read as local time, as :func:`transcript_sort_key`
    reads it; "" for a line with a ``created_at``, or when no first row has a
    readable time.
    """
    if not meta or meta.get("created_at") or not callable(getattr(log, "_path", None)):
        return ""
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.jsonl_util import bounded_records
    from kiro_crew.transcript_count import message_row

    try:
        path = log._path(key)
        with open(path, "rb") as handle:
            rows = (message_row(line) for line in bounded_records(handle, path))
            first = next((row for row in rows if row is not None), {})
        stamp = first.get("ts")
        bucket, seconds = cp.transcript_sort_key(stamp) if isinstance(stamp, str) else (1, 0.0)
        return "" if bucket else datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (OSError, TypeError, ValueError, OverflowError, RecursionError):
        return ""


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


def _restore_app_agent_owner(slot: _ChatSlot, meta: Mapping[str, Any]) -> None:
    """Restore ``app_agent_owner`` when it has the ``<app>/<agent>`` shape."""
    # "<app>/<agent>": the app-owned agent binding a palette command stamped.
    owner = meta.get("app_agent_owner")
    if not isinstance(owner, str):
        return
    app, sep, agent = owner.partition("/")
    if sep and app and agent and "/" not in agent:
        slot.app_agent_owner = owner


def _restore_executor(slot: _ChatSlot, meta: Mapping[str, Any]) -> None:
    """Restore the remote-executor marker and the valid halves of its binding."""
    # The marker is restored INDEPENDENTLY of its target fields. The line is a
    # file, so a truncated write or a hand-edit can leave ``executor="remote"``
    # without a valid instance_id / remote_slot. Dropping the marker then would
    # fail OPEN: the session would come back local and run the crew's turn on
    # THIS machine. Fail CLOSED instead: keep the marker, populate only the valid
    # target fields, and let the incomplete-binding guards refuse the send.
    if meta.get("executor") != "remote":
        return
    slot.executor = "remote"
    instance_id, remote_slot = meta.get("instance_id"), meta.get("remote_slot")
    if isinstance(instance_id, str) and instance_id:
        slot.instance_id = instance_id
    if isinstance(remote_slot, str) and remote_slot:
        slot.remote_slot = remote_slot


def _restore_created_by(slot: Any, meta: Mapping[str, Any]) -> None:
    """Restore the line's ``created_by`` claim onto *slot*, fenced unless the crew log backs it."""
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
    claimed = meta.get("created_by")
    if claimed:
        # circular import: session control imports the chat persistence facade.
        from kiro_crew.dashboard.session_control_parts.caller_access import (
            UNATTENDED_SLOT_PREFIXES,
            creators_loading,
        )
        from kiro_crew.dashboard.session_control_parts.session_revive import (
            UNVERIFIED_CREATOR,
            _creation_parent,
        )
        from kiro_crew.dashboard.slot_ownership import CRON_CREATOR_PREFIX

        claimed = str(claimed)
        if claimed.startswith(CRON_CREATOR_PREFIX):
            verified = not slot.key.casefold().startswith(UNATTENDED_SLOT_PREFIXES)
            settled = True
        else:
            verified = _creation_parent(slot.key) == claimed
            settled = not creators_loading()
        slot._created_by = claimed if verified else UNVERIFIED_CREATOR
        # A fence here is a verdict on what the tree held at THIS moment. The tree can
        # learn the creation record later in the same process, so the claim is kept for
        # ``session_revive.reconfirm_restored_creators``, which re-checks it on each tree
        # change and lifts the fence only when the crew log names this creator. A creator
        # confirmed while the tree is still being read keeps its claim too, and the same
        # check fences the slot again if the whole tree names another one.
        slot._unconfirmed_creator = "" if verified and settled else claimed
        # A worker a Bot's own thread created is thread-born (``members.worker_conducts``);
        # only the verified creator says so, so an unverified claim marks nothing here,
        # and ``reconfirm_restored_creators`` marks it if the tree confirms it later.
        from kiro_crew import members as members_mod  # imported late: members imports artifacts

        members_mod.note_worker_lineage(slot.key, slot._created_by)
        # A mode a person set on this session lived in memory and did not survive,
        # so the session follows its creator's next mode change again. A raise
        # still needs the crew log's creation record (``approval_inheritance``).
        slot._posture_inherited = True
