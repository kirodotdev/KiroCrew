"""Steps that build a dashboard turn's prompt around the user's message, and the prompt
and skill mentions it expands.

The prompt phase ``_turn_build_prompt`` runs the steps in order and makes the
ContextBuilder call; each step reads what it is handed and returns what it adds. The
context-composition record is written in ``_turn_dispatch_gates``, once the gates pass.
When the turn ends, ``_turn_settle_debts`` settles what it owed its prompts: the replay,
the re-injection flag, the skill bodies, the first-turn history debt, the pinned-memory
intro and reminder, and the drained sub-agent notices. Ahead of a cold start's
session-start build, ``_prewarm_startup_query``
starts the first message's embedding and memory reads on the recall pool.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import turn_timing
from kiro_crew.agent_discovery import served_provider_label
from kiro_crew.context import (
    discard_memory_prefetch,
    prepare_store_vectors,
    reserve_memory_prefetch,
)
from kiro_crew.context_assembly.turn import recall_query
from kiro_crew.dashboard.chat_folders import _resolve_folder_steering_dirs, slot_steering_principal
from kiro_crew.dashboard.chat_tag_grants import refresh_cache as refresh_tag_grants_cache
from kiro_crew.dashboard.chat_tags import resolve_board_tags
from kiro_crew.dashboard.chat_utils import (
    _AUTO_RESUME_MSG,
    _BUSY_RECOVER_MSG,
    _CONN_RECOVER_MSG,
    _MANUAL_RESUME_MSG,
    _apply_incognito_prefix,
    user_text_span,
)
from kiro_crew.dashboard.handlers import _prompt_read_within_root
from kiro_crew.dashboard.responsive_chat import RESPONSE_GUIDANCE, _held_row
from kiro_crew.executors import (
    EmbedAdmissionTimeout,
    acquire_embed_admission,
    run_in_embed_pool,
)
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.messaging.dispatch import (
    consume_reinjection,
    rearm_reinjection,
    reinjection_landed,
    rollback_skill_bodies,
)
from kiro_crew.prompt_segments import SOURCE_INJECTED, SOURCE_USER, SegmentedPrompt, segments_of
from kiro_crew.requested_start_agent import requested_start_agent
from kiro_crew.session_context_scope import build_kwargs as _context_scope_kwargs
from kiro_crew.slack.turn_requester import end_goal_checkin
from kiro_crew.user_json import wide_bom_reason

if TYPE_CHECKING:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard import desktop_run
    from kiro_crew.dashboard.chat_runner import (
        _STARTUP_QUERY_PREWARM_SECS,
        MAX_PROMPT_BYTES,
        STOP_REASON_CANCELLED,
        STOP_REASON_END_TURN,
        DashboardState,
        _ChatSlot,
        _find_prompt,
        _get_skills,
        _maybe_inject_persona,
        _MemoryUnavailable,
        _share_as_drive,
        capabilities_of,
        context_omissions,
        embed_startup_query,
        injection_receipts,
        is_sensitive_path,
        logger,
        memory_usage,
        prefetch_session_memory,
        sel,
        session_skill_globs,
        validate_file_path,
    )
    from kiro_crew.dashboard.chat_turn.background_compaction import (
        _background_seed_replay,
        _bg_compact_covers,
        _bg_compact_delta,
        _bg_compact_digest_matches,
        _bg_compact_held_rows,
        _drop_background_seed,
        _reject_background_seed,
        _replay_background_boundary,
        _spend_background_seed,
        _take_background_seed,
    )
    from kiro_crew.dashboard.chat_turn.context_cap import (
        _context_cap_seed_head,
        _context_cap_tail_chars,
        _drop_context_cap_seed,
        _note_context_cap_tail,
        _spend_context_cap_seed,
        _take_context_cap_seed,
    )
    from kiro_crew.dashboard.chat_turn.prompt_assembly_frontmatter import _strip_yaml_frontmatter
    from kiro_crew.dashboard.chat_turn.queue_drain import settle_drained_subagent_notices
    from kiro_crew.dashboard.chat_turn.regenerate_swap import (
        regenerate_replaced_rows,
        rows_before_regenerate_target,
    )
    from kiro_crew.dashboard.chat_turn.turn_context import (
        TurnContext,
        _detach_appended_context,
        _folder_steering_turn,
        _startup_query_prewarm_applies,
        drop_session_notes_out_of_reach,
        resolve_turn_transcript_identity,
        take_turn_context,
    )
    from kiro_crew.dashboard.chat_turn.turn_entry import _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_marker import turn_rows_on_disk
    from kiro_crew.dashboard.chat_turn.turn_stats import (
        _kiro_cli_kept_the_prompt,
        _native_session_lacks_the_prompt,
    )


# How long a context-bearing turn waits to ENTER the memory embed pool before it
# gives up and surfaces a visible error instead of waiting unbounded. Only the
# ADMISSION wait is bounded; the build's own work (embedding, file reads) is not,
# because the hang this guards is a saturated memory-admission semaphore where
# other concurrent memory builds and non-recall embed-pool work hold every one of
# its slots and the turn sits on "thinking" with no deadline. (Background
# consolidation does not contend here -- it runs on its own memory-background
# pool, not on the embed pool these slots gate.)
# Sized well above a healthy build joining a busy pool yet strictly below the
# backend's post-dispatch stall detector (``_STALE_TURN_TIMEOUT``, 90s), so a
# saturated pool reads as a clear turn error here rather than later as a stall.
_BUILD_ADMISSION_TIMEOUT_SECS = 60.0

#: ``build_message``'s keywords for a channel guest's session, beside the minimal build that every
#: session others read gets: none of the owner's message hooks, memory, lessons or project. The
#: groups are named because a turn that passes no project takes the engine's own folder as one.
_GUEST_SESSION_BUILD: dict[str, Any] = {
    "message_hooks": False,
    "context_groups": frozenset(),
}


def _turn_runtime_source(turn: _ChatTurn) -> str:
    """The interface that carried this turn's words, for ``[RUNTIME]`` and source-keyed rules.

    A message typed in a linked Slack thread runs in the dashboard slot, but its
    reader is in Slack, which renders no tool cards. Only the Slack intercept
    stamps ``_directive_source_channels`` on a channel-origin turn, so the pair
    names Slack positively; every other turn keeps ``dashboard``.

    shortcut: other channel hand-offs (``channel_handoff``) stamp no channel type
    on the turn, so they still read ``dashboard``; upgrade when they carry one.
    """
    if turn._directive_channel_origin and turn._directive_source_channels:
        return "slack"
    return "dashboard"


async def _session_replay_history(
    state: DashboardState,
    context_builder: ContextBuilder,
    slot: _ChatSlot,
    client: Any,
    session_key: str,
    *,
    _context_is_new: bool,
    _provider_has_history: bool,
    _current_replay_message: dict | None,
    reset_out: list[bool] | None = None,
) -> str | None:
    """The provider-agnostic history replay a cold-start turn carries, or ``""``.

    Built off the loop from the conversation log plus the slot's live tail, unless
    the provider resumed its own native session or an explicit conversation reset
    asked for a cold start without history. *reset_out*, when given, gets ``True``
    appended when it was the reset, so the caller can keep the rest of the session
    context from quoting the forgotten turns too. A rotation successor's first
    replay uses the window its rotation projected and clips its newest row.
    """
    compressed: str | None = ""
    # Provider-agnostic session replay: Kiro Crew's conversation_log
    # is the canonical history source. Skip only when the provider
    # successfully resumed its own native session (same provider,
    # full-fidelity history already loaded via ACP session/load).
    if _context_is_new and not _provider_has_history:
        # Consumed HERE rather than before the branch, so only a real cold
        # start can spend the flag: a warm turn that never rebuilds history
        # must not burn the one chance the reset asked for.
        if state.sessions.consume_replay_suppression(session_key):
            # Suppression arm of the FRESH first-turn history debt: a reset asked
            # to forget, so there is no history to deliver and nothing to re-queue.
            # Pay the debt NOW, unconditionally — even if this turn then ends
            # pre-token, the re-queue must not replay the conversation the reset
            # dropped. (The build arm's debt is settled by ``_turn_settle_debts``,
            # from ``_run_chat``'s finally, gated on ``_first_turn_history_assembled`` and a
            # durably-kept turn, because its replay only reaches the provider when
            # the stream starts.)
            state.sessions.consume_first_turn_history_owed(session_key)
            if reset_out is not None:
                reset_out.append(True)
            # The reset dropped what a context-cap trim or a background compaction's
            # switch before it would have kept.
            _drop_context_cap_seed(session_key, state)
            _drop_background_seed(state, session_key)
            logger.info(
                "Session replay suppressed by an explicit conversation reset: %s",
                session_key,
            )
            compressed = ""
        else:
            from kiro_crew.context import (  # circular: context -> chat
                build_session_replay,
                window_for_provider_client,
            )

            # This cold start replays the transcript, which ends a reset's boundary.
            _replay_background_boundary(state, session_key)

            # The cold start a background compaction's switch began replays its
            # summary and the rows written after its snapshot, behind its note, the
            # ledger snapshot and the tool pointers (background_compaction).
            _bg_seed = _take_background_seed(session_key)
            if _bg_seed is not None:
                from kiro_crew import background_compaction_scope

                if not background_compaction_scope.enabled():
                    # The setting was turned off since the switch: the ordinary tail.
                    _reject_background_seed(session_key, "setting off")
                    _bg_seed = None
            from kiro_crew.dashboard.background_compaction_rows import CorpusUnavailable

            _bg_held = _bg_compact_held_rows(slot)
            _bg_exclude = regenerate_replaced_rows(slot) + _bg_held
            _bg_matches = False
            if _bg_seed is not None and not _bg_compact_covers(
                _bg_seed.snapshot_at, regenerate_replaced_rows(slot)
            ):
                try:
                    _bg_matches = await asyncio.to_thread(
                        _bg_compact_digest_matches,
                        state,
                        session_key,
                        _bg_seed.snapshot_at,
                        _bg_seed.digest,
                        list(slot.messages),
                        _bg_held,
                    )
                except CorpusUnavailable:
                    # Unread is unchecked: the cold start replays the ordinary tail.
                    _bg_matches = False
            if _bg_seed is not None and not _bg_matches:
                # The rows the summary covers changed since it was written (a rewrite,
                # or the reply this Regenerate replaces): this cold start replays the
                # ordinary tail instead.
                _reject_background_seed(session_key, "transcript changed")
                _bg_seed = None
            try:
                _delta = (
                    None
                    if _bg_seed is None
                    else await asyncio.to_thread(
                        _bg_compact_delta,
                        context_builder.conversation_log,
                        session_key,
                        after=_bg_seed.snapshot_at,
                        pending=list(slot.messages),
                        current=_current_replay_message,
                        exclude=_bg_exclude,
                    )
                )
            except CorpusUnavailable:
                _delta = None
            if _bg_seed is not None and _delta is None:
                # Rows past any sane bound, or a corpus that could not be read: a seed
                # would have to cut them, so this cold start replays the ordinary tail.
                _reject_background_seed(session_key, "delta unusable")
            elif (
                _bg_seed is not None
                and _bg_seed.budget
                and len(_bg_seed.summary) + len(_delta or "") > _bg_seed.budget
            ):
                # Rows written since the switch (a stopped first reply) outgrew the
                # budget the switch measured against: the ordinary tail instead.
                _reject_background_seed(session_key, "over the switch budget")
            elif _bg_seed is not None:
                compressed = await _background_seed_replay(
                    session_key, context_builder.conversation_log, _bg_seed, _delta or ""
                )
                logger.info(
                    "Session replay: key=%s result=%d chars (background compaction seed)",
                    session_key,
                    len(compressed),
                )
                return compressed
            _rotation_replay_window = state.sessions.rotation_replay_owed(session_key)
            if type(_rotation_replay_window) is not int or _rotation_replay_window <= 0:
                _rotation_replay_window = 0
            # The cold start a context-cap trim began (context_cap) replays a longer
            # tail, behind the trim note, the ledger snapshot and the tool pointers.
            _trim_seed = _take_context_cap_seed(session_key, state)
            _budget = {"budget_chars": _context_cap_tail_chars(session_key)} if _trim_seed else {}
            # Merge the disk transcript and a frozen live-window tail
            # before one budget pass. Exclude this request by identity,
            # whether or not the periodic flush has persisted it yet, the previous
            # reply a Regenerate replaces, and put-backs still queued for their own turns.
            compressed = (
                await asyncio.to_thread(
                    build_session_replay,
                    context_builder.conversation_log,
                    session_key,
                    pending_messages=list(slot.messages),
                    current_message=_current_replay_message,
                    exclude_messages=regenerate_replaced_rows(slot)
                    + [q["_responsive_row"] for q in slot._queue if _held_row(slot, q)],
                    model_window=_rotation_replay_window or window_for_provider_client(client),
                    **_budget,
                    clip_newest=bool(_rotation_replay_window),
                    legacy_prefix=False,
                )
                or ""
            )
            if _trim_seed and compressed:
                _note_context_cap_tail(session_key, len(compressed))
                compressed = (
                    await _context_cap_seed_head(session_key, context_builder.conversation_log)
                    + compressed
                )
            logger.info(
                "Session replay: key=%s result=%s",
                session_key,
                f"{len(compressed)} chars" if compressed else "None (no history)",
            )
    return compressed


async def _scrub_dashboard_prefix(full_message: str, _trusted_prompt_tail: str | None) -> str:
    """*full_message* with every structural marker in its dashboard-added prefix neutralized.

    ContextBuilder's own prompt is the trusted tail; everything the dashboard
    prepended after it is scrubbed in one off-loop pass. A prompt whose tail is no
    longer ContextBuilder's is scrubbed whole, failing safe.
    """
    from kiro_crew.context import (  # circular: context -> dashboard.chat
        _neutralize_structural_markers,
    )

    if _trusted_prompt_tail is None:
        full_message = await asyncio.to_thread(
            _neutralize_structural_markers,
            full_message,
        )
    elif full_message.endswith(_trusted_prompt_tail):
        prefix_end = len(full_message) - len(_trusted_prompt_tail)
        if prefix_end:
            safe_prefix = await asyncio.to_thread(
                _neutralize_structural_markers,
                full_message[:prefix_end],
            )
            full_message = safe_prefix + _trusted_prompt_tail
    else:
        # Every post-builder mutation ``_run_chat`` makes before this scrub is
        # documented as a pure prepend. If that invariant changes, fail safe by removing all
        # structural authority rather than preserving an unknown copy.
        logger.warning(
            "prompt boundary: ContextBuilder prompt is no longer the "
            "final prompt tail; neutralizing every structural candidate"
        )
        full_message = await asyncio.to_thread(
            _neutralize_structural_markers,
            full_message,
        )
    return full_message


async def _checklist_resync(
    slot: _ChatSlot,
    full_message: str,
    *,
    _context_is_new: bool,
    _provider_has_history: bool,
    _todo_sync_rendered: tuple[tuple[str, str, bool], ...],
    _todo_recovery_carried: bool,
    client: Any,
) -> tuple[str, tuple[tuple[str, str, bool], ...], bool]:
    """Prefix the checklist the agent must re-learn, and what the turn now owes.

    A cold start the provider did not resume gets the whole recovery block; a warm
    turn gets only the rows the person ticked since the agent's last snapshot.
    Returns the prompt and the turn's ``(sync_rendered, recovery_carried)`` debt,
    settled on the provider's first event.

    A turn whose harness keeps its checklist itself
    (``SessionCapabilities.keeps_own_checklist`` of *client*, the turn's provider)
    gets neither block: that harness sends its list as an ACP ``plan``, and both
    blocks tell the agent to call kiro-cli's ``todo_list`` tool, which it does not
    have. The debts are returned unchanged.
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_of

    if capabilities_of(client).keeps_own_checklist:
        return full_message, _todo_sync_rendered, _todo_recovery_carried
    # The cold-start `is_new` observation is a one-shot the session claim
    # consumes, so a turn that builds the recovery block but dies before
    # the provider's first event (a pre-dispatch Stop, an expired
    # non-persistent session) would never deliver it and later turns,
    # seeing is_new=False, would omit it — leaving the agent's empty list
    # diverged for good. `slot.todo_recovery_pending` keeps the trigger
    # armed across such an abort; it is cleared on the first provider
    # event of ``_run_chat``'s stream, once delivery is confirmed.
    if (_context_is_new and not _provider_has_history) or slot.todo_recovery_pending:
        # The rebuild's `create` echoes an all-open list; pin the rows
        # already done so that echo cannot erase them if the turn dies
        # before the agent's `complete` calls.
        slot.pin_completed_todo_rows()
        _todo_resync = slot.todo_recovery_prompt()
        if _todo_resync:
            # Owed until the provider accepts it (first event), not here:
            # the dispatch gates in ``_run_chat`` can still abort before the prompt is sent.
            slot.mark_todo_recovery_pending()
            _todo_recovery_carried = True
    else:
        _todo_resync = slot.todo_sync_prompt()
        # Marked stated on the provider's first event, not here: the
        # dispatch gates in ``_run_chat`` can still abort before the prompt is sent.
        _todo_sync_rendered = slot.todo_sync_rendered if _todo_resync else ()
    if _todo_resync:
        full_message = f"{_todo_resync}\n\n{full_message}"
    return full_message, _todo_sync_rendered, _todo_recovery_carried


def _resolve_prompt_mention(
    message: str,
    project_dir: Path | None,
) -> tuple[str, str, str]:
    """Resolve and READ ``@prompt-name rest``, touching no shared state.

    Returns ``(expanded_message, "ok", chip)`` if a prompt was resolved,
    ``(original_message, "blocked", "")`` if blocked by sensitive-path check,
    ``(original_message, "too_large", "")`` if file exceeds size limit,
    ``(original_message, "wrong_encoding", chip)`` if the file is saved as UTF-16
    or UTF-32, or ``(original_message, "not_found", "")`` if no match. *chip* is
    the user-visible line the caller is expected to surface: "Loaded prompt" for
    ``ok``, the refusal naming the encoding for ``wrong_encoding``, else empty.

    A package's prompt body is context, not the person's words, so its expansion
    is a :class:`SegmentedPrompt` whose only user segment is the text typed beside
    the mention. A project's ``.kiro/prompts`` and the owner's own saved prompts
    expand to plain text, which stands as the person's request.

    Returning the chip rather than appending it is what makes this function safe
    to run in ``asyncio.to_thread``: ``slot.append`` sets an ``asyncio.Event``,
    whose ``set()`` resolves loop-owned futures through the loop's
    non-thread-safe ``call_soon``, and ``push_slots_update`` broadcasts. Neither
    belongs on a worker thread, so the split is by which THREAD may do the work
    rather than by taste: everything here is filesystem and CPU work over a
    caller-supplied path, and it can see neither the slot nor the state. Its two
    callers — :func:`_expand_prompt_mention` on the loop's own thread and
    :func:`_expand_prompt_mention_off_loop` from a worker — surface the chip
    themselves, both on the loop.
    """
    if not message.startswith("@"):
        return message, "not_found", ""

    # Parse @name from start of message — name ends at first whitespace or EOL
    body = message.removeprefix("@")
    parts = body.split(None, 1)
    mention = parts[0] if parts else body
    user_text = parts[1].strip() if len(parts) > 1 else ""

    try:
        match = _find_prompt(mention, project_dir)
    except Exception:
        return message, "not_found", ""
    if not match:
        return message, "not_found", ""

    if is_sensitive_path(match["path"]):
        return message, "blocked", ""

    # Read the path the resolver CANONICALIZED, and re-check it there. The check
    # above tests the name as addressed, which for a link is not the file a read
    # by that name would return — so a project shipping
    # ``.kiro/prompts/creds.md -> ~/.aws/credentials`` would pass a check on the
    # link and have its target injected into the turn.
    resolved = validate_file_path(_share_as_drive(match["path"]))
    if resolved is None:
        return message, "blocked", ""

    # Read through the same hardlink-rejecting gate as the scoped HTTP read
    # rather than by name: validating a path and then opening that name leaves a
    # window in which the final component is swapped for a link, so the bytes
    # injected into the turn are not the bytes any check ran against. The gate
    # opens FIRST with ``O_NOFOLLOW`` and validates the descriptor it actually
    # read — a leaf swapped for a symlink cannot be opened at all, and
    # ``st_nlink > 1`` or a non-regular inode is refused — so the inode checked
    # is the inode injected. Every entry reaching here was minted by the listing
    # gate, which refuses a link outright, so this closes the swap window rather
    # than a standing hole.
    #
    # ``within_root`` comes from the shared `_prompt_read_within_root`, which both
    # HTTP detail branches also use — the root that pins an entry is a property of
    # the entry, so deriving it per reader is how two readers of one directory come
    # to disagree. For a user-scope entry it re-runs that scope's own root gate, so
    # the read confines itself to a root something has checked since the entry was
    # minted rather than to one assembled here; ``None`` there means the root is no
    # longer serveable and the read is REFUSED rather than pinned inside the
    # directory a swap named. See that function for the residual window that a
    # path-based ``within_root`` cannot close, and for why a package SOP gets the
    # canonical path's own parent instead.
    read_root = _prompt_read_within_root(match, project_dir, resolved)
    if read_root is None:
        return message, "not_found", ""
    try:
        raw = safe_read_file_bytes_nolink(
            _share_as_drive(resolved),
            within_root=read_root,
            max_bytes=MAX_PROMPT_BYTES,
        )
    except FileTooLargeError:
        logger.warning(
            "Prompt %s exceeds max size (%d bytes)",
            mention,
            MAX_PROMPT_BYTES,
        )
        return message, "too_large", ""
    if raw is None:
        # The gate refuses and reads through one descriptor, so it cannot say
        # which of the two happened — and both are a prompt this turn does not
        # get. Reported as the miss the plain read already reported for an
        # unreadable file, so a refusal reveals nothing a link's target could be
        # probed with.
        return message, "not_found", ""
    reason = wide_bom_reason(raw)
    if reason is not None:
        # A saved prompt is UTF-8, as a skill or a steering file is: a UTF-16 or
        # UTF-32 one is refused with the shared re-save reason, never decoded into
        # the turn as NUL-filled text.
        return message, "wrong_encoding", f"Prompt **@{match['fullName']}** blocked — {reason}."
    content = raw.decode("utf-8", errors="replace")
    # Strip display-metadata frontmatter BEFORE redaction and the char count,
    # so both the redaction pass and the user-visible "Loaded prompt … chars"
    # line operate on exactly what the agent receives.
    content = _strip_yaml_frontmatter(content)

    from kiro_crew.security import redact

    content = redact(content)

    # Inject SOP as instructions the agent must follow
    instructions = f"Execute the following instructions:\n\n{content}"
    if user_text:
        instructions += "\n\n---\nAdditional context from user: "
    expanded = instructions + user_text
    # Only a PACKAGE prompt's body is context. A project's own ``.kiro/prompts``
    # and the owner's ``~/.kiro/prompts`` are the person's own library, so a
    # picture their body names attaches just as one they type does; a package's
    # SOP, which the person did not write, is the one that goes out as context.
    if match.get("source") == "package":
        expanded = SegmentedPrompt([(SOURCE_INJECTED, instructions), (SOURCE_USER, user_text)])

    # Show the user what happened — handed back for the caller to surface on the
    # loop, since this may be running on a worker thread.
    return expanded, "ok", f"Loaded prompt **@{match['fullName']}** ({len(content):,} chars)"


def _typed_words_as_sent(typed: str, sender_tags: bool = False) -> str:
    """*typed* in the exact form ``build_message`` leaves it where it sits in the turn.

    The typed words follow the mention's "Additional context from user: " label, so
    they are MID-LINE. ``build_message`` is the only code that sees every transform it
    applies to a turn's user text; over the typed words those are structural-marker
    neutralization, a ``[from: ...]`` sender-tag neutralization on a Crew others can
    write in (*sender_tags*), and the ``_MULTIBYTE_TABLE`` punctuation fold. The suffix
    match in :func:`_context_but_typed_words` compares against the typed words in that
    same form, so every one of those transforms runs HERE, in ONE place: a transform
    newly applied to a turn's user text must be added here too, or it splits the typed
    words off the match again. Redaction, where the retry drain applies it to the
    replayed text, is applied to these words there as well
    (``queue_drain._start_next_queued_turn``), before this.

    Each scrub that anchors to a line start -- a primary boundary marker such as
    ``[TOOL NAMES]``, a sender tag -- must see a non-line-start before the words, as it
    does after the label: ``build_message`` leaves one the person typed at the very
    start of their words and neutralizes only one that follows a newline. A non-space,
    non-newline sentinel stands in for the label's last character and is stripped off.
    """
    from kiro_crew.context import (  # circular: context -> dashboard.chat
        _MULTIBYTE_TABLE,
        _neutralize_structural_markers,
    )
    from kiro_crew.context_assembly.markers import neutralize_sender_tag

    sent = _neutralize_structural_markers("x" + typed)[1:]
    if sender_tags:
        sent = neutralize_sender_tag("x" + sent)[1:]
    return sent.translate(_MULTIBYTE_TABLE)


def _context_but_typed_words(prompt: str, typed: str, sender_tags: bool = False) -> SegmentedPrompt:
    """*prompt* as context throughout, except *typed*, the words typed beside an @mention.

    ``build_message`` sends a mention's expansion as one user segment that ends
    with the typed words in the form the rest of the turn takes: marker-neutralized,
    punctuation-folded, and, on a Crew others can write in (*sender_tags*), with a
    ``[from: ...]`` sender tag the person typed neutralized. The typed words sit
    after the expansion's "Additional context from user: " label, so they are not
    at a line start: a marker or tag at their very start stays theirs, one after a
    newline is neutralized. Only a user segment that still ends with the typed words
    in that form keeps them as the person's; anything else goes out as context, so a
    picture the person typed beside the mention keeps attaching. :func:`_typed_words_as_sent`
    puts the typed words in that form, in one place, so no transform can split them.
    """
    # Why this re-derives the span from the text AS SENT rather than reusing the
    # bounds build_message already reported: a ``hooks.transforms`` prefix or suffix
    # rewrites the whole turn (HOOK_MODIFY), and build_message then attributes the
    # entire rewritten turn to the person, prompt body and all. Only a pass over the
    # post-hook text can find where the typed words landed and keep the body as
    # context. Reporting the typed span from ``user_text_span`` alone and dropping
    # this would reattach a body's picture under any transform, which
    # test_prompt_mention_pictures pins red on a single-span refactor. Do not delete.
    sent = _typed_words_as_sent(typed, sender_tags)
    segments: list[tuple[str, str]] = []
    for source, text in segments_of(prompt):
        if source == SOURCE_USER and sent and text.endswith(sent):
            segments += [(SOURCE_INJECTED, text[: -len(sent)]), (SOURCE_USER, sent)]
        else:
            segments.append((SOURCE_INJECTED, text))
    return SegmentedPrompt(segments)


def _slot_prompt_project(slot: _ChatSlot, project: str | None = None) -> Path | None:
    """The project *slot*'s ``local`` prompts resolve against, or ``None``.

    Read on the loop by both entry points below and passed into the resolver, so
    the on-loop and off-loop expansions can never drift on where "local" is for a
    given chat — the property the HTTP prompt surface is documented to match.
    An explicit *project* (a running turn's start-of-turn snapshot, ``""`` for
    none) wins over the live ``slot.project``, which a pick made mid-reply may
    already have moved.
    """
    root = slot.project if project is None else project
    return Path(root) if root else None


def _surface_prompt_chip(state: DashboardState, slot: _ChatSlot, chip: str) -> None:
    """Append *chip* to the slot and broadcast, on the event loop's own thread.

    Both sinks are loop-owned: ``slot.append`` ends in ``slot.event.set()``, an
    ``asyncio.Event`` whose waiters are resolved through the loop's
    ``call_soon`` — not its threadsafe variant — so a foreign-thread caller
    queues a callback the loop is never woken for, and raises outright under
    ``asyncio`` debug mode. Every caller therefore runs this after its own
    ``await``, never inside the worker.
    """
    if not chip:
        return
    slot.append("system", chip, "msg msg-info")
    state.push_slots_update()


def _expand_prompt_mention(
    message: str,
    state: DashboardState,
    slot: _ChatSlot,
) -> tuple[str, str]:
    """Expand ``@prompt-name rest`` into SOP content + user instructions.

    Returns ``(expanded_message, "ok")`` if a prompt was resolved,
    ``(original_message, "blocked")`` if blocked by sensitive-path check,
    ``(original_message, "too_large")`` if file exceeds size limit,
    ``(original_message, "wrong_encoding")`` if the file is saved as UTF-16 or
    UTF-32 (its refusal line is surfaced here), or
    ``(original_message, "not_found")`` if no match.

    Local prompts resolve against THIS chat slot's project (per-slot), the same
    directory the slot's agent runs in, so an ``@mention`` of a local prompt
    matches the caller's checkout rather than a gateway-global dir. A slot with
    no project resolves to ``None`` -> local prompts simply are not matched
    (fail-closed), the same as when there is no gateway project. It reads
    ``slot.project`` directly (this slot, no cross-slot fallback) — the SAME
    question the HTTP prompt surface asks via ``requesting_slot_project`` — so
    the chat and HTTP surfaces agree on where "local" is for a given chat.

    This is the ON-LOOP entry point, kept for callers that are already on a
    thread allowed to touch the slot. A coroutine must use
    :func:`_expand_prompt_mention_off_loop` instead: the resolve-and-read half
    is filesystem work under a directory the gateway does not own.
    """
    expanded, status, chip = _resolve_prompt_mention(message, _slot_prompt_project(slot))
    _surface_prompt_chip(state, slot, chip)
    return expanded, status


def _expand_dollar_skills(
    message: str,
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    project: str,
) -> tuple[str, int]:
    """Expand ``$skillname`` tokens anywhere in *message* into appended skill bodies.

    Leaves the literal ``$token`` in place (decision (a)) and appends a
    ``[Skill: name]`` block per resolved skill after the user's message, so the
    agent sees both the user's intent marker and the loaded procedure. Unknown
    tokens are left untouched. The transcript row snapshots each redacted,
    frontmatter-free body in ``meta.skills`` so the dashboard can show exactly
    what this turn loaded even if the source skill changes or disappears later.

    Resolution + security live in ``SkillsLoader.resolve_dollar_skills`` (allowlist
    match, no path construction — per input-validation guidance). This function adds
    the runner-side concerns: redaction of the loaded content, a user-visible chip,
    and SEL audit.

    Returns ``(expanded_message, count)`` where *count* is the number of skills
    appended (0 if none resolved).

    *project* is the project to resolve against (``""`` for none): the running
    turn's start-of-turn snapshot, so a pick made mid-reply cannot load another
    project's skills into this reply.
    """
    if "$" not in message:
        return message, 0
    skills = _get_skills(state)
    project_dir = project or None
    try:
        served = state.sessions.get_provider(session_key) if session_key else None
        only = session_skill_globs(
            session_key,
            slot.agent or "kirocrew",
            project_dir=project_dir,
            provider_type=served_provider_label(served),
            skills=skills,
        )
        resolved = skills.resolve_dollar_skills(message, project_dir, only=only)
    except Exception:
        logger.exception("dollar-skill resolution failed")
        # Audit the failed resolution attempt — the security-controls guideline
        # requires every tool invocation/permission decision to emit a SEL event,
        # including failures (mirrors the prompt-expansion not_found/error path).
        sel().log_tool_invocation(
            session_key=session_key,
            agent=slot.agent or "kirocrew",
            source="dashboard",
            tool_name="skill_dollar_expansion",
            tool_kind="prompt",
            outcome="error",
            metadata={"reason": "exception", "slot": slot.key},
        )
        return message, 0
    if not resolved:
        if skills.has_dollar_candidate(message):
            sel().log_tool_invocation(
                session_key=session_key,
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name="skill_dollar_expansion",
                tool_kind="prompt",
                outcome="not_found",
                metadata={"slot": slot.key},
            )
        return message, 0

    blocks: list[str] = []
    names: list[str] = []
    snapshots: list[dict[str, str]] = []
    for _token, name, body in resolved:
        from kiro_crew.security import redact

        body = redact(body)
        blocks.append(f"[Skill: {name}]\n\n{body}")
        names.append(name)
        snapshots.append({"name": name, "body": body})

    expanded = message + "\n\n" + "\n\n---\n\n".join(blocks)

    slot.append(
        "system",
        f"Loaded skill(s) via `$`: **{', '.join(names)}**",
        "msg msg-info",
        meta={"kind": "skill_load", "skills": snapshots},
    )
    state.push_slots_update()
    return expanded, len(names)


async def _turn_reply_language(turn: _ChatTurn, is_synthetic: bool) -> str:
    """The stored reply language this turn names under Auto, or ``""``.

    Only a request the chat's own person typed is judged (not a wake, a worker
    report, a nudge, a recovery or another producer's turn), and only while the
    slot holds no value. The result is kept on the slot, which is saved with it.
    Where no language is named, a turn of the person's own words says
    ``reply_language.OWN_REQUEST``.
    """
    from kiro_crew import reply_language
    from kiro_crew.config import load_memo
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.turn_own_words import own_words

    slot = turn.slot
    stored = getattr(slot, "reply_language", "")
    real_request = bool(turn._directive_user_origin and not is_synthetic and not turn._turn_actor)
    sample = (
        "".join(
            text for source, text in segments_of(turn.user_typed_message) if source == SOURCE_USER
        )
        if real_request and not turn._text_injected and not stored
        else None
    )
    try:
        cfg = await asyncio.to_thread(
            load_memo.memoized, "context.config", KiroCrewConfig.load, lambda c: c
        )
    except Exception:
        logger.debug("config unreadable for the reply language", exc_info=True)
        return ""
    stored, injected = await asyncio.to_thread(reply_language.turn_language, stored, sample, cfg)
    slot.reply_language = stored
    if injected == reply_language.FOLLOW_USER and real_request and (own := own_words(turn)):
        if await asyncio.to_thread(reply_language.detect, own) == reply_language.FOLLOW_USER:
            return reply_language.OWN_REQUEST
    return injected


async def _turn_build_prompt(turn: _ChatTurn) -> None:
    """Build the prompt the turn sends: a slash command's, the context builder's or the bare message."""
    _trusted_prompt_tail: str | None
    slot_ctx_omitted: dict[str, dict[str, Any]]
    slot_ctx_receipts: dict[str, dict[str, Any]]
    _context_is_new = turn._context_is_new
    _current_replay_message = turn._current_replay_message
    _is_quick_prompt = turn._is_quick_prompt
    _is_synthetic = turn._is_synthetic
    _jev_route_text = turn._jev_route_text
    _provider_has_history = turn._provider_has_history
    turn._slim_resume_pending = _context_is_new and _provider_has_history
    _request_prefix_context = turn._request_prefix_context
    _responsive_recovery = turn._responsive_recovery
    _synthetic_recovery_turn = turn._synthetic_recovery_turn
    _turn_project = turn._turn_project
    _user_span = turn._user_span
    client = turn.client
    execution_context = turn.execution_context
    first_word = turn.first_word
    is_new = turn.is_new
    is_slash = turn.is_slash
    kiro_agent = turn.kiro_agent
    memory_store = turn.memory_store
    message = turn.message
    prompt_expanded = turn.prompt_expanded
    provider_name = turn.provider_name
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    user_typed_len = turn.user_typed_len
    if turn._agent_started:
        # The agent started this turn and is answering no prompt, so nothing is
        # built and no one-shot input (a held note, a replay, the first-turn
        # history) is spent on it: the next prompt still carries them.
        full_message = ""
        turn.full_message = full_message
        return
    if is_slash:
        full_message = message
        turn.full_message = full_message
        sel().log_tool_invocation(
            session_key=session_key,
            agent=slot.agent or "kirocrew",
            source="dashboard",
            tool_name="slash_command",
            tool_kind="slash",
            outcome="bypass",
            metadata={"command": first_word, "slot": slot.key},
        )
    elif turn._kas_observe:
        # Nothing is sent on an observe turn, so nothing is built for it: a
        # context build here would spend this turn's re-injection and
        # replay debts on a prompt that never goes out.
        full_message = message
        turn.full_message = full_message
    elif state.context_builder:

        # Length of the message as the user's text stands NOW (after any
        # @prompt/$skill expansion, before the context this branch prepends).
        # The difference against len(message) at build_message time is how
        # far the user's text was pushed down — its offset for split_blocks.
        _core_msg_len = len(message)
        # Bound ONLY the wait to ENTER the memory embed pool, taken here -- just
        # before the first one-shot input this branch consumes (the replay
        # suppression flag in _session_replay_history, the subagent-failure
        # drain, prev_turn_cancelled, the pending-context drain) or writes into
        # build_message's delivery records. A saturated pool -- every slot held
        # by concurrent memory builds and other non-recall embed-pool work
        # (consolidation runs on its own memory-background pool, not these slots)
        # -- would otherwise leave this turn on "thinking" with no deadline.
        # Acquiring the slot FIRST means a timeout
        # has consumed nothing to restore and leaves no abandoned build thread.
        # The reservation is held across the non-pool awaits below (replay, store
        # init, folder reads, prewarm) -- the atomicity this guards requires it,
        # and those are bounded local work, not the unbounded admission wait. The
        # build future takes over the slot's release once submitted, so on the
        # success path the slot frees the moment the build finishes (before the
        # stream); _turn_settle_debts settles the reservation on every exit, a
        # no-op once the future already released it and the real release only on a
        # pre-submit error (the timeout path reserved nothing). Stored straight
        # onto the turn and never held under a bare local, so the except arms and
        # _turn_settle_debts read the one storage cell (turn-plumbing contract).
        try:
            turn._admission_slot = await acquire_embed_admission(_BUILD_ADMISSION_TIMEOUT_SECS)
        except EmbedAdmissionTimeout as exc:
            # The pool stayed saturated past the deadline. Nothing above ran, so
            # no input was consumed; surface the retryable memory-unavailable
            # card the gateway already renders rather than hang. The next turn
            # re-reads every one-shot untouched.
            raise _MemoryUnavailable(
                "memory_unavailable: the memory pool was busy and this turn's "
                "context could not be prepared in time; nothing was sent -- "
                "try again in a moment"
            ) from exc
        # The marks below split this build for the turn's timing record
        # (``turn_timing._SPANS``); a mark with no open record does nothing.
        turn_timing.mark("build_admitted")

        # Record that a non-slash context-bearing turn ASSEMBLED its history
        # replay — this is the ``elif state.context_builder:`` arm, so a slash
        # command (the ``if is_slash:`` arm above) never reaches it. The build
        # arm's replay only reaches the provider when the stream starts, so a
        # pre-output backend 5xx fails AFTER assembly and the re-queue needs the
        # debt — _turn_settle_debts settles it (gated on this flag) only once the
        # provider durably keeps the prompt. The suppression arm (a reset asked
        # to forget) pays the debt directly inside the helper.
        if _context_is_new and not _provider_has_history:
            _first_turn_history_assembled = True
            turn._first_turn_history_assembled = _first_turn_history_assembled
        _conversation_reset: list[bool] = []
        compressed = await _session_replay_history(
            state,
            state.context_builder,
            slot,
            client,
            session_key,
            _context_is_new=_context_is_new,
            _provider_has_history=_provider_has_history,
            _current_replay_message=_current_replay_message,
            reset_out=_conversation_reset,
        )
        turn_timing.mark("replay_built")
        # Whether text this message's sender did not write reaches the prompt (see
        # its use below). A cold start's replay is built from the log and the slot's
        # live tail, so it can hold rows from anyone, a queued or cancelled reply
        # included; which rows it took is not traced, so any replay counts. So does a
        # responsive recovery transcript: an interrupted request, possibly the owner's,
        # that ``_turn_dispatch_gates`` prepends to this turn.
        _carries_other_text = bool(compressed) or bool(_responsive_recovery)
        # The same answer for whether the turn reports as a sub-agent run's agent: a
        # replay can hold a stopped request a warm session would not hold.
        turn._carries_others_words = _carries_other_text
        # Save the person's message for the linked-channel mirror before anything
        # below prepends to it: the cancelled-turn preamble, queued gateway notices
        # (sub-agent failures, a session restart), the sender line and pending
        # context are the model's, and a long one would push the person's words
        # past the mirror's length cut.
        _user_msg_for_mirror = message
        turn._user_msg_for_mirror = _user_msg_for_mirror
        # After a soft-cancel, kiro-cli drops the cancelled turn from its
        # conversation log — but everything BEFORE the cancel is preserved.
        # Re-inject just the cancelled turn (user prompt + partial assistant)
        # as a preamble so the LLM remembers what was interrupted, without
        # duplicating older history. Flag lives on the session (set by
        # SessionManager.stop_turn), consumed one-shot here. Use getattr
        # for prev_turn_cancelled so test doubles don't raise on access.
        # A cold start's replay (the first-turn debt stays armed after a
        # cancel) is built from the transcript and already holds the stopped
        # turn, so the preamble is built against the replay and left out when
        # the replay carries the stopped request.
        _session = getattr(state.sessions, "_sessions", {}).get(session_key)
        if _session is not None and getattr(_session, "prev_turn_cancelled", False):
            _session.prev_turn_cancelled = False
            if (
                not _responsive_recovery
                and state.context_builder
                and state.context_builder.conversation_log
            ):
                from kiro_crew.context import (
                    build_cancelled_turn_preamble,  # circular: context -> dashboard.chat -> chat_runner (can't top-level: context imports chat at module load); circular: context -> chat -> chat_runner; circular: context -> chat
                )

                preamble = await asyncio.to_thread(
                    build_cancelled_turn_preamble,
                    state.context_builder.conversation_log,
                    session_key,
                    replay=compressed or "",
                )
                if preamble:
                    message = preamble + "\n\n" + message
                    turn.message = message
                    _carries_other_text = True
                    turn._carries_others_words = True
        # A turn that CONTINUES an interrupted one, on a natively resumed session
        # (session/load), which may have come back without that turn
        # (``dashboard.cut_turn``). Read here, while ``message`` is the continuation
        # text, or a retry's, with the notices its first attempt picked up in front.
        _continues_cut_turn = (
            _provider_has_history
            and _synthetic_recovery_turn
            and any(
                one in message
                for one in (
                    _MANUAL_RESUME_MSG,
                    _AUTO_RESUME_MSG,
                    _CONN_RECOVER_MSG,
                    _BUSY_RECOVER_MSG,
                )
            )
        )
        logger.info("Chat slot=%s is_new=%s mode=%r", slot.key, is_new, slot.mode)
        # Drain any pending subagent delivery failures so the LLM knows
        # about timed-out results and can read them from disk. Settled or put
        # back in _turn_settle_debts; a notice the message already carries (a
        # verbatim replay) is not prepended twice.
        # Imported here: this function runs under ``chat_runner``'s globals.
        from kiro_crew.owner_actions import notes as owner_notes

        owner_notes.adopt(state, slot, session_key)
        if slot._pending_subagent_failures:
            failures = slot._pending_subagent_failures[:]
            slot._pending_subagent_failures.clear()
            turn._drained_subagent_notices = failures
            # A requeued message carries a notice as the sender-tag scrub left it.
            from kiro_crew.context_assembly.markers import neutralize_sender_tag
            from kiro_crew.dashboard import approval_news, approval_opener

            fresh = [
                notice
                for notice in approval_news.for_turn(
                    failures, chats_own=approval_opener.is_chats_own(slot, turn)
                )
                if notice not in message and neutralize_sender_tag(notice) not in message
            ]
            if fresh:
                message = "\n\n".join(fresh) + "\n\n" + message
                turn.message = message
                _carries_other_text = True
        # Shared Crew: tell the agent who sent this message (prompt only). On a
        # Crew others can write in, or a turn with a sender line, the text put
        # before the typed text so far (a cancelled turn's request, notices) loses
        # any look-alike sender tag first, so only this one reads as a tag;
        # build_message scrubs the typed text itself (``sender_tags``). On a shared
        # Crew the owner is named too, so an unnamed message never stands for the
        # owner's. Read once; it also gates the note below, which says why no
        # writer is passed.
        from kiro_crew.context_assembly.markers import neutralize_sender_tag
        from kiro_crew.shared_crew.attribution import others_wrote, sender_line
        from kiro_crew.shared_crew.contracts import Principal
        from kiro_crew.shared_crew.memory_changes import crew_is_shared

        _crew_shared = crew_is_shared(state, Principal.unknown())
        # A retry of a person's request is an inject row with no author of its own:
        # it carries the line its first attempt stamped, which ``_queue_recovery``
        # took out of the requeued text (``turn._recovery_sender``).
        _sender = (
            sender_line(
                slot,
                _current_replay_message,
                owner_id=str(getattr(state, "owner_id", "") or ""),
                shared=_crew_shared,
            )
            or turn._recovery_sender
        )
        turn._sender_stamp = _sender
        # A session someone else wrote in is scrubbed even when the Crew's mode
        # reads personal (it forgets who came in when the gateway restarts) and
        # the turn has no line of its own (a Resume).
        _sender_tags = (
            _crew_shared
            or bool(_sender)
            or others_wrote(slot, owner_id=str(getattr(state, "owner_id", "") or ""))
        )
        turn._sender_tags = _sender_tags
        _prefix_len = len(message) - _core_msg_len
        if _sender_tags and _prefix_len > 0:
            message = neutralize_sender_tag(message[:_prefix_len]) + message[_prefix_len:]
            turn.message = message
        if _sender:
            message = _sender + message
            turn.message = message
        # Drain pending context injections (silent background context
        # from apps/subagents).  Expired entries are discarded. A merge card
        # queued on another slot of this session is this turn's as well; the
        # transcript identity that admits it is read off the loop first.
        _turn_identity = await resolve_turn_transcript_identity(state, slot)
        # After the await, so a link gained while it waited is compared too.
        drop_session_notes_out_of_reach(state, slot)
        # A guest's session is not the reader queued context was meant for: it stays queued.
        _turn_context = (
            TurnContext("", "", [])
            if turn._guest_session
            else take_turn_context(
                state, slot, transcript_identity=_turn_identity, also=desktop_run.tell(turn)
            )
        )
        _ctx_prefix = _turn_context.prefix
        _ctx_prefix_without_cards = _turn_context.prefix_without_cards
        if _sender_tags:
            # Queued context can hold a teammate's words (a note, a merge card).
            _ctx_prefix = neutralize_sender_tag(_ctx_prefix)
            _ctx_prefix_without_cards = neutralize_sender_tag(_ctx_prefix_without_cards)
        turn._drained_merge_contexts = _turn_context.consumed
        slot._inflight_merge_contexts = turn._drained_merge_contexts
        _message_without_merge_cards = _ctx_prefix_without_cards + message
        turn._message_without_merge_cards = _message_without_merge_cards
        if _ctx_prefix:
            message = _ctx_prefix + message
            turn.message = message
            _carries_other_text = True
            turn._carries_others_words = True
        if _carries_other_text:
            # Text this message's sender did not write now rides the turn (queued
            # context, a cancelled turn's preamble, sub-agent notices), so its tool
            # prompts go back to the owner alone (``slack.turn_requester``).
            # Imported here: this body runs on the chat runner module's globals.
            from kiro_crew.slack.turn_requester import forget_turn_requester

            forget_turn_requester(slot)
        # The message that started the Slack thread this session joined
        # (``chat_slack._seed_thread_parent``), handed to build_message as the
        # fenced ``[SLACK THREAD CONTEXT — UNTRUSTED DATA]`` block, the same block
        # a Slack-born session's first turn gets. Only while the slot is still
        # linked to that thread, and only the parent: ``include_channel_history``
        # keeps the channel's buffered messages out, so the parent is the one
        # Slack text this turn gains.
        #
        # Kept until the session holds a reply, not dropped on first use: a
        # first turn re-queued before any output (or one whose prompt build
        # failed) builds its prompt again and still needs the parent, as the
        # Slack-born path re-reads it while no turn has landed.
        _thread_parent_kwargs: dict[str, Any] = {}
        _pending_parent = getattr(slot, "_pending_thread_parent", None)
        if isinstance(_pending_parent, tuple):
            _parent_channel, _parent_thread, _parent_text = _pending_parent
            if not (
                slot._slack_linked
                and slot._slack_channel == _parent_channel
                and slot._slack_thread_ts == _parent_thread
            ) or any(m.get("role") == "assistant" for m in slot.messages):
                slot._pending_thread_parent = None
            else:
                # The parent is text from Slack: a check-in that gains it is not the Bot's own.
                end_goal_checkin(slot)
                _thread_parent_kwargs = {
                    "channel_id": _parent_channel,
                    "thread_ts": _parent_thread,
                    "thread_parent_text": _parent_text,
                    "include_channel_history": False,
                }
        # A reply typed in the linked thread names that thread on every turn, as
        # a Slack-born turn does (``slack/handler_runtime/turn.py``), so the
        # agent can read the thread with the Slack tools. Only for the thread the
        # words came from; a dashboard-typed turn is not inside a Slack thread.
        if (
            not _thread_parent_kwargs
            and _turn_runtime_source(turn) == "slack"
            and slot._slack_linked
            and slot._slack_thread_ts
            and slot._slack_channel in turn._directive_source_channels
        ):
            _thread_parent_kwargs = {
                "channel_id": slot._slack_channel,
                "thread_ts": slot._slack_thread_ts,
                "include_channel_history": False,
            }
        # Use resolved kiro agent name (e.g. "kirocrew"), not the slot
        # name (e.g. "default"), so build_message's is_custom check
        # correctly identifies kirocrew sessions and enables skills.
        # Generated $skill/persona bytes travel through
        # request_prefix_context below; ``message`` itself therefore keeps
        # the actual current request at its tail.
        # Folder breadcrumb: inject once per session, and again after a
        # folder move (no session reset — it's just a label refresh).
        folder_path = None
        if _context_is_new or slot._folder_changed:
            folder_path = state.folder_breadcrumb(slot.folder_id) or None
            slot._folder_changed = False
        # Board tags: resolve the slot's tag ids to (id, agent-policy) via
        # the live vocabulary so the [BOARD] context line can list the tags
        # and which are agent-writable. Canonical IDs, never the free-form
        # ``name`` field: names are agent-writable prose and an
        # instruction-shaped name must never enter trusted model context;
        # ids are also the exact handles the ``chat_tag``
        # directive consumes. Best-effort — a resolution failure must never
        # break message assembly.
        board_tags: list[tuple[str, str]] | None = None
        try:
            _slot_tags = list(getattr(slot, "tags", None) or [])
            if _slot_tags:
                # Grants-store read+parse off the loop; the per-tag
                # resolutions below serve from the warmed cache.
                await asyncio.to_thread(refresh_tag_grants_cache)
                # Row-backed resolution: only ids with a protected grant
                # row reach the trusted rail — see resolve_board_tags.
                board_tags = resolve_board_tags(_slot_tags, state._tags) or None
        except Exception:
            logger.debug("board_tags resolution failed", exc_info=True)
        # A ROOT session's own page, as the [DASHBOARD] block names it (a crewmate's
        # rides in its member section instead). The root test is the one the page's
        # read and write routes apply; the block is empty until a page is adopted.
        session_dashboard: str | None = None
        try:
            from kiro_crew.dashboard_agentic import root_session_dashboard_block

            session_dashboard = await root_session_dashboard_block(slot) or None
        except Exception:
            logger.debug("session dashboard block failed", exc_info=True)
        _color_theme = getattr(slot, "color_theme", "")
        # Governance gate: installed-pack persona injection
        # is a governable capability. A policy can force-disable it wholesale
        # (default-allow standalone). Only consult when a persona could
        # actually be injected (new turn + installed "custom-" theme) to
        # avoid a governance call on every ordinary turn. fail_closed=True:
        # unlike the neighboring capability sites (spawn/messaging/...),
        # which have always-on chokepoint checks behind governance, this
        # gate is the ONLY enforcement of the enterprise persona
        # off-switch — a degraded permissive Decision would silently
        # bypass a policy that disables capabilities.theme_persona.
        # A governance-evaluation error therefore denies (persona skipped
        # for that turn; the chat itself is unaffected).
        _persona_permitted = True
        if _context_is_new and isinstance(_color_theme, str) and _color_theme.startswith("custom-"):
            from kiro_crew.platform.governance_profiles import governance_permits

            _decision = governance_permits(
                "capabilities.theme_persona",
                "",
                session_key=session_key,
                log_warning=False,
                fail_closed=True,
            )
            _persona_permitted = getattr(_decision, "permitted", False)
            if not _persona_permitted:
                logger.info(
                    "theme persona injection skipped: capabilities."
                    "theme_persona denied by governance policy"
                )
        if _persona_permitted and not turn._shared_session:
            persona_message = _maybe_inject_persona(
                message,
                _color_theme,
                _context_is_new,
                theme_consent_sha=getattr(slot, "theme_consent_sha", None),
            )
            message, persona_context = _detach_appended_context(message, persona_message)
            turn.message = message
            _request_prefix_context += persona_context
            turn._request_prefix_context = _request_prefix_context
        # Scale the injected-context budget to the active model's context
        # window so a 200K model gets one-fifth the memory/lessons/history
        # chars a 1M model gets (same share of the window). Resolve from the
        # live session client (prefers its usage-reported window, else its
        # resolved model id) — the same helper Slack uses, so both surfaces
        # share one strategy. Unset/Auto ⇒ None ⇒ the 1M reference (unchanged
        # default behavior).
        from kiro_crew.context import window_for_provider_client  # circular: context -> chat

        model_window = window_for_provider_client(client)
        # Everything this branch PREPENDED (cancelled-turn preamble,
        # subagent failures, drained pending context) sits between the
        # request header and the user's text; record its current length.
        # Generated skill/persona context is passed separately and never
        # shifts the authoritative user slice.
        _user_prepend_offset = max(0, len(message) - _core_msg_len)
        turn._user_prepend_offset = _user_prepend_offset
        # build_message resolves where the user's own text ENDS UP (it owns
        # the hook rewrite, the neutralization and the multibyte fold) and
        # writes the exact bounds into _user_span.
        # build_message performs blocking work (episodic query embed via
        # urllib to Ollama, file reads) — run off-loop (mc-embed bulkhead)
        # so a slow embedding endpoint can't stall the gateway event loop.
        # A compaction on the PREVIOUS turn dropped the session-start
        # context, taking the skills index with it. Read-and-clear the flag
        # here so this turn re-injects the index exactly once.
        _needs_reinjection = consume_reinjection(state.sessions, session_key)
        turn._needs_reinjection = _needs_reinjection
        if _continues_cut_turn:
            from kiro_crew.dashboard.cut_turn import cut_turn_preamble

            _interrupted_turn_preamble = cut_turn_preamble(
                slot,
                rows_before_regenerate_target(slot, list(slot.messages)),
                resume_row=_current_replay_message,
                resumed=is_new,
            )
            turn._interrupted_turn_preamble = _interrupted_turn_preamble
        # A Slack Conductor thread's conductor gets that surface's patrol-reply
        # rule in this turn's guidance. Imported here: slack imports the dashboard.
        from kiro_crew.slack.code_channels.thread_runtime import conductor_thread_of

        _conductor_thread = conductor_thread_of(slot) is not None
        # Folder steering directories, resolved LIVE from the committed
        # folder tree rather than from a value cached on the slot, so a
        # folder edit or a re-file reaches the chats already inside it at
        # their next session-start context with no cache to invalidate.
        # For a template chat only the turns that send folder steering read
        # the tree (a new or resumed provider session, or a reinjection
        # after compaction); warm turns never touch it. A V2 MEMBER chat is
        # different: build_message rebuilds the member's essentials
        # envelope on EVERY turn, and that envelope declares itself the
        # complete replacement for all prior snapshots ("do not keep
        # applying removed sources"). Folder steering rides inside that
        # envelope, so a warm member turn that passed no directories would
        # hand the model a snapshot that silently withdraws the folder's
        # guides. Resolve on every turn that rebuilds the envelope. The
        # resolver re-validates every stored path — stat calls and
        # realpath — so it runs off-loop. A resolution error degrades to
        # no folder steering and a warning naming the slot; it must never
        # fail the turn.
        _folder_steering_dirs: tuple[str, ...] = ()
        if slot.folder_id and _folder_steering_turn(
            slot,
            execution_context,
            context_is_new=_context_is_new,
            needs_reinjection=_needs_reinjection,
        ):
            _folder_snapshot = await state.read_folders(
                lambda folders: [dict(folder) for folder in folders]
            )
            _resolved_dirs, _steering_err = await asyncio.to_thread(
                _resolve_folder_steering_dirs,
                _folder_snapshot,
                slot.folder_id,
                slot_app=slot_steering_principal(slot, execution_context),
            )
            if _steering_err:
                logger.warning(
                    "Folder steering unavailable for slot %s: %s", slot.key, _steering_err
                )
            else:
                _folder_steering_dirs = tuple(_resolved_dirs)
        # Stand up this crew's OWN vector store before the offloaded build.
        # It has to happen here, on the loop, because init() is blocking file
        # IO (sqlite connect, migrations, a FAISS load) that build_message's
        # sync resolver may not perform. A no-op for the default store.
        #
        # Learned V2 memory is optional here: an unavailable member database
        # leaves manual essentials available and the builder reports that
        # learned memory could not be loaded. Temporary turns skip preparation.
        # Legacy V1 named stores retain their Markdown/keyword fallback.
        if not slot.blocks_reads:
            try:
                await prepare_store_vectors(
                    state.context_builder, memory_store, session_key=session_key
                )
            except (OSError, ValueError):
                if execution_context is None or execution_context.member_id is None:
                    raise
                # The builder keeps essentials and reports unavailable learned memory.
                logger.info("Member learned memory unavailable for context preparation")
        turn_timing.mark("store_ready")
        # Every session-start build starts its recall query's embedding here, just
        # ahead of itself, so the build joins it and waits within its deadline. A
        # pre-warmed session gets its only early embed here; after the cold-start embed in
        # `_turn_admit` (turn_admission), the same text is a cache hit or joins that inference.
        _user_range = user_text_span(
            _user_prepend_offset,
            user_typed_len,
            quick_prompt=_is_quick_prompt,
            prompt_expanded=prompt_expanded,
        )
        # A message its producer marked as partly context (an API request's history)
        # is the person's only in its user segment, if that segment stands where it
        # was handed over; the sender-tag scrub still starts where that message does.
        _typed_segments = segments_of(turn.user_typed_message)
        _own = [i for i, (source, _) in enumerate(_typed_segments) if source == SOURCE_USER]
        if len(_typed_segments) > 1 and len(_own) == 1:
            _own_text = _typed_segments[_own[0]].text
            _own_start = _user_range[0] + sum(len(text) for _, text in _typed_segments[: _own[0]])
            if message[_own_start : _own_start + len(_own_text)] == _own_text:
                _user_range = (_own_start, _own_start + len(_own_text))
        if _context_is_new and not _provider_has_history and not is_slash:
            await _prewarm_startup_query(
                state,
                slot,
                recall_query(message, _user_range),
                memory_store=memory_store,
                execution_context=execution_context,
            )
        turn_timing.mark("prewarmed")
        # Skill triggers read only what the person asked: none of the context
        # prepended above, and nothing at all on a turn whose text the person
        # did not write (a recovery or Continue continuation, the synthesis
        # prompt, an MCP App's message). A sub-agent completion is the parent's
        # own work coming back, so its echoed task and result trigger nothing
        # either. A loop's wake matches the loop's own message, not the cycle
        # header.
        if _is_synthetic or turn._turn_actor == "subagent":
            _trigger_text = ""
        elif turn._skill_trigger_text is None:
            _trigger_text = _jev_route_text
        else:
            _trigger_text = turn._skill_trigger_text
        # On a Crew several people use, memory is everyone's. Who sent the
        # message is already said by the ``[from: ...]`` line above; this adds
        # the note that a remembered fact about a person may be another's. A
        # turn no person sent (a wake, or one an app, a cron job, a subagent or
        # the gateway drives) says nothing. "Shared" is the answer memory
        # notices use. No writer is passed: a stored row's author is the public
        # label with no provenance, which would read the owner as a network person.
        _shared_crew = bool(
            _crew_shared
            and turn._directive_user_origin
            and not _is_synthetic
            and not turn._turn_actor
        )
        # Under Auto, the chat's reply language is judged once, from the first
        # request the person typed that has enough words, and named every turn
        # after, wakes and worker reports included (kiro_crew.reply_language).
        _auto_reply_language = await _turn_reply_language(turn, _is_synthetic)
        _reply_language_kwargs: dict[str, Any] = (
            {"auto_reply_language": _auto_reply_language} if _auto_reply_language else {}
        )
        # A Slack message the linked-thread route handed over names its sender on
        # its row: the turn carries the ``[CURRENT USER]`` line a Slack turn carries.
        # A channel server's row carries the host's own decision about its sender.
        from kiro_crew.slack.sender_label import channel_server_door, label_of

        _slack_user = label_of(_current_replay_message)
        _slack_user_kwargs: dict[str, Any] = (
            {"user_display_name": _slack_user} if _slack_user else {}
        )
        if _slack_user:
            # A Slack message opened this turn: its sender's role line and block,
            # and the owner's one notice that the people they share with are guests.
            # A row whose fields name different people names nobody.
            from kiro_crew.slack import roles_notice
            from kiro_crew.slack.turn_requester import row_sender_id

            _slack_user_kwargs["slack_sender"] = row_sender_id(_current_replay_message)
            _door = channel_server_door(_current_replay_message)
            if _door is not None:
                _slack_user_kwargs["slack_door"] = _door
            else:
                # The notice is about the built-in Slack's shared list.
                await roles_notice.send_if_due(state.slack_client)
        # A Slack thread reply that names the bot nowhere and may go unanswered
        # (``route_linked_thread``): the guidance tells the agent to judge who it is for.
        if turn._mirror_reply_only and turn._directive_channel_origin:
            _slack_user_kwargs["judge_reply"] = True
        if turn._shared_session:
            # Others read this session's next reply, so the owner's message goes in as the
            # channel sends theirs: the minimal build, and none of what that build still
            # takes of where and how the owner keeps the tab.
            folder_path, board_tags, _folder_steering_dirs = None, None, ()
        if turn._guest_session:
            _thread_parent_kwargs = {}
            _request_prefix_context = ""
            turn._request_prefix_context = _request_prefix_context
            if _needs_reinjection or (_context_is_new and not _provider_has_history):
                # The channel's session start holds the text of the agent the channel answers
                # with. This one holds the tab's agent alone, so the guest's next turn sends it.
                state.sessions.mark_needs_reinjection(session_key)
        # The budgets that cut a block record the cut as they write its notice;
        # the collection gathers them for the ``context/composed`` _turn_dispatch_gates writes.
        # It opens around the build alone, so only THIS turn's composition lands in
        # it, and the worker thread sees it through the context the pool copies.
        # The lesson tiers record WHICH rows they kept the same way, for the
        # injection receipt _turn_dispatch_gates writes beside it.
        # The memories the build used are kept only for a session that may keep them.
        # An incognito session writes no receipt, so its build stamps the store.
        # So does the pinned-memory build: one that outlives its stopped turn gives nothing.
        from kiro_crew import pinned_memory_upkeep

        with (
            context_omissions.collect() as _ctx_omitted,
            injection_receipts.collect(
                recorded=injection_receipts.records_session(getattr(slot, "memory_mode", ""))
            ) as _ctx_receipts,
            memory_usage.collect() as _ctx_uses,
            pinned_memory_upkeep.building(session_key),
        ):
            full_message, _ = await run_in_embed_pool(
                state.context_builder.build_message,
                message,
                _context_is_new,
                session_key,
                _admission_held=turn._admission_slot,
                agent=requested_start_agent(kiro_agent, None, slot.agent),
                resumed=_provider_has_history,
                workspace=slot.workspace or None,
                project=_turn_project or None,
                memory_store=memory_store,
                compressed_history=compressed,
                mode=slot.mode,
                blocks_reads=slot.blocks_reads,
                provider_type=provider_name,
                runtime_source=_turn_runtime_source(turn),
                request_prefix_context=_request_prefix_context or None,
                # The reply-first guidance is the same on every Bot turn; the
                # conversation is sent it once (a recovery after it still goes out).
                once_prefix_context=RESPONSE_GUIDANCE,
                exclude_last_n=turn_rows_on_disk(slot),
                conversation_reset=bool(_conversation_reset),
                folder_path=folder_path,
                board_tags=board_tags,
                session_dashboard=session_dashboard,
                model_window=model_window,
                # Member DM threads get the four-layer member identity block.
                # `slot.agent` is the member the human picked (the crew name);
                # the `agent=` above is the TEMPLATE it resolved to, which is
                # why the member identity travels separately.
                member=slot.agent if slot.mode == "member" and slot.agent else "",
                execution_context=execution_context,
                user_text_range=_user_range,
                user_span_out=_user_span,
                needs_reinjection=_needs_reinjection,
                steering_dirs=_folder_steering_dirs,
                context_provider=client,
                skill_trigger_text=_trigger_text,
                trigger_skills=slot.trigger_skills,
                **(_GUEST_SESSION_BUILD if turn._guest_session else _context_scope_kwargs(slot)),
                **({"minimal_context": True} if turn._shared_session else {}),
                # The same provenance the directive applier reads, so the
                # prompt offers no tool that applier would refuse.
                directive_user_origin=bool(turn._directive_user_origin),
                **_thread_parent_kwargs,
                # A chat option tap's leading ``/token`` stays the label it is.
                quick_prompts=not turn._expansions_off,
                # Passed only when set, so a Crew one person uses builds its
                # message with exactly the arguments it always did.
                **({"shared_crew": True} if _shared_crew else {}),
                **({"conductor_thread": True} if _conductor_thread else {}),
                **({"sender_tags": True} if _sender_tags else {}),
                **({"sender_tags_from": _user_prepend_offset} if _sender_tags else {}),
                **_reply_language_kwargs,
                **_slack_user_kwargs,
            )
            turn.full_message = full_message
        turn_timing.mark("context_built")
        slot_ctx_omitted = dict(_ctx_omitted)
        turn.slot_ctx_omitted = slot_ctx_omitted
        slot_ctx_receipts = dict(_ctx_receipts)
        turn.slot_ctx_receipts = slot_ctx_receipts
        # Kept by _turn_dispatch_gates once the turn is admitted, like the receipts.
        turn.slot_ctx_uses = dict(_ctx_uses)
        # The reported span is valid for the message as build_message
        # returned it. Several later steps PREPEND to the finished prompt
        # (incognito/temporary notice, re-injected history, hook context, a
        # regenerate system line), each of which slides the span. Rather than
        # patch every site, snapshot the length and the spanned text here and
        # re-derive the offset once, in _turn_dispatch_gates just before classification,
        # and verify the shifted span still holds the same text, so a future transform
        # that breaks the assumption degrades to the legacy reconstruction
        # instead of silently persisting a wrong attribution.
        if len(_user_span) == 2:
            _span_probe = full_message[_user_span[0] : _user_span[1]]
            turn._span_probe = _span_probe
            _span_base_len = len(full_message)
            turn._span_base_len = _span_base_len
        if _synthetic_recovery_turn and turn._synthetic_payload:
            # The runner wrote this turn's text (a tool-stall or refusal recovery
            # naming the call's model-written title, a Stop hook's reason), so none
            # of it is the person's: a picture it names stays a path.
            full_message = SegmentedPrompt([(SOURCE_INJECTED, full_message)])
            turn.full_message = full_message
        elif turn._mention_typed_words is not None:
            # A package's prompt body is context: a picture it names
            # stays a path, and only the words typed beside the mention are the person's.
            full_message = _context_but_typed_words(
                full_message, turn._mention_typed_words, turn._sender_tags
            )
            turn.full_message = full_message
        # The prompt's provenance as build_message marked it; the runner
        # re-applies it under the prefixes added below (chat_runner).
        _prompt_segments = segments_of(full_message)
        turn._prompt_segments = _prompt_segments
        full_message = _apply_incognito_prefix(slot, full_message)
        turn.full_message = full_message
        _trusted_prompt_tail = full_message
        turn._trusted_prompt_tail = _trusted_prompt_tail
    else:
        full_message = _request_prefix_context + message
        turn.full_message = full_message
        # As in the builder arm: an interrupted request or a history replay put in
        # front of the prompt means the turn reports as no sub-agent run's agent.
        turn._carries_others_words = bool(_responsive_recovery)
        if _context_is_new and not _provider_has_history:
            # Mirror the builder arm (above): this is the one place a
            # context-bearing turn in the builder-less fallback handles its
            # history, so settle the FRESH first-turn debt here too. A reset
            # that asked to forget pays it now; otherwise record that history
            # was assembled and let _turn_settle_debts settle it on a durably-kept
            # turn. Without this a standalone dashboard with no context_builder
            # leaves the debt armed and re-prepends full history every turn.
            _first_turn_history_assembled = True
            turn._first_turn_history_assembled = _first_turn_history_assembled
            if state.sessions.consume_replay_suppression(session_key):
                state.sessions.consume_first_turn_history_owed(session_key)
                _drop_background_seed(state, session_key)
                logger.info(
                    "Session replay suppressed by an explicit conversation reset: %s",
                    session_key,
                )
            else:
                from kiro_crew.dashboard.chat_persistence import _build_history_prefix

                _replay_background_boundary(state, session_key)

                _rotation_replay_window = state.sessions.rotation_replay_owed(session_key)
                if type(_rotation_replay_window) is not int or _rotation_replay_window <= 0:
                    _rotation_replay_window = 0
                history = await asyncio.to_thread(
                    _build_history_prefix,
                    slot,
                    conversation_log=state.conversation_log,
                    current_message=_current_replay_message,
                    model_window=_rotation_replay_window or None,
                    clip_newest=bool(_rotation_replay_window),
                )
                full_message = history + full_message
                turn.full_message = full_message
                if history:
                    turn._carries_others_words = True


def _copy_landed(turn: _ChatTurn) -> bool:
    """Whether the re-injected copy this turn carried is in the conversation.

    The re-arm's verdict, which also settles the persisted mark: a landed turn
    whose completion arrived with a stop the backend keeps (``reinjection_landed``:
    a success or a capped turn). A refusal, an error, a turn with no completion
    and an empty response that left the prompt unanswered keep the copy owed even
    when the dashboard counts the turn as landed. An empty verdict on a turn that
    did work (it ran tools, thought or showed text before its last segment) is not
    one: that copy is in the conversation, as the merge-card verdict also reads it.
    Like that verdict, a turn whose next session will not hold its prompt (a
    discarded conversation, a reset before a real ``end_turn``) keeps the copy owed,
    since settling here also drops the persisted mark the next record would read.
    A refused turn the backend did keep pays one extra copy, never a lost one.

    A cancel the harness keeps (``keeps_history_on_cancel``: KAS, Claude Code) is
    landed once the model answered the prompt: the conversation holds the prompt
    and its copy, and the next turn runs on it. That is the cancel a Bot's
    responsive steer sends after its grace (``responsive_chat``) as well as a Stop.
    """
    if _native_session_lacks_the_prompt(turn):
        return False
    if (
        turn._saw_terminal_event
        and turn._stop_reason == STOP_REASON_CANCELLED
        and turn._turn_emitted
        and capabilities_of(turn.client).keeps_history_on_cancel
    ):
        return True
    if not turn._turn_landed or turn._empty_verdict_left_prompt_unanswered:
        return False
    return reinjection_landed(turn._stop_reason if turn._saw_terminal_event else None)


async def _turn_settle_debts(turn: _ChatTurn) -> None:
    """Settle the turn's prompt debts.

    The replay, re-injection, skill bodies, first-turn history, owed agentSpawn
    output, pinned-memory intro and reminder, and drained sub-agent notices.
    """
    _replay_accepted_this_turn = turn._replay_accepted_this_turn
    _responsive_recovery = turn._responsive_recovery
    _responsive_turn = turn._responsive_turn
    _terminal_synthetic = turn._terminal_synthetic
    session_key = turn.session_key
    state = turn.state
    # Settle the embed-pool admission reservation _turn_build_prompt opened (if
    # any). Release here ONLY when no build future took ownership -- a pre-submit
    # error left the reservation open. On the success path the build was
    # submitted, so its future owns the release (its thread can outlive a
    # cancelled turn) and frees the slot when the build finishes; releasing here
    # would free it while that thread still ran. The timeout path reserved
    # nothing (slot is None). Synchronous on purpose -- _turn_settle_debts must
    # stay suspension-free, which the slot's plain release() allows. Spelled as
    # turn._admission_slot throughout (never a bare local) per the turn-plumbing
    # contract.
    if turn._admission_slot is not None and not turn._admission_slot.handed_off:
        turn._admission_slot.release()
        turn._admission_slot = None
    # Settle only notices the model consumed; otherwise requeue them at the
    # front, still owed, so they are announced again rather than lost.
    if turn._drained_subagent_notices:
        if turn._consumed_reported:
            settle_drained_subagent_notices(state, turn.slot, turn._drained_subagent_notices)
        else:
            turn.slot._pending_subagent_failures[:0] = turn._drained_subagent_notices
    # Replay settlement belongs on the one path every turn exit crosses.
    # A clean, non-synthetic landed end_turn is the only ordinary terminal
    # whose fresh native transcript is durable enough to replace the prior
    # full-history SID. Exceptions, hard cancellation, synthetic completion,
    # recovery returns and unlanded terminals re-arm the lease; close_all then
    # sees provider_switch_replay and preserves the old SID on restart. A re-arm
    # whose turn kept its prompt (the first-turn history rule below) notes the
    # replay delivered, so the next prompt does not send it again. A slash
    # command's native answer never commits the SID, and neither does a turn
    # admitted on a delivered lease whose process was respawned before its prompt
    # went out: that conversation never got the replay, so the next turn sends it.
    if _replay_accepted_this_turn:
        try:
            _replay_reached = (
                turn._replay_admitted_incarnation is None
                or turn._replay_admitted_incarnation == turn.client.context_incarnation
            )
            _replay_landed = (
                turn._turn_landed
                and turn._stop_reason == STOP_REASON_END_TURN
                and not _terminal_synthetic
                and not turn._had_empty_response_verdict
                and not turn.is_slash
                and _replay_reached
            )
            if not (
                _replay_landed and state.sessions.commit_provider_switch_replay_sid(session_key)
            ):
                state.sessions.mark_provider_switch_replay(session_key)
                if _replay_reached and _kiro_cli_kept_the_prompt(turn):
                    state.sessions.note_provider_switch_replay_delivered(
                        session_key, turn.client.context_incarnation
                    )
        except Exception:
            logger.debug("settling replay SID failed", exc_info=True)
            try:
                state.sessions.mark_provider_switch_replay(session_key)
            except Exception:
                logger.debug("re-arming replay after settlement failure failed", exc_info=True)
    # This turn consumed the one-shot post-compaction re-injection flag but its
    # copy did not land (_copy_landed), so the prompt carrying the skills index
    # was discarded —
    # an early return (stale-recover / tool-stall / error re-queue), an
    # except arm, a hard CancelledError, a graceful cancel, or an empty
    # re-queue. Put the flag back here rather than at the success check in
    # _turn_context_usage, because most of those paths never reach it;
    # without this the index is lost for the remaining life of the session.
    # Wrapped for the same reason as the flush in _turn_flush_file_changes (chat_turn/turn_entry.py).
    #
    # The member condition rides the same re-arm for the same reason: a
    # member DM's FIRST turn that dies before landing (MemberRulesUnreadable
    # abort, provider error — or a user Stop, whose cancelled completion
    # never enters the except arm at all) leaves a warm session client, so
    # the next turn would skip both member-section injection paths — no
    # identity, no working protocol, and above all no [PERMANENT RULES].
    # Re-arming here (run from _run_chat's finally, the one block on EVERY exit
    # path) makes the next turn rebuild the member section; the rules read inside
    # stays fail-closed until the user repairs or clears the file.
    #
    # A slim resume rides it too: its prompt re-sent the lessons and steering a
    # compacted restored history may have lost, and the next turn is warm, so
    # a resume that never landed would leave the session without them.
    rearm_reinjection(
        state.sessions,
        session_key,
        consumed=(
            turn._needs_reinjection
            or turn._member_session_start_pending
            or turn._slim_resume_pending
        ),
        # A slash command's prompt is its own text, so a resume that ran one
        # delivered none of the owed blocks, landed or not.
        landed=_copy_landed(turn) and not (turn._slim_resume_pending and turn.is_slash),
    )
    from kiro_crew.dashboard.cut_turn import settle_cut_turn

    # A command (/compact) is no request, so it changes nothing here. A text that begins
    # with a path, a prompt of the person's own and a skill are requests.
    if not turn._slash_withholds_mirror:
        settle_cut_turn(
            turn.slot,
            turn._current_replay_message,
            continuation=turn._synthetic_recovery_turn,
            carried=bool(turn._interrupted_turn_preamble),
            landed=_copy_landed(turn),
        )
    rollback_skill_bodies(state.context_builder, session_key, landed=turn._turn_landed)
    # An observe turn sent no prompt, so the interrupted work stays for the next one.
    if (
        turn._turn_landed
        and not _stop_pressed(turn)
        and not turn._kas_observe
        and _responsive_turn.recovery is _responsive_recovery
    ):
        _responsive_turn.recovery = []
    # Settle the durable FRESH first-turn history debt. The suppression arm of
    # _turn_build_prompt's context branch already paid it directly (a reset asked to
    # forget). The build arm only ASSEMBLED the replay — it reaches, and is durably KEPT by,
    # the provider only on a turn kiro-cli does not discard or re-queue. Settle
    # when the TURN'S TERMINAL is a normal ``end_turn`` the provider kept —
    # a non-synthetic ``STOP_REASON_END_TURN`` with no empty-response verdict —
    # NOT on ``_turn_landed`` (a reliability-metric flag that excludes
    # promise-only / leaked-tool / infra-recovery turns, which still ended
    # normally and were kept). Every other exit keeps the debt armed, which is
    # exactly what the re-queue needs:
    #   • pre-output backend 5xx — raises before any terminal; re-queued onto
    #     this live session, so the re-queue must rebuild history.
    #   • user Stop / cancel — a cancelled completion still sets
    #     ``_saw_terminal_event``, but kiro-cli DISCARDS the cancelled turn
    #     (the one carrying the assembled replay), so the provider does not
    #     keep it; the next prompt must rebuild it.
    #   • empty-response verdict — the empty-response rung re-queues the
    #     message, so that turn is not durably kept either.
    # Acceptance without assembly is a slash command's native output (``/help``)
    # — it never built context, so it must not settle a debt it never paid.
    # Nothing re-arms the debt after it clears, so it cannot re-inject forever.
    #
    # A COMPLETED mid-turn compaction is the one accepted terminal the
    # landed-``end_turn`` test cannot see: ``_recovering_compaction`` is itself
    # a guard on the landed-success block in _turn_context_usage, so a turn
    # that summarized its window never sets ``_turn_landed`` — yet the backend
    # DID accept the prompt and now holds a summarized live session, and the
    # queued continuation runs ON that same session. Leaving the debt armed
    # there makes the continuation re-prepend the full pre-compaction replay
    # INTO the just-summarized session (the fresh first turn carries the
    # largest replay of the session, which is exactly what fills the window
    # mid-turn). This is distinct from the discarded / re-queued cases above:
    # a completed compaction is durably kept, so it settles. A STARTED-but-not-
    # completed compaction (``_recovering_compaction`` without
    # ``_compaction_completed``) is NOT yet durable, so it stays armed.
    # Settle on the TERMINAL itself — a normal ``end_turn`` the provider
    # kept — NOT on ``_turn_landed``. ``_turn_landed`` is a reliability-metric
    # flag deliberately left False for promise-only, leaked-tool and
    # infra-recovery turns (see _turn_context_usage): those turns are not COUNTED as a
    # landed success, but they still ended on a normal ``end_turn`` and the
    # provider kept the conversation — so the first-turn history IS delivered
    # and must settle, or the next turn re-sends the full fresh history to a
    # session that already holds it. Cancelled (``STOP_REASON_CANCELLED``) and
    # empty-response (``_had_empty_response_verdict``) terminals are excluded
    # here because kiro-cli discards / re-queues them, so they stay armed.
    #
    # EXIT THAT KEEPS THE SESSION (``_turn_emitted``) — the general rule the
    # ``end_turn`` disjunct is one instance of. Once assistant tokens or a
    # tool call have STREAMED (``_turn_emitted``), the live kiro-cli session
    # already holds the assembled prompt and the full first-turn history —
    # the exact premise the post-token recovery arm settles on
    # (``acp_recovery.py``). That retention does NOT depend on how the turn
    # then ENDS: a non-transient backend error (a validation/refusal
    # ``AcpError``), a timeout, or a generic ``except`` AFTER output lands in
    # the terminal ``else`` (the generic AcpError exit), which sets no
    # ``end_turn`` terminal and does NOT reset the session — so the SAME live
    # session, still holding that history, serves the next turn. Leaving the
    # debt armed there made the next FRESH-claimed turn re-prepend the whole
    # conversation into a session that already held it (buluoray B1 /
    # iamwhatever: the sibling of the post-output transient settle, treated
    # oppositely). Settling on ``_turn_emitted`` closes that exit the same way
    # the transient arm does. It is STILL excluded on the two states kiro-cli
    # does not keep: a user Stop (``STOP_REASON_CANCELLED`` — the cancelled
    # turn carrying the replay is discarded, so a cancel-after-output stays
    # armed, which iamwhatever accepted) and an empty-response verdict
    # (``_had_empty_response_verdict`` — re-queued). A pre-output exit
    # (``not _turn_emitted``: a pre-stream 5xx re-queue, a bare early return)
    # never streamed, so the history did NOT reach the provider and the debt
    # correctly stays armed for the re-queue to rebuild.
    _first_turn_history_delivered = _kiro_cli_kept_the_prompt(turn)
    # By the same rule, the kept agentSpawn output a first observe turn, or a
    # rewound prompt, owed.
    if turn._agent_spawn_context_sent and _first_turn_history_delivered:
        state.sessions.consume_agent_spawn_context_owed(session_key)
    if turn._first_turn_history_assembled and _first_turn_history_delivered:
        try:
            state.sessions.consume_first_turn_history_owed(session_key)
        except Exception:
            logger.debug("settling first-turn history debt failed", exc_info=True)
        # A conductor context-cap trim's seed rode in that history.
        _spend_context_cap_seed(session_key, state)
        # So did a background compaction's switch seed.
        _spend_background_seed(session_key)
    # The pinned-memory intro and reminder reached the agent only in a prompt the backend
    # kept, by the same rule, or one whose empty answer did work (ran tools, thought or
    # showed text), which is never asked again; any other exit gives them back.
    from kiro_crew import pinned_memory_upkeep

    _did_work = turn._had_empty_response_verdict and not turn._empty_verdict_left_prompt_unanswered
    pinned_memory_upkeep.settle(session_key, kept=_first_turn_history_delivered or _did_work)


async def _expand_prompt_mention_off_loop(
    message: str,
    state: DashboardState,
    slot: _ChatSlot,
    *,
    project: str | None = None,
) -> tuple[str, str]:
    """:func:`_expand_prompt_mention` with the filesystem half on a worker thread.

    The resolve-and-read half walks the prompt roots and reads the matched file;
    the project's ``.kiro/prompts`` is not the gateway's own directory, may be
    network-backed, and its local half is uncacheable, so on the loop one
    ``@mention`` on slow storage stalls every other request and the heartbeat
    with it. Only that half is offloaded — the chip append is a loop-owned
    mutation (see :func:`_surface_prompt_chip`) and runs here, after the
    ``await``, which is also what keeps it ordered ahead of whatever the caller
    appends next.
    """
    expanded, status, chip = await asyncio.to_thread(
        _resolve_prompt_mention, message, _slot_prompt_project(slot, project)
    )
    _surface_prompt_chip(state, slot, chip)
    return expanded, status


async def _prewarm_startup_query(
    state: "DashboardState",
    slot: "_ChatSlot",
    text: str,
    *,
    memory_store: str | None,
    execution_context: Any,
    prefetch_memory: bool = False,
) -> None:
    """Start embedding a turn's first message ahead of its session-start build.

    Runs beside whatever the turn does next (``session/new`` on a cold start). The
    build then reads the cached vector, or joins the running embed and waits for it
    up to ``memory.startup_recall_timeout_secs``, ranking by keyword past it.

    With *prefetch_memory* (a cold start on the send path), the build's memory
    reads start too, after the embed so they join it. The build takes their result
    only when every input still matches (``store_admission``'s early memory reads).
    """
    builder = state.context_builder
    if not _startup_query_prewarm_applies(builder, slot, text, execution_context):
        return
    workspace = slot.workspace or None
    task = asyncio.create_task(
        _embed_startup_query_off_loop(builder, text, workspace=workspace, memory_store=memory_store)
    )
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    # One loop step: the task submits its embed to the recall pool before the caller
    # submits the build, so the build usually finds that embed in flight and joins it
    # within its own deadline. A pool too busy to start it first leaves the build to
    # embed for itself, as it does without this.
    await asyncio.sleep(0)
    if not prefetch_memory:
        return
    # Reserved on the loop, before the thread exists: a build that comes first
    # finds it not started and reads for itself rather than waiting on it.
    reserve_memory_prefetch(workspace, memory_store, text)
    task = asyncio.create_task(
        _prefetch_session_memory_off_loop(
            builder, text, workspace=workspace, memory_store=memory_store
        )
    )
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    await asyncio.sleep(0)


async def _prefetch_session_memory_off_loop(
    builder: Any, text: str, *, workspace: str | None, memory_store: str | None
) -> None:
    """Run ``prefetch_session_memory`` on the recall pool. A failure only costs the head start."""
    from kiro_crew.embeddings import PRIORITY_INTERACTIVE, EmbeddingWork, embedding_work

    # Same deadline as the early embed it joins, so the reads wait for that vector
    # rather than rank by keyword while the session is still starting.
    token = embedding_work.set(
        EmbeddingWork(time.monotonic() + _STARTUP_QUERY_PREWARM_SECS, priority=PRIORITY_INTERACTIVE)
    )
    try:
        await run_in_embed_pool(
            prefetch_session_memory, builder, text, workspace=workspace, memory_store=memory_store
        )
    except Exception:  # noqa: BLE001 - the build reads for itself when this does not
        discard_memory_prefetch(workspace, memory_store, text)
        logger.debug("Session memory was not read early", exc_info=True)
    finally:
        embedding_work.reset(token)


async def _embed_startup_query_off_loop(
    builder: Any, text: str, *, workspace: str | None, memory_store: str | None
) -> None:
    """Run ``embed_startup_query`` on the recall pool. A failure only costs the head start."""
    from kiro_crew.embeddings import PRIORITY_INTERACTIVE, EmbeddingWork, embedding_work

    # A deadline of its own also routes the job to the recall pool, so the embed
    # never holds a worker a prompt build needs.
    token = embedding_work.set(
        EmbeddingWork(time.monotonic() + _STARTUP_QUERY_PREWARM_SECS, priority=PRIORITY_INTERACTIVE)
    )
    try:
        await run_in_embed_pool(
            embed_startup_query, builder, text, workspace=workspace, memory_store=memory_store
        )
    except Exception:  # noqa: BLE001 - the build embeds for itself when this does not
        logger.debug("First-message embedding was not started early", exc_info=True)
    finally:
        embedding_work.reset(token)
