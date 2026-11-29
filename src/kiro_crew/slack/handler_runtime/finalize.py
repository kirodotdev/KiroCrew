"""What a native Slack turn leaves in the thread once its answer is out.

The timing footer and the OPTIONS / Link-to-Dashboard controls it carries, the review-mode
draft post and its store, the copy of the answer a linked dashboard slot receives (a slot
linked mid-turn included), and the thread auto-title task.

Composed onto :mod:`kiro_crew.slack.handler`; see
:mod:`kiro_crew.slack.handler_runtime`.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.slack.handler import (
        _NO_RESPONSE,
        _REVIEW_DRAFT_MAX,
        _REVIEW_DRAFT_TTL,
        _REVIEW_PLACEHOLDER_TS,
        _SLACK_TS_META,
        HUMAN_TURN_META_KEY,
        ConversationLog,
        LLMProvider,
        SessionManager,
        SlackClientOps,
        _AnswerStream,
        _dashboard_state,
        _review_drafts,
        _ts_before,
        auto_title,
        logger,
        slack_cfg,
    )


def _review_drafts_get(key: str) -> tuple[str, str]:
    """Get (draft, requester_user_id), returning ("","") if missing or expired."""
    entry = _review_drafts.get(key)
    if entry is None:
        return "", ""
    draft, requester, ts = entry
    if time.monotonic() - ts > _REVIEW_DRAFT_TTL:
        _review_drafts.pop(key, None)
        return "", ""
    return draft, requester


def _review_drafts_set(key: str, draft: str, requester_user_id: str) -> None:
    """Store a draft with TTL + requester id, evicting oldest if at capacity."""
    now = time.monotonic()
    expired = [k for k, (_, _, ts) in _review_drafts.items() if now - ts > _REVIEW_DRAFT_TTL]
    for k in expired:
        _review_drafts.pop(k, None)
    if len(_review_drafts) >= _REVIEW_DRAFT_MAX:
        oldest_key = min(_review_drafts, key=lambda k: _review_drafts[k][2])
        _review_drafts.pop(oldest_key, None)
    _review_drafts[key] = (draft, requester_user_id, now)


def _review_drafts_pop(key: str) -> tuple[str, str]:
    """Pop (draft, requester_user_id), returning ("","") if missing or expired."""
    entry = _review_drafts.pop(key, None)
    if entry is None:
        return "", ""
    draft, requester, ts = entry
    if time.monotonic() - ts > _REVIEW_DRAFT_TTL:
        return "", ""
    return draft, requester


def build_timing_footer(
    elapsed: float,
    client: LLMProvider | None = None,
    dm_thread_start: bool = False,
) -> tuple[list[dict], str]:
    """Build the timing/context footer blocks for a Slack response.

    Returns ``(blocks, fallback_text)`` suitable for ``post_blocks``. With
    ``slack.show_timing_footer`` off it returns no blocks and the OPTIONS
    fallback text: the only thing such a footer can still carry is a control, so
    a caller posts it only when its final block list is not empty.

    *dm_thread_start* marks the first answer of a 1:1 DM thread. A top-level DM
    message is answered in a thread under it and the next top-level message is a
    new chat, so that answer gets one more line under the timing line. The line is
    not timing: with the timing footer off it is the whole footer.
    """
    note = ""
    if dm_thread_start:
        note = "Reply in this thread to continue. A new message starts a new chat."
    if not slack_cfg().slack.show_timing_footer:
        if note:
            return [{"type": "context", "elements": [{"type": "mrkdwn", "text": note}]}], note
        from kiro_crew.slack.outbound import OPTIONS_FALLBACK_TEXT

        return [], OPTIONS_FALLBACK_TEXT
    if elapsed < 60:
        duration = f"{int(elapsed)}s"
    else:
        mins, secs = divmod(int(elapsed), 60)
        duration = f"{mins}m {secs}s"
    footer_text = f"Finished in {duration}"
    if client is not None:
        try:
            ctx_pct = round(client.context_usage_pct())
            if ctx_pct >= 70:
                ctx_icon = "🔴"
            elif ctx_pct >= 50:
                ctx_icon = "🟠"
            elif ctx_pct >= 30:
                ctx_icon = "🟡"
            else:
                ctx_icon = "🟢"
            footer_text = f"Finished in {duration} · {ctx_icon} ctx {ctx_pct}%"
        except Exception:
            logger.debug("Failed to retrieve context usage", exc_info=True)
    if note:
        footer_text = f"{footer_text}\n{note}"
    blocks: list[dict] = [
        {"type": "context", "elements": [{"type": "mrkdwn", "text": footer_text}]}
    ]
    return blocks, footer_text


def _append_footer_actions(
    footer_blocks: list[dict],
    options: list[str] | None,
    thread_ts: str | None,
    linked_session_key: str | None,
    dashboard_state: object | None,
    staleness_token: str | None = None,
) -> list[dict]:
    """Append the OPTIONS buttons and/or Link to Dashboard button to footer blocks.

    *staleness_token* must be minted by the caller, which is async and can do the
    transcript read off the event loop. Absent it the control posts untokened and
    clicks on it are honoured unconditionally.
    """
    if options:
        from kiro_crew.slack.format import build_options_blocks

        footer_blocks.extend(build_options_blocks(options, staleness_token=staleness_token))
    if thread_ts and not linked_session_key and dashboard_state:
        from kiro_crew.slack.format import build_link_dashboard_button, is_options_actions_block

        # Its own row after an OPTIONS card: the card's last row ends in its ⋯ menu,
        # and answering the card replaces its rows -- which must not take the link.
        if (
            footer_blocks
            and footer_blocks[-1].get("type") == "actions"
            and not is_options_actions_block(footer_blocks[-1])
        ):
            footer_blocks[-1]["elements"].append(build_link_dashboard_button())
        else:
            footer_blocks.append({"type": "actions", "elements": [build_link_dashboard_button()]})
    return footer_blocks


async def seal_stream(
    slack: SlackClientOps,
    channel: str,
    ts: str,
    final_text: str | None,
    footer_blocks: list[dict] | None,
    thread_ts: str | None = None,
) -> bool:
    """Stop a Slack stream, with *footer_blocks* at the bottom of the answer message.

    True only when the footer is on the answer message, so the caller posts none of
    its own. On False (no footer asked for, or the footer seal refused, e.g.
    ``message_not_in_streaming_state`` once the stream's 10 minutes are up) the
    stream is sealed bare and the caller posts the footer as its own message: one
    footer per turn, never zero or two. Never raises: the seal is decoration. A
    footer with no text to read back (only a control, the timing line hidden) is
    never folded in, since the read-back below could not confirm it.

    A failed footer seal may still have landed (Slack applied it and the reply was
    lost, or the SDK's retry of an applied seal was refused), and the error cannot
    say which. So the message is read back from *thread_ts*: a footer found there
    counts as delivered; a footer not found, or a read that fails, means post it.
    """
    if footer_blocks and _block_texts(footer_blocks):
        try:
            if await slack.stop_stream(channel, ts, final_text, blocks=footer_blocks):
                return True
        except Exception:
            logger.warning("Slack stop_stream with the footer failed", exc_info=True)
    try:
        await slack.stop_stream(channel, ts, final_text)
    except Exception:
        logger.warning("Slack stop_stream failed at finalize", exc_info=True)
    if footer_blocks and thread_ts:
        return await _footer_landed(slack, channel, thread_ts, ts, footer_blocks)
    return False


def _block_texts(blocks: object) -> set[str]:
    """The mrkdwn/plain text of every context element in *blocks*."""
    texts: set[str] = set()
    for block in blocks if isinstance(blocks, list) else []:
        for el in (block.get("elements") or []) if isinstance(block, dict) else []:
            if isinstance(el, dict) and isinstance(el.get("text"), str):
                texts.add(el["text"])
    return texts


async def _footer_landed(
    slack: SlackClientOps, channel: str, thread_ts: str, ts: str, footer_blocks: list[dict]
) -> bool:
    """Whether the message at *ts* already shows *footer_blocks*; False on any doubt."""
    want = _block_texts(footer_blocks)
    oldest = _ts_before(ts)
    if not want or oldest is None:
        return False
    try:
        replies = await slack.fetch_thread_replies(
            channel, thread_ts, limit=2, warn_on_pagination=False, oldest=oldest
        )
    except Exception:
        logger.warning("Slack read-back of the footer seal failed", exc_info=True)
        return False
    return any(m.get("ts") == ts and want <= _block_texts(m.get("blocks")) for m in replies)


async def _maybe_auto_title_slack(
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    session_key: str,
    conversation_log: ConversationLog | None,
    user_text: str,
    assistant_text: str,
    *,
    pin: auto_title.RecordPin,
) -> None:
    """Generate and set a Slack thread title after the first response.

    ``pin`` is captured by the CALLER before this task is scheduled, and is
    required rather than defaulted -- see ``auto_title.pin_record``.
    """

    async def _set_thread_title(title: str) -> None:
        await slack.set_thread_title(channel, session_key, title)

    await auto_title.maybe_auto_title(
        sessions,
        conversation_log,
        session_key,
        user_text,
        assistant_text,
        pin=pin,
        source="slack",
        resources=f"{channel}:{session_key}",
        set_channel_title=_set_thread_title,
    )


async def _post_review_draft(
    answer: _AnswerStream,
    slack: SlackClientOps,
    channel: str,
    reply_ts: str,
    thread_ts: str | None,
    user_id: str,
    session_key: str,
    clean_text: str,
) -> bool:
    """Replace a review-mode turn's visible output with an ephemeral draft.

    Stops and deletes the hidden stream, shows "Awaiting review…", and posts the draft
    with its approve / edit / cancel buttons to the requester alone. Returns whether
    the draft post landed: it is the review path's answer-carrying delivery, so the
    caller books a failure when it did not.
    """
    from kiro_crew.slack.blocks import review_draft_blocks

    # Stop streaming, delete placeholder, set status indicator
    if answer.stream_ts and answer.stream_ts != _REVIEW_PLACEHOLDER_TS:
        if answer.use_slack_stream:
            try:
                await slack.stop_stream(channel, answer.stream_ts)
            except Exception:
                # The placeholder is deleted next either way.
                pass
        try:
            await slack.delete_message(channel, answer.stream_ts)
        except Exception:
            logger.debug("Failed to delete stream msg in review mode", exc_info=True)
    await slack.set_thread_status(channel, reply_ts, "Awaiting review…")
    # Post ephemeral draft with approve/edit/cancel buttons. This is the
    # review path's answer-carrying delivery: its failure means the reader
    # got no draft, so it books a failure rather than leaving the breaker
    # with no verdict at all.
    draft = clean_text or _NO_RESPONSE
    draft_key = f"{channel}|{reply_ts}|{uuid.uuid4().hex[:8]}"
    if not thread_ts:
        # Marks a channel-level card so a re-posted card lands there too.
        draft_key += "|root"  # matches interactions_approvals._REVIEW_ROOT_SUFFIX
    blocks = review_draft_blocks(draft, draft_key)
    try:
        await slack.post_ephemeral(
            channel,
            user_id,
            draft,
            blocks=blocks,
            thread_ts=reply_ts if thread_ts else None,
        )
    except Exception:
        logger.exception("Slack review-draft post failed for %s", session_key)
        return False
    # Store draft for button handlers (requester can act on their own draft)
    _review_drafts_set(draft_key, draft, user_id)
    logger.info("Review mode: ephemeral draft sent to %s in %s", user_id, channel)
    return True


async def _mirror_to_dashboard(linked_session_key: str, text: str, accumulated: str) -> None:
    """Append this Slack turn to the dashboard slot its thread is linked to."""
    try:
        ds = _dashboard_state
        slot_name = linked_session_key.removeprefix("dashboard:")
        slot = getattr(ds, "_slots", {}).get(slot_name)
        if slot:
            # Own hop: the credential detector is quadratic on uniform runs, and
            # this runs from the delivery coroutine.
            from kiro_crew.history import _redact_at_write_boundary

            mirrored = await asyncio.to_thread(_redact_at_write_boundary, "user", text)
            reply = await asyncio.to_thread(_redact_at_write_boundary, "assistant", accumulated)
            # The person typed this in Slack; mirroring it into the
            # linked slot keeps it a human turn (see
            # history.HUMAN_TURN_META_KEY).
            # A Slack sender has no Shared Crew principal: Unknown.
            from kiro_crew.shared_crew.attribution import stamp_principal_author
            from kiro_crew.shared_crew.contracts import Principal

            slot.append(
                "user",
                mirrored,
                "msg msg-u",
                meta=stamp_principal_author({HUMAN_TURN_META_KEY: True}, Principal.unknown()),
            )
            slot.append("assistant", reply, "msg msg-a")
            if slot._on_message:
                slot._on_message(
                    slot.key, {"role": "user", "content": mirrored, "cls": "msg msg-u"}
                )
                slot._on_message(
                    slot.key,
                    {"role": "assistant", "content": reply, "cls": "msg msg-a"},
                )
            # ``ds`` is set: the caller mirrors only while ``_dashboard_state`` is.
            ds.push_slots_update()  # type: ignore[attr-defined,union-attr]
    except Exception:
        logger.debug("Failed to mirror Slack message to dashboard", exc_info=True)


def _backfill_late_link(
    reply_ts: str,
    msg_ts: str,
    linked_session_key: str | None,
    stream_ts: str | None,
    accumulated: str,
    rotated_ts: list[str],
) -> None:
    """Give a slot whose import read this turn's question or reply its final answer.

    A Link click while the turn runs imports the thread as it stands then: the reply
    streaming into ``stream_ts`` is a cut-off row, or absent if it had not started.
    When the stream rotated after the import, that row came from an earlier stream
    message (``rotated_ts``), so the newest imported one of them is the row. That
    row takes the final text, even when the question was not imported (a message
    with no text, such as a voice memo); else the answer is appended after the
    imported question. A slot this turn mirrored into already has it.

    shortcut: an import that read two stream messages of one turn keeps the older
    one's cut-off row too; replacing it needs a way to drop a slot row.
    """
    try:
        from kiro_crew.dashboard.state import chat_message_note, row_mid

        ds = _dashboard_state
        slot = ds.get_linked_slot(reply_ts)  # type: ignore[union-attr]
        if slot is None or (linked_session_key or "").removeprefix("dashboard:") == slot.key:
            return
        # The loaded rows only: an import's slot is never a pending window.
        imported = {(m.get("meta") or {}).get(_SLACK_TS_META): m for m in slot.loaded_messages()}
        row = next(
            (imported[t] for t in (stream_ts, *reversed(rotated_ts)) if t and t in imported),
            None,
        )
        if row is not None:
            ts, mid = row.get("ts", ""), row_mid(row)
            slot.update_message(ts, content=accumulated, mid=mid)
            shown = chat_message_note(slot.key, row, workspace=getattr(slot, "workspace", None))
            ds.broadcast_ws(  # type: ignore[union-attr]
                "chat_message_update",
                {"slot": slot.key, "ts": ts, "mid": mid, "content": shown["content"]},
            )
        elif msg_ts in imported:
            slot.append("assistant", accumulated, "msg msg-a")
        else:
            return
        ds.push_slots_update()  # type: ignore[union-attr]
    except Exception:
        logger.debug("Failed to give a mid-turn-linked slot its answer", exc_info=True)
