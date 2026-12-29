"""Finalizing a dashboard turn's assistant text segment: redaction with its records, row meta,
the variant stash, the [OPTIONS:] footer audit and the widget registration; a local command
reply is persisted through the same redaction. The settle of the turn's answer once the stream
ends -- the terminal directive, the final segment, the refusal-fallback hop and refusal card,
the provider-budget banner notice, the post-compaction continuation and the empty-response
ladder -- lives in ``turn_settle``."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal, overload

from kiro_crew.constants import reflow_and_label_glued_option_marker
from kiro_crew.dashboard.chat_utils import (
    strip_provider_budget_banner,
    with_bounded_redaction_records,
)
from kiro_crew.dashboard.state import chat_message_note, row_mid
from kiro_crew.security import redact_and_truncate
from kiro_crew.security.credential_sources import credential_records
from kiro_crew.security.redaction import (
    _OUTLOOK_HOSTS,
    _chat_mail_link_spans,
    redact_credentials_with_records,
)
from kiro_crew.security.redaction_switch import always_scan
from kiro_crew.sel import SecurityEvent

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        REDACTED_CREDENTIAL_TAG,
        DashboardState,
        _ChatSlot,
        crew_log_emit,
        effective_session_key,
        logger,
        mcp_apps_render,
        redact_credentials,
        register_images_off_loop,
        register_widgets_off_loop,
        sel,
        sel_is_warm,
        session_directive,
        telemetry_channel_of,
    )
    from kiro_crew.dashboard.chat_turn.agent_started import (
        AGENT_ORIGIN_META_KEY,
        agent_origin_meta,
    )
    from kiro_crew.dashboard.chat_turn.decisions_hooks import _decisions_strip_meta
    from kiro_crew.dashboard.chat_turn.file_changes import _note_reply_row
    from kiro_crew.dashboard.chat_turn.regenerate_swap import (
        is_regenerate_answer,
        note_regenerate_reply,
        owned_regenerate_target,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn

#: Shapes that make glued footer text look like an instruction to a later
#: reader. Used only to tag the audit event; the label is applied regardless.
_DIRECTIVE_SHAPED_RE = re.compile(
    r"""(?ix)(?:^|[\s(\[{"'])(?:system|assistant|developer|instruction)\s*(?:["']\s*)?:"""
)


def _reflow_label_and_audit(slot: Any, text: str) -> str:
    """Repair text glued to an ``[OPTIONS:]`` footer and audit that it happened.

    The one call every persist seam makes: the reflow moves the glued text to
    its own line under :data:`kiro_crew.constants.GLUED_FOOTER_TEXT_LABEL`, and
    when anything was moved the SEL row is requested in the same step, so no
    seam labels without also asking for the audit. The audit itself is
    best-effort: :func:`_log_glued_footer_text` skips the row while SEL is cold
    (the label is the fix; the row only counts occurrences). A directive marker
    line the model quoted is dropped in the same step: the directive was applied
    from its tool row, and in the reply it is internal bytes on show.
    """
    repaired, glued = reflow_and_label_glued_option_marker(text)
    if glued:
        _log_glued_footer_text(slot, glued)
    return session_directive.strip_quoted_markers(repaired)


def _log_glued_footer_text(slot: Any, glued: list[str]) -> None:
    """Audit text the model glued after its ``[OPTIONS:]`` footer.

    The footer is the message's last line by contract, so anything glued to it
    is output that ran past the contract -- most often harmless, sometimes a
    forged ``(system: ...)`` directive the model then treats as an attack on
    its next turn. The SEL row makes the occurrence visible to an operator
    without blocking anything; the label in the transcript does the rest.
    """
    if not sel_is_warm():
        logger.debug("glued footer text not logged: SEL not warm")
        return
    # An audit row: scanned in full before the clip, even inside a seam with redaction
    # off, so the clip never leaves a fragment no later pass can recognise.
    with always_scan():
        preview = redact_and_truncate(" | ".join(glued), 200)
    caller = getattr(slot, "_active_turn_session_key", "") or effective_session_key(slot)
    sel().log(
        SecurityEvent(
            event_id=uuid.uuid4().hex[:16],
            timestamp=datetime.now(tz=timezone.utc).isoformat(),
            event_type="output_anomaly",
            caller_identity=caller,
            agent=slot.agent or "kirocrew",
            source=telemetry_channel_of(caller),
            operation="options_footer_glued_text",
            outcome="labelled",
            metadata={
                "count": len(glued),
                "chars": sum(len(g) for g in glued),
                "preview": preview,
                "directive_shaped": bool(_DIRECTIVE_SHAPED_RE.search(" ".join(glued))),
            },
        )
    )


#: ``meta["notice"]`` on a Regenerate row whose text is only backend control
#: notices (the claude adapter's ``Compacting...``). The row is tagged as a
#: compaction notice so every Regenerate scan, here and in the frontend, skips
#: it the way it skips every other system notice, also after a reload.
REGENERATE_NOTICE_ONLY = "regenerate_notice_only"


def _segment_row_meta(
    slot: _ChatSlot,
    redactions: list[dict] | None = None,
    *,
    text: str | None = None,
) -> dict | None:
    """The assistant row's ``meta``: the decision strip, credential records and the
    segment's native message id, which this consumes.

    One function because every field has to reach ``slot.append`` in the same
    dict -- that call broadcasts the live frame from inside itself, so a field
    written onto the row afterwards would persist but be missing from the frame
    an open tab renders. Returns None when there is nothing to carry, which is
    what ``slot.append`` expects for a row with no meta.

    *text* is the row's saved body. When a Regenerate owns the turn and the
    body is only control notices, the row is tagged a system notice
    (:data:`REGENERATE_NOTICE_ONLY`): it answers nothing, so a later Regenerate
    must not take it for the reply it re-runs.

    A row of a turn the agent started on its own carries ``meta.origin``
    (``agent_started.agent_origin_meta``).
    """
    meta = _decisions_strip_meta(slot)
    message_id = getattr(slot, "segment_message_id", "")
    if message_id:
        slot.segment_message_id = ""
    notice_only = text is not None and not is_regenerate_answer(slot, text)
    agent_started = getattr(slot, "_turn_agent_started", False) is True
    if not (redactions or message_id or notice_only or agent_started):
        return meta
    out = dict(meta) if meta else {}
    if agent_started:
        # A turn KAS started for a background job also names why and which job.
        wake_sid = getattr(slot, "_turn_kas_wake_sid", "") or ""
        wake = None
        if wake_sid:
            from kiro_crew.agent_sdk.background_tasks import STORE as _bg_store

            wake = _bg_store.wake_origin(wake_sid)
        out[AGENT_ORIGIN_META_KEY] = agent_origin_meta(wake)
    if notice_only:
        out["kind"] = "compaction"
        out["notice"] = REGENERATE_NOTICE_ONLY
    if message_id:
        out["native_message_id"] = message_id
    if redactions:
        out["redactions"] = redactions
    return out


#: Past this the raw segment copy is abandoned, and the flush saves
#: :data:`_SEGMENT_UNCHECKED_TEXT` instead of the segment (fail closed).
_SEGMENT_RAW_MAX_CHARS = 2_000_000

#: What a segment flush saves when it cannot redact the segment's raw copy as
#: one text: no raw copy (past the cap), a raw copy that does not match the
#: streamed text, a redaction pass that raised, or a value a per-delta pass
#: removed that the whole-text pass would keep, in the text or in a record.
_SEGMENT_UNCHECKED_TEXT = (
    "[REDACTED: reply withheld, it could not be checked for secrets."
    " Ask the agent to send it again.]"
)

#: Ceiling on the substring work the flush spends checking removed values
#: against the saved row (values times characters scanned). The flush runs on
#: the event loop, so a reply with tens of thousands of removed values must
#: not stall it; past this the segment fails closed instead.
_SEGMENT_CHECK_MAX_WORK = 400_000_000

#: The refusal :func:`_whole_text_refusal` gives past that ceiling.
_TOO_MANY_REMOVED = "too many removed values to check"


def _reset_segment_copy(slot: _ChatSlot) -> None:
    """Drop the slot's raw segment copy and the checks that ride with it."""
    slot.segment_raw_text = ""
    slot.segment_shown_sha = hashlib.sha256()
    slot.segment_removed = {}


def _redact_delta(text: str) -> tuple[str, list[tuple[str, str]]]:
    """One streamed delta through the credential pass, as the run loop streams it.

    Returns ``(shown, removed)``: the redacted delta, and ``(value, tag)`` for
    every credential value the pass replaced (inside a URL or not), each with the
    credential tag. ``removed`` is memory only and must never be stored, logged
    or sent.
    """
    shown, _, matches = redact_credentials_with_records(text, defer_token_param=True)
    return shown, [(m.value, REDACTED_CREDENTIAL_TAG) for m in matches if m.value]


def _accumulate_segment_raw(
    slot: _ChatSlot, text: str, shown: str, removed: Iterable[tuple[str, str]]
) -> None:
    """Append one streamed delta to the slot's raw segment copy.

    ``shown`` and ``removed`` are what :func:`_redact_delta` returned for it:
    the piece the run loop appends to the streamed text, and each value it
    replaced. The hash of ``shown`` lets the flush prove the raw copy is the
    copy of that text, and each removed value lets it keep that value out of
    the saved text too (see :func:`_redact_segment`).
    """
    raw = slot.segment_raw_text
    if raw is None:
        return
    raw += text
    if len(raw) > _SEGMENT_RAW_MAX_CHARS:
        slot.segment_raw_text = None
        slot.segment_removed = {}
        return
    slot.segment_raw_text = raw
    slot.segment_shown_sha.update(shown.encode("utf-8", "surrogatepass"))
    for value, tag in removed:
        slot.segment_removed.setdefault(value, tag)


def _cleared_segment_text(slot: _ChatSlot) -> str:
    """Clear the slot's raw segment copy and return the cleared streamed text.

    The one way a turn drops its streamed text mid-segment
    (``assistant_text = _cleared_segment_text(slot)``), so the raw copy that
    mirrors that text can never outlive it: a copy that outlived its text would
    be saved in place of text the reader never saw.
    """
    _reset_segment_copy(slot)
    return ""


def _reset_segment_text(turn: _ChatTurn) -> None:
    """Empty the turn's streamed text mid-segment and end its deferred cut.

    ``turn._deferred_cut_text`` records the segment a tool call or approval
    prompt deferred its cut over, and a compaction terminal keeps the pending
    text only when it starts with that record. The record describes the text
    this empties, so it ends with it: a record that outlived its text would
    make the next terminal drop the answer streamed after it.

    A steer cut held over this text (``_hold_steer_cut``) ends here for the
    same reason: paid later, it would cut the next reply at its first chunk
    and move the steer row below that fragment.
    """
    turn.assistant_text = _cleared_segment_text(turn.slot)
    turn._deferred_cut_text = ""
    turn._steer_cut_pending = False
    turn.slot._steer_hold_after = None


def _hold_segment_tail(slot: _ChatSlot, text: str, tail: str) -> str | None:
    """Leave *tail* off the slot's raw segment copy and return *text* without it.

    *tail* is raw text the live stream still withholds at a display boundary
    inside the reply (a tool call, an approval prompt), and *text* is the
    segment as it streamed. The cut keeps the copy the copy of the text it
    returns, so the flush's checks hold for the shorter segment. None when the
    copy and *text* do not both end with *tail* as it was written: the two
    cannot then be cut at the same place, and the caller saves the segment
    whole.
    """
    raw = slot.segment_raw_text
    if not tail or raw is None or not raw.endswith(tail) or not text.endswith(tail):
        return None
    kept = text[: len(text) - len(tail)]
    slot.segment_raw_text = raw[: len(raw) - len(tail)]
    slot.segment_shown_sha = hashlib.sha256(kept.encode("utf-8", "surrogatepass"))
    return kept


def _drop_segment_head(slot: _ChatSlot, text: str, kept: str) -> str:
    """Leave the head *text* has before *kept* off the slot's raw segment copy; return *kept*.

    *text* is the segment as it streamed and *kept* its tail after a leading
    provider-budget banner was stripped. The cut keeps the raw copy the copy of
    the text the flush is given, so its hash check holds for the shorter
    segment and the answer after the banner is saved, not withheld. When the
    copy does not start with the same head, there is no copy to cut, and the
    flush fails closed as it would for any copy that does not match.
    """
    head = text[: len(text) - len(kept)]
    raw = slot.segment_raw_text
    if not head or raw == "":
        return kept
    if raw is None or not raw.startswith(head):
        slot.segment_raw_text = None
        slot.segment_removed = {}
    else:
        slot.segment_raw_text = raw[len(head) :]
    slot.segment_shown_sha = hashlib.sha256(kept.encode("utf-8", "surrogatepass"))
    return kept


def _open_segment_with(slot: _ChatSlot, text: str, head: str) -> str:
    """Put *head* at the start of the slot's raw segment copy; return *text* with it in front.

    *head* is raw text the live stream held at a display boundary that turned
    out to be part of what followed it, and *text* the segment streamed since.
    It goes through the per-delta pass like any streamed delta, so the flush
    redacts the two as one text, as the live stream did.
    """
    shown, removed = _redact_delta(head)
    text = shown + text
    raw = slot.segment_raw_text
    if raw is not None:
        raw = head + raw
        if len(raw) > _SEGMENT_RAW_MAX_CHARS:
            slot.segment_raw_text = None
            slot.segment_removed = {}
        else:
            slot.segment_raw_text = raw
            for value, tag in removed:
                slot.segment_removed.setdefault(value, tag)
    slot.segment_shown_sha = hashlib.sha256(text.encode("utf-8", "surrogatepass"))
    return text


def _give_back_run(
    state: DashboardState,
    slot: _ChatSlot,
    row: dict[str, Any],
    text: str,
    variant_idx: int | None,
) -> None:
    """Put *text* back at the end of *row*, the segment row it was held off, and tell open tabs.

    *text* is what the live stream released for a run it held at a display
    boundary, once the run proved to be a word of its own. *variant_idx* is the
    row's variant when the run was cut off it: a row showing another variant
    since is left as it is. The text is appended to the content the row holds
    now, which a save may have rewritten in place (an inline image's path).

    *text* is also queued on the slot's delivery queue as the ``chunk`` it was
    held back from: the /api/chat SSE stream and the OpenAI-compatible replies
    build the reply from the chunks they drain and never see a row patch. It
    goes on the queue only, not in the window (the row already holds it) and
    not on the WebSocket (open tabs take the patch below).

    The rebuilt content gets the glued-footer repair the row's save made: a run
    given back after an ``[OPTIONS:]`` footer is prose glued to it.
    """
    if not text:
        return
    slot.push_wire_frame("chunk", text)
    # Imported here: this function runs on chat_runner's globals.
    from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

    _live_stream.note_given_back(state, slot.key, text)
    if row.get("variant_idx") != variant_idx:
        return
    before = row.get("content") or ""
    content = _reflow_label_and_audit(slot, mcp_apps_render.strip_quoted_markers(before + text))
    row["content"] = content
    variants = row.get("variants")
    if (
        isinstance(variants, list)
        and isinstance(variant_idx, int)
        and 0 <= variant_idx < len(variants)
        and isinstance(variants[variant_idx], dict)
        and variants[variant_idx].get("content") == before
    ):
        variants[variant_idx]["content"] = content
    slot._dirty = True
    # In the form the row's own frame carried it (display pass run, blocked-link
    # records under the slot's allowed hosts), so an open tab and a reload agree
    # on the row.
    shown = chat_message_note(slot.key, row, workspace=getattr(slot, "workspace", None))
    state.broadcast_ws(
        "chat_message_update",
        {
            "slot": slot.key,
            "ts": row.get("ts", ""),
            "mid": row_mid(row),
            "content": shown["content"],
        },
    )


def _redact_segment(slot: _ChatSlot, text: str) -> tuple[str, list[dict]]:
    """:func:`_redact_segment_unkept`, keeping only the saved records' values.

    Every pass inside mints handles into one pending map; only the handles in
    the records this returns are kept in ``security.reveal_store``.
    """
    pending: dict[str, str] = {}
    out = _redact_segment_unkept(slot, text, _reveal_pending=pending)
    _commit_reveals(slot, out[1], pending)
    return out


def _redact_segment_unkept(
    slot: _ChatSlot,
    text: str,
    *,
    _reveal_pending: dict[str, str] | None = None,
) -> tuple[str, list[dict]]:
    """Redact one assistant segment as one text and describe every placeholder.

    ``text`` is the segment as it streamed: each delta redacted on its own.
    A delta boundary can cut a value, so per-delta redaction can leave pieces
    of it (the tail of a token after the placeholder its first piece became).
    So what is saved is the slot's raw copy of the same deltas, with the same
    glued-footer reflow and quoted-marker cut, redacted once as a whole: every
    value is intact there, and the records come out of that one pass, so each
    describes a placeholder the saved text holds.

    Fail closed: when that cannot be done with certainty, the saved text is
    :data:`_SEGMENT_UNCHECKED_TEXT` with no records, never the raw text. That
    is when there is no raw copy (past :data:`_SEGMENT_RAW_MAX_CHARS`), when the
    raw copy is not the copy of ``text`` (its per-delta hash differs), or when
    a redaction pass raises.

    A pass is not monotone in its context: a value a per-delta pass removed
    (a credential at a delta start, a piece of base64) can look harmless in the
    whole text. When the whole-text result holds any such value (checked on
    its own) more often than ``text``'s own redaction does, or shows any run of
    text that redaction does not (:func:`_saved_text_shows_more`, default
    refuse: main's save is the only proof a run is safe), the flush fails
    closed. The records get the same rule: a saved record that holds a value a
    per-delta pass removed (a credential record's source or view command, say)
    fails the flush closed too (:func:`_records_hold_removed_credential`). The
    raw copy is never edited to drop a value first: a mask changes what the
    next pass matches, so what is saved is always one pass over what the model
    wrote, or the notice. So no value a per-delta pass removed is saved where
    ``text``'s own redaction would not hold it.

    With no streamed deltas (an empty raw copy) there is nothing to cut, and
    ``text`` itself is redacted. ``text`` is reflowed and audited here
    (:func:`_reflow_label_and_audit`), so callers pass it as streamed.
    Returns ``(text, redactions)``.
    """
    raw = slot.segment_raw_text
    if raw:
        raw = mcp_apps_render.strip_quoted_markers(raw)
    shown_sha = slot.segment_shown_sha
    removed = slot.segment_removed
    _reset_segment_copy(slot)
    shown = _reflow_label_and_audit(slot, mcp_apps_render.strip_quoted_markers(text))
    if raw == "":
        return _redact_segment_text(slot, shown, _reveal_pending=_reveal_pending)
    if not text:
        # Streamed deltas with no streamed text left: nothing was shown.
        return "", []
    reason = ""
    if raw is None:
        reason = "no raw copy (segment past the size cap)"
    elif shown_sha.digest() != hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest():
        reason = "raw copy does not match the streamed text"
    else:
        try:
            whole = session_directive.strip_quoted_markers(
                reflow_and_label_glued_option_marker(raw)[0]
            )
            saved = _redact_segment_text(slot, whole, _reveal_pending=_reveal_pending)
            if removed:
                per_delta, _ = _redact_segment_text(slot, shown)
                # Never edit the raw copy to drop such a value: a mask changes
                # what the next pass sees. The saved text is one pass over what
                # the model wrote, or the segment is withheld.
                reason = _whole_text_refusal(saved, per_delta, removed)
        except Exception as exc:  # noqa: BLE001 -- any failure must fail closed
            # The type only: a message or traceback could quote the text.
            reason = f"redaction raised {type(exc).__name__}"
        if not reason:
            return saved
    logger.warning("segment flush failed closed: %s", reason)
    return _SEGMENT_UNCHECKED_TEXT, []


def _whole_text_refusal(
    saved: tuple[str, list[dict]], per_delta: str, removed: dict[str, str]
) -> str:
    """Why the whole-text ``saved`` may not be saved over ``per_delta``, or ``""``."""
    if len(removed) * (len(saved[0]) + len(per_delta)) > _SEGMENT_CHECK_MAX_WORK:
        return _TOO_MANY_REMOVED
    links = _outlook_link_spans(saved[0])
    if _kept_removed_values(saved[0], per_delta, removed, links):
        return "whole-text pass keeps a value a per-delta pass removed"
    if _saved_text_shows_more(_blank_spans(saved[0], links), per_delta):
        return "whole-text pass keeps text the streamed redaction hid"
    if _records_hold_removed_credential(removed, saved[1]):
        return "a saved record holds a value a per-delta pass removed"
    return ""


def _outlook_link_spans(text: str) -> list[tuple[int, int]]:
    """The Outlook item and ``webLink`` links the credential pass keeps in ``text``.

    A delta that cut such a link saw only a piece of its id, which looks like a
    key, so that delta removed it; the whole text holds the link intact and the
    final passes keep it. Without this the flush counts the piece as a removed
    value coming back and withholds the whole reply. Only Outlook hosts: the
    matcher (``_chat_mail_link_spans``) proves each span is one exact route
    whose id decodes whole with no key-shaped piece, so nothing a delta removed
    can be a secret hidden in it.
    """
    return [
        (start, end)
        for start, end in _chat_mail_link_spans(text)
        # A span always opens `https://<host>/` (the matcher's own rule).
        if text[start + len("https://") : end].partition("/")[0] in _OUTLOOK_HOSTS
    ]


def _blank_spans(text: str, spans: Iterable[tuple[int, int]]) -> str:
    """``text`` with each span replaced by one space, so text glued to it stays its own run."""
    out, last = [], 0
    for start, end in spans:
        out += [text[last:start], " "]
        last = end
    return "".join(out) + text[last:]


def _kept_removed_values(
    saved: str,
    per_delta: str,
    removed: Iterable[str],
    links: Sequence[tuple[int, int]] = (),
) -> list[str]:
    """The removed values ``saved`` holds more often than ``per_delta`` does.

    A value whose every occurrence in ``saved`` lies wholly inside one of
    ``links`` (:func:`_outlook_link_spans`) is a piece of a link the final
    passes keep, not a value coming back, so it is not counted. One occurrence
    anywhere else and the value is judged as before.
    """
    return [
        v
        for v in removed
        if saved.count(v) > per_delta.count(v) and not _only_inside(saved, v, links)
    ]


def _only_inside(text: str, value: str, spans: Sequence[tuple[int, int]]) -> bool:
    """Whether ``value`` occurs in ``text`` and every occurrence lies wholly inside a span.

    ``spans`` are in text order and do not overlap (``_chat_mail_link_spans``),
    and occurrences are found in text order, so one forward cursor checks them
    all in a single pass over both: a reply repeating a link thousands of times
    costs occurrences plus spans, not their product.
    """
    if not spans or not value:
        return False
    at = text.find(value)
    if at < 0:
        return False
    i = 0
    while at >= 0:
        stop = at + len(value)
        while i < len(spans) and spans[i][1] < stop:
            i += 1
        if i == len(spans) or spans[i][0] > at:
            return False
        at = text.find(value, at + 1)
    return True


#: A run of text between whitespace. Punctuation inside a credential (a
#: connection string's ``:p(ss)@``, a quoted or bracketed password) stays in
#: its run, so a hidden value cannot be rebuilt from pieces that other text in
#: the reply happens to contain. The saved text is compared with main's save
#: run by run.
_SEGMENT_RUN_RE = re.compile(r"\S+")


def _blank_tags(text: str) -> str:
    """``text`` with every credential tag blanked, so text glued to a tag becomes
    a run of its own."""
    return text.replace(REDACTED_CREDENTIAL_TAG, " ")


def _shows_only(text: str, main: str) -> bool:
    """Whether every run of ``text`` appears in ``main`` (False past the ceiling)."""
    unseen = set(_SEGMENT_RUN_RE.findall(text)) - set(_SEGMENT_RUN_RE.findall(main))
    if len(unseen) * len(main) > _SEGMENT_CHECK_MAX_WORK:
        return False
    return all(run in main for run in unseen)


def _saved_text_shows_more(saved_text: str, main_text: str) -> bool:
    """Whether the whole-text save shows text main's per-delta save does not.

    Default refuse: main's save (the streamed text redacted again) is the only
    proof that a piece of text is safe to keep. Every run
    (:data:`_SEGMENT_RUN_RE`) of the saved text must appear in main's text; one
    that does not is text a delta's redaction hid, and the segment fails
    closed. Nothing else vouches for a run (no placeholder, no record), so no
    shape of glued, quoted or forged text can launder a hidden value. A check past
    :data:`_SEGMENT_CHECK_MAX_WORK` answers True without scanning.
    """
    return not _shows_only(_blank_tags(saved_text), _blank_tags(main_text))


#: The credential record fields that quote a tool command or a file. Its
#: ``rule``, ``label`` and ``ordinal`` are written by the remover.
_CREDENTIAL_QUOTED_FIELDS = ("view_command", "profile_command")
_CREDENTIAL_SOURCE_QUOTED_FIELDS = ("command", "path", "section")


def _record_quoted_fields(credential_records: Iterable[Any]) -> list[str]:
    """Every string field of the saved records that quotes a tool command or a source."""
    fields: list[str] = []
    for record in credential_records:
        if not isinstance(record, dict):
            continue
        source = record.get("source")
        fields += [v for k in _CREDENTIAL_QUOTED_FIELDS if isinstance(v := record.get(k), str)]
        if isinstance(source, dict):
            fields += [
                v for k in _CREDENTIAL_SOURCE_QUOTED_FIELDS if isinstance(v := source.get(k), str)
            ]
    return fields


def _records_hold_removed_credential(
    removed: dict[str, str], credential_records: Iterable[Any] = ()
) -> bool:
    """Whether a saved record quotes a credential a per-delta pass removed.

    The records ride in the row's ``meta`` and are shown and copied like the
    text, so they get the same rule: no value a per-delta pass removed as a
    credential may be saved in them. Only the fields that quote a credential's
    view command or source (:func:`_record_quoted_fields`) are read, and a value
    counts only when it is a credential on its own (the credential remover
    changes it alone), so a short piece a delta cut off a ``token=`` value does
    not match a field by chance. A check that would pass
    :data:`_SEGMENT_CHECK_MAX_WORK` answers True (fail closed) without scanning.
    """
    secrets = list(removed)
    if not secrets:
        return False
    fields = _record_quoted_fields(credential_records)
    if len(secrets) * sum(len(f) for f in fields) > _SEGMENT_CHECK_MAX_WORK:
        return True
    return any(
        redact_credentials(v)[0] != v for v in secrets if any(v in field for field in fields)
    )


def _redact_segment_text(
    slot: _ChatSlot,
    text: str,
    *,
    _reveal_pending: dict[str, str] | None = None,
) -> tuple[str, list[dict]]:
    """The credential pass over ``text``, with the record each placeholder needs.

    The pass masks every credential value, inside a URL or not, and a URL is
    never replaced whole, so its records describe every placeholder it writes.
    ``_reveal_pending``, when given, gets each removed value under the
    ``reveal_id`` its record carries; nothing is kept until
    :func:`_commit_reveals` keeps the ones whose records are saved.
    """
    redacted, cred_warnings, matches = redact_credentials_with_records(text)
    for w in cred_warnings:
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- the redactor's warning names the pattern class, never the matched value; moved verbatim
        logger.warning("Credential redacted in chat segment: %s", w)
    return (
        redacted,
        credential_records(matches, slot.credential_evidence, reveal_pending=_reveal_pending),
    )


def _commit_reveals(slot: _ChatSlot, records: Iterable[Any], pending: dict[str, str]) -> None:
    """Keep in gateway memory the removed values of the records being SAVED.

    Only these: a pass whose records are thrown away (the per-delta check, a
    strict retry that lost, a flush that failed closed) leaves nothing behind
    in ``security.reveal_store``. A value the store refuses (too large, no
    slot) leaves its record with ``reveal_id`` None, which reads as not kept.
    """
    # Imported here: this module's functions also run from the chat_runner
    # facade's namespace, which does not carry these names.
    from kiro_crew.security import reveal_store
    from kiro_crew.security.credential_sources import REVEAL_KEY

    scope = str(getattr(slot, "key", "") or "")
    for record in records:
        if not isinstance(record, dict):
            continue
        handle = record.get(REVEAL_KEY)
        if not isinstance(handle, str):
            continue
        value = pending.get(handle)
        if value is None or not reveal_store.STORE.stash_as(handle, value, scope=scope):
            record[REVEAL_KEY] = None
    pending.clear()


def _append_command_reply(slot: _ChatSlot, text: str) -> None:
    """Persist a local slash command's reply the way a model segment is persisted.

    A command answered here (``/workflow``, ``/goal``, ``/agent``, ``/prompts``,
    a harness command the backend cannot run) writes the same assistant row a
    model reply does, and its text can carry a credential: an error string, a
    prompt description, or the user's own argument echoed back. Redacting that
    text without the records leaves each placeholder unexplained -- no lock tag
    card, no one-time coach --
    which is the silent rewrite every model persist seam already avoids. So the
    text goes through the segment's own redaction pass and the records ride in
    the row's ``meta`` on the same ``slot.append`` call, so the live frame
    carries them too (see :func:`_segment_row_meta`). The segment's raw copy,
    message id and decision strip are left alone: they belong to the model's
    turn, not to a command answered without one. ``meta.localCommand`` marks the
    row as a command's reply, so the cancelled-turn restore does not read the
    command as the turn a Stop cut off.
    """
    _append_local_reply(slot, text, {})


def _append_local_reply(slot: _ChatSlot, text: str, marks: dict[str, str]) -> None:
    """:func:`_append_command_reply` with *marks* in the row's ``meta``."""
    pending: dict[str, str] = {}
    redacted, redactions = _redact_segment_text(slot, text, _reveal_pending=pending)
    _commit_reveals(slot, redactions, pending)
    meta: dict = {"localCommand": True, **marks}
    if redactions:
        meta["redactions"] = redactions
    row = slot.append("assistant", redacted, "msg msg-a", meta=meta)
    # A Regenerate whose message is a command replaces its previous reply with
    # this row at the turn's end, as it does with a model reply.
    note_regenerate_reply(slot, row)


#: Window rows a tool group puts between a segment's chunk rows: the call row,
#: the approval card a gated call appends, and a change card or guide offer.
_TOOL_GROUP_ROLES = frozenset({"tool", "permission", "card"})


def _is_stop_event_row(m: dict) -> bool:
    """Whether *m* is a stop card, whose ``cls`` carries its JSON payload."""
    cls_val = m.get("cls", "")
    # Every chunk and tool row of a segment reaches this check, and its cls
    # cannot parse to a stop event without the literal discriminator (the
    # prefilter ``is_stop_event_row`` uses), so skip the parse.
    if not isinstance(cls_val, str) or "stop_event" not in cls_val:
        return False
    try:
        parsed = json.loads(cls_val)
        return isinstance(parsed, dict) and parsed.get("kind") == "stop_event"
    except ValueError:
        return False


def _lift_rows_held_below(slot: _ChatSlot) -> list[dict]:
    """Lift out the rows a held steer cut must land below the reply, in order.

    A steer held while a construct was open (``_hold_steer_cut``) left its row
    inside the reply's chunk run. Every durable row written since the hold's
    mark is removed from the window here and returned, so the segment's rows
    are one run again; the caller saves the reply, then re-lands these rows
    after it, so the transcript reads reply, then steer: the order the clients
    drew it. Empty when no cut is held. The mark is spent either way.
    """
    mark = getattr(slot, "_steer_hold_after", None)
    if mark is None:
        return []
    slot._steer_hold_after = None
    (after,) = mark
    start: int | None = 0
    if after is not None:
        start = next(
            (i + 1 for i in range(len(slot.messages) - 1, -1, -1) if slot.messages[i] is after),
            None,
        )
    if start is None:
        return []
    kept: list[dict] = []
    held: list[dict] = []
    for m in slot.messages[start:]:
        role = m.get("role", "")
        if role == "chunk" or role in _TOOL_GROUP_ROLES or _is_stop_event_row(m):
            kept.append(m)
        else:
            held.append(m)
    if held:
        slot.messages = slot.messages[:start] + kept
    return held


@overload
def _flush_segment(
    state: DashboardState,
    slot: _ChatSlot,
    assistant_text: str,
    *,
    broadcast: bool = ...,
    quiet_persist: bool = ...,
    interrupted: bool = ...,
    strip_provider_banner: Literal[False] = ...,
) -> dict[str, Any]: ...


@overload
def _flush_segment(
    state: DashboardState,
    slot: _ChatSlot,
    assistant_text: str,
    *,
    broadcast: bool = ...,
    quiet_persist: bool = ...,
    interrupted: bool = ...,
    strip_provider_banner: bool,
) -> dict[str, Any] | None: ...


def _flush_segment(
    state: DashboardState,
    slot: _ChatSlot,
    assistant_text: str,
    *,
    broadcast: bool = True,
    quiet_persist: bool = False,
    interrupted: bool = False,
    strip_provider_banner: bool = False,
) -> dict[str, Any] | None:
    """Finalize current text block as a segment, persist it, and return its row.

    ``strip_provider_banner`` removes one leading provider-budget banner the
    caller already classified as provider metadata. When that strip leaves the
    segment empty and no regeneration is pending, nothing is persisted and the
    return is ``None``; the overloads keep every caller that does not opt in
    typed to the row.

    ``quiet_persist`` additionally suppresses the per-message ``chat_message``
    broadcast that ``slot.append`` emits for the finalized assistant message.
    Used ONLY by the mid-turn steer cut: at that boundary every client has
    already finalized its streaming message (optimistic freeze on the
    initiating tab, steer_push freeze on the others), so a broadcast here
    would render a DUPLICATE copy of the pre-steer text below the steer
    bubble. Normal end-of-segment flushes keep the broadcast — there the
    clients still hold a live streaming message for it to reconcile into.

    The append-only log's identity for this segment is DERIVED here, not passed
    in: the ACP session id comes from the slot's own client, the turn from the
    emitter's live-turn record, and the model call from that turn's step counter.
    Three keyword arguments at six call sites was the alternative, and each one
    was a place to pass a stale ordinal -- which is the defect this shape removes
    rather than documents. Outside a turn the derivation yields no session and no
    turn, and the emitter records nothing, which is correct: a segment flushed
    outside a turn has no turn or model call to name.
    """
    # This flush ends the segment a permission request owed a cut for; paying
    # that cut on the append below would save the same text twice.
    slot._owed_segment_cut = None

    # Remove trailing chunk messages (they belong to this segment).
    # Also pull aside any stop_event interleaved with this segment's chunks
    # so it lands AFTER the finalized assistant message. Historical
    # stop_events from prior turns stay in place.
    held_below = _lift_rows_held_below(slot)

    # Walk backwards over THIS segment's rows and split them into: chunk rows
    # to drop, stop_events to re-land after the finalized message, and
    # tool-group rows (tool, permission, card) to keep in place. The walk stops
    # at the first row that is none of those — the previous persisted boundary —
    # which marks the segment start. The tool-group set is the one the
    # post-tool text fallback reads past: a permission row is the approval card
    # a gated call appends, a card row is a change card or guide offer the
    # group's own call puts in, and either can land between deferred chunks.
    #
    # A deferred cut (open_construct_at_end holds the boundary while a construct
    # is open) lets an interleaved tool call land BETWEEN this segment's chunk
    # rows, so some of the segment's chunks sit before a tool row rather than in
    # one trailing run. Removing every chunk row from the segment start onward
    # (not just a trailing run) clears them all; a chunk row left before a tool
    # row would strand in the window, where a slot-detail reload renders it as a
    # duplicate ``streaming`` bubble beside the finalized reply. The tool rows
    # that interleave the chunks are kept in order. The rows are wire-only and
    # never persisted, so this repairs the in-memory window only; nothing on
    # disk changes.
    segment_start = len(slot.messages)
    for i in range(len(slot.messages) - 1, -1, -1):
        role = slot.messages[i].get("role", "")
        if role == "chunk" or role in _TOOL_GROUP_ROLES or _is_stop_event_row(slot.messages[i]):
            segment_start = i
        else:
            break
    head = slot.messages[:segment_start]
    tail = slot.messages[segment_start:]
    trailing_stop_events = [m for m in tail if _is_stop_event_row(m)]
    # Keep the tool-group rows of this segment in place; drop its chunk rows
    # and pull its stop_events aside (re-landed after the finalized message).
    kept_tool_rows = [
        m for m in tail if m.get("role", "") in _TOOL_GROUP_ROLES and not _is_stop_event_row(m)
    ]
    slot.messages = head + kept_tool_rows
    # The window rewrite above is only half the release: append put each chunk
    # row in `_pending` as well, as the SAME dict, so the queue still owns every
    # token of this segment. This is the SUCCESS path — the one a long streamed
    # turn normally takes — so skipping it leaks the whole stream on any slot
    # that is not asked for another turn.
    slot.release_pending_chunks()
    # The live turn stream's item for this segment ends with it. Imported here:
    # this function runs on chat_runner's globals.
    from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

    _live_stream.cut(state, slot.key)
    stripped_budget_banner = False
    if strip_provider_banner:
        _kept, stripped_budget_banner = strip_provider_budget_banner(assistant_text)
        if stripped_budget_banner:
            assistant_text = _drop_segment_head(slot, assistant_text, _kept)
            logger.warning("Suppressed provider budget banner for slot %s", slot.key)
    # Repair a glued option marker before persisting. A mid-turn steer reply (or
    # any concatenation seam upstream) can append prose directly after an
    # ``[OPTIONS: ...]`` line with no separator, producing a single line the render
    # grammar cannot match (its closer is anchored to end-of-line), so the marker
    # leaks as literal text and loses its pills. Every finished segment passes
    # through here (an abnormally ended turn goes through _persist_partial_reply,
    # which applies the same repair), so the additive newline insert fixes the
    # stored transcript once, without touching the parse grammar. The moved text
    # is labelled as the assistant's own output and the event is audited: a
    # model that later re-reads the line must not take it for an instruction.
    # _redact_segment applies it (_reflow_label_and_audit) to both the streamed
    # text and the raw copy it saves.
    redacted, redactions = _redact_segment(slot, assistant_text)
    # A banner-only segment (opted-in strip removed the whole text) has no
    # user-facing text to persist. Gated on an actual strip so ordinary empty
    # flushes keep their existing behaviour. File chips and stats are already
    # scoped to this turn's own rows, so nothing lands on the preceding answer.
    # Regeneration is different: fall through so the normal assistant-message
    # path consumes and attaches pending variants; returning here would let its
    # done callback discard prior answers.
    if stripped_budget_banner and not redacted and not slot._pending_variants:
        # Nothing of the segment is kept, so neither is its raw copy.
        _reset_segment_copy(slot)
        for ev in trailing_stop_events:
            slot.messages.append(ev)
        if broadcast:
            state.broadcast_ws("chat_segment", {"slot": slot.key})
        return None
    # Persist as assistant message. Broadcast is kept enabled so that
    # other tabs viewing the same slot receive the finalized text.
    # The active tab already has this content from streaming chunks;
    # the chat_segment event tells it to finalize streaming → assistant.
    _note_reply_row(
        slot,
        slot.append(
            "assistant",
            redacted,
            "msg msg-a",
            broadcast=not quiet_persist,
            # The decision strip, when this turn made one, and the credential records
            # from the redaction above. Passed here rather than written onto the row
            # afterwards so the frame this call broadcasts carries them too -- see
            # _decisions_strip_meta for why that matters.
            meta=_segment_row_meta(slot, redactions, text=redacted),
        ),
    )
    # The append-only log's copy of the same body. Written here rather than at the
    # turn's terminal event because a turn produces SEVERAL assistant messages --
    # one per model call -- and the terminal event sees only the last. The identity
    # is read from the slot's client and the emitter's live record, so there is one
    # source for it rather than a copy threaded through every caller; the step is
    # derived inside the emitter from the same record.
    _crew_log_sid_here = crew_log_emit.session_id_of(getattr(slot, "_acp_client", None))
    crew_log_emit.on_message_sent(
        _crew_log_sid_here,
        crew_log_emit.live_turn(_crew_log_sid_here),
        text=redacted,
        interrupted=interrupted,
    )
    last_msg: dict = slot.messages[-1]
    # Stashed variants outside a Regenerate turn attach to this fresh assistant
    # message. A turn that owns a Regenerate target leaves them stashed: they hold
    # the previous reply, and a dirty save of this row would persist it as a
    # variant even when the swap is then declined (a refused or failed write, a
    # reply trimmed into the frozen prefix, a restart). ``settle_regenerate``
    # attaches them only once the replace write commits.
    if slot._pending_variants and owned_regenerate_target(slot) is None:
        newest: dict = {"content": redacted, "ts": last_msg.get("ts", "")}
        # Its row's id, as ``variant_from_row`` keeps it for every other version.
        if mid := row_mid(last_msg):
            newest["mid"] = mid
        if redactions:
            newest["redactions"] = redactions
        pending_list = _adopt_pending_variants(slot, newest)
        last_msg["variants"] = pending_list
        last_msg["variant_idx"] = len(pending_list) - 1
    # Re-append any stop_event that belongs to this segment's trailing run,
    # placed AFTER the finalized assistant message so the UI shows
    # prose → stop card.
    for ev in trailing_stop_events:
        slot.messages.append(ev)
    if held_below:
        slot.messages.extend(held_below)
        slot._dirty = True
    # Tell the frontend to finalize streaming → assistant.
    if broadcast:
        state.broadcast_ws("chat_segment", {"slot": slot.key})
        # Notify other tabs about variant metadata so they don't need a full refresh.
        # Use last_msg (the assistant message) not slot.messages[-1] which may be a
        # trailing stop_event appended after the assistant message.
        if last_msg.get("variants"):
            state.broadcast_ws(
                "chat_variant_switch",
                {"slot": slot.key, "index": last_msg.get("variant_idx", 0), "content": redacted},
            )
    # Auto-register any <mcwidget> in this segment as an (unpinned) artifact so
    # it appears in the session's Artifacts tab and the star becomes a pure
    # metadata flip. Registered from the REDACTED text — the artifact is a
    # dashboard-surfaced copy of the widget, so it must not persist a credential
    # the segment redaction just stripped out of chat.
    _schedule_widget_registration(state, slot, redacted, str(last_msg.get("ts", "")))
    return last_msg


def _adopt_pending_variants(slot: _ChatSlot, newest: dict) -> list[dict]:
    """The regenerate's stashed variants followed by ``newest``; empties the stash.

    Shared by the first segment flush and the Regenerate settle step
    (``regenerate_swap.settle_regenerate``), which adopts them for a reply that
    no flush wrote (a partial reply, a local command's answer).
    """
    pending_list = []
    for v in slot._pending_variants:
        if not isinstance(v, dict):
            continue
        # A stashed variant's text is ALREADY redacted, so its records are
        # carried rather than derived: the value they describe is gone from that
        # text and a rescan of it would return nothing, which would destroy
        # the only explanation the reader can switch back to. Records are
        # derived exactly once, at the redaction that writes the placeholder.
        # The credential pass still runs -- it is idempotent, and a variant
        # that reached here unredacted must not be stored that way.
        v_text = redact_credentials(v.get("content", ""))[0]
        entry = with_bounded_redaction_records({**v, "content": v_text})
        pending_list.append(entry)
    pending_list.append(newest)
    slot._pending_variants = []
    return pending_list


def _schedule_widget_registration(
    state: DashboardState,
    slot: _ChatSlot,
    text: str,
    message_ts: str,
) -> None:
    """Fire-and-forget widget auto-registration for a finalized segment.

    Detached deliberately: registration touches the artifact store (blocking
    filesystem work, offloaded to an executor inside
    ``register_widgets_off_loop``), and a widget artifact appearing a beat after
    the message renders is invisible to the user, whereas awaiting it would add
    store latency to every segment flush of every turn. Failures are logged by
    the callee and never surface into the turn.

    Spawned via ``asyncio.create_task`` (not ``loop.create_task``) to match every
    other detached task in this module — tests that neutralize background work
    patch ``chat_runner.asyncio.create_task``, and a task spawned off the loop
    handle directly would slip past that and run real store I/O mid-test.

    The no-running-loop case is guarded: with no loop, registration is skipped
    rather than raising into a segment flush (some callers in this module's
    history are sync, and a CLI/test path has no artifact-store expectations).

    **Restricted sessions never register.** Incognito / temporary slots
    (``slot.is_restricted``) are denied every artifact write at the HTTP gate
    (``_is_restricted_session``), so registering here would be a back door around
    that ceiling: widget HTML from a session the user expected to leave no trace
    would persist to ``artifacts/<slug>/`` and show up in the library. The gate
    keys off the SAME ``slot.is_restricted`` signal, so the two agree by
    construction.
    """
    if not text:
        return
    if getattr(slot, "is_restricted", False):
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    # Store the BARE slot key, not "dashboard:<key>". The in-session Artifacts
    # tab queries ?session=<activeSlot>, which is the bare key, and
    # ``ArtifactStore.list`` compares ``session_key`` exactly (no prefix folding,
    # unlike ``_collect_session_docs``). WidgetFrame's fallback create also sends
    # the bare key, so this keeps auto-registered and star-created artifacts in
    # the same bucket — the one the tab can actually see.
    #
    # Two independent registration passes ride the same restricted-session gate
    # and off-loop dispatch: <mcwidget> bodies (inline HTML) and local markdown
    # images (bytes copied off disk). The cheap substring pre-checks keep a
    # plain prose segment from scheduling either task.
    if "<mcwidget" in text:
        task = asyncio.create_task(register_widgets_off_loop(text, message_ts, slot.key))
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
    if "![" in text:
        image_task = asyncio.create_task(register_images_off_loop(text, message_ts, slot.key))
        state._background_tasks.add(image_task)
        image_task.add_done_callback(state._background_tasks.discard)
